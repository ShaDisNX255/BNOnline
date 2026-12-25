"""Experimental local Tango adapter. Battle files are disposable, never save authority."""
import hashlib
import json
import ctypes
import sys
from urllib.parse import urlsplit
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from autosave import safe as autosave_safe
from cartridge import SIZE
from controls import tango_bindings


class LocalBattle:
    def __init__(self, transport, executable, rom, session, bindings):
        self.transport = transport
        self.executable = Path(executable).resolve() if executable else None
        self.rom = rom
        self.session = session
        self.bindings = tango_bindings(bindings)
        self.state = None
        self.process = None
        self.directory = None
        self.attempted = False
        self.closing = False
        self.message = ""

    @property
    def active(self):
        return self.state is not None

    def sync(self):
        data, error = self.transport.snapshot()
        battle = data.get("battle")
        if not battle or (self.state and battle["id"] != self.state["id"]):
            if self.active:
                self.close()
                print("PvP: returned to overworld; battle copy discarded.", flush=True)
            self.state = None
            self.attempted = self.closing = False
            self.message = ""
        if battle:
            self.state = battle
            with self.transport.lock:
                stale = time.monotonic() - self.transport.data_at > 8
            if stale or self.session.status().startswith("Session ended"):
                self.abort("PvP connection lost.")
        return error

    def abort(self, message):
        if not self.closing:
            print(message, flush=True)
        self.message = message
        self.closing = True
        self.close()

    def close(self):
        # The dedicated Tango command runs without its normal child-process
        # supervisor, so terminating this process also stops the actual game.
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=2)
            self.process = None
        if self.directory is not None:
            try:
                self.directory.cleanup()
            except OSError as exc:
                print("PvP: temporary battle file cleanup failed:", exc, flush=True)
            self.directory = None

    def send_close(self):
        self.transport.submit(action="battle_close", id=self.state["id"])

    def launch(self, image, reference):
        command = self.state.get("command", "")
        matchmaking = self.state.get("matchmaking", "")
        if matchmaking:
            endpoint = urlsplit(matchmaking)
            if (not endpoint.hostname or endpoint.username is not None or
                    endpoint.password is not None or endpoint.fragment or
                    (endpoint.scheme != "wss" and not
                     (endpoint.scheme == "ws" and endpoint.hostname in ("127.0.0.1", "localhost", "::1"))) or
                    (endpoint.port is not None and not 1 <= endpoint.port <= 65535) or
                    not re.fullmatch(r"bno-[0-9a-f]{32}", command)):
                raise ValueError("Invalid remote battle configuration.")
        elif not re.fullmatch(r"(?:/host |/connect 127[.]0[.]0[.]1:)24(?:6[89][0-9]|7[0-7][0-9])", command):
            raise ValueError("Invalid local battle command.")
        if len(image) != SIZE or hashlib.sha256(image).hexdigest() != reference[1]:
            raise ValueError("Battle snapshot does not match the acknowledged checkpoint.")
        self.directory = tempfile.TemporaryDirectory(prefix="bnonline-pvp-")
        root = Path(self.directory.name)
        (root / "roms").mkdir()
        (root / "saves").mkdir()
        (root / "roms" / "Gregar.gba").write_bytes(self.rom)
        (root / "saves" / "Character.sav").write_bytes(image)
        env = os.environ.copy()
        env["BNONLINE_TANGO_DATA"] = str(root)
        env["BNONLINE_TANGO_NICKNAME"] = self.session.character_name
        env["BNONLINE_TANGO_BINDINGS"] = json.dumps(self.bindings)
        if matchmaking:
            env["BNONLINE_TANGO_MATCHMAKING"] = matchmaking
        else:
            env.pop("BNONLINE_TANGO_MATCHMAKING", None)
        # A frozen Windows process changes the DLL search path. Restore the
        # normal search path for the separately compiled Tango child.
        frozen = sys.platform == "win32" and getattr(sys, "frozen", False)
        if frozen:
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        try:
            self.process = subprocess.Popen([str(self.executable), "bnonline", command],
                                            cwd=str(self.executable.parent), env=env)
        finally:
            if frozen:
                ctypes.windll.kernel32.SetDllDirectoryW(str(sys._MEIPASS))
        print("PvP: Tango matchmaking started." if matchmaking else
              "PvP: Tango started with " + command, flush=True)

    def tick(self, core, world, journal, auto, error):
        """The story core is paused while this method owns the battle."""
        state = self.state
        ident = state["id"]
        if self.closing:
            self.send_close()
            return self.message
        if self.executable is None or auto is None or not auto.enabled:
            self.abort("PvP requires the dedicated Tango executable and native autosave.")
        elif self.session.status() != "Online":
            self.abort("PvP cancelled: server is unavailable.")
        elif error and self.attempted:
            self.abort("PvP cancelled: " + error)
        if self.closing:
            self.send_close()
            return self.message

        with self.session.lock:
            reference = (self.session.revision, self.session.digest)
        if state["phase"] == "prepare":
            if auto.trade_prepared != ident:
                if self.attempted:
                    self.abort("PvP preparation save did not complete.")
                elif journal.candidate is not None or not autosave_safe(world, core.read_ram, allow_moving=True):
                    self.abort("PvP requires a safe overworld position. Try again.")
                elif not auto.begin(core, world, "before PvP", ident):
                    self.abort("PvP preparation save could not start.")
                else:
                    self.attempted = True
            elif state.get("reference") is None:
                self.transport.submit(action="battle_ready", id=ident,
                                      revision=reference[0], sha256=reference[1])
            if self.closing:
                self.send_close()
                return self.message
            return "PvP: preparing / waiting for opponent"
        if state["phase"] == "running":
            if self.process is None:
                try:
                    if auto.trade_prepared != ident or tuple(state.get("reference") or ()) != reference:
                        raise ValueError("Unverified battle checkpoint.")
                    self.launch(core.snapshot(), reference)
                except (OSError, ValueError, TypeError) as exc:
                    self.abort("PvP launch failed: " + str(exc))
                    self.send_close()
                    return self.message
            elif self.process.poll() is not None:
                exit_code=self.process.returncode
                if exit_code:
                    print(f"PvP: Tango exited with code {exit_code}.",flush=True)
                self.abort("PvP session ended. Returning to overworld.")
                self.send_close()
                return self.message
            return "PvP: Tango session running"
        self.abort("Unknown PvP state.")
        self.send_close()
        return self.message
