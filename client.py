"""BN Online Phase 4: multiplayer characters and animated avatars."""
import argparse
import ctypes
import hashlib
import logging
import os
from pathlib import Path
import sys
import time
from launcher import select
from overworld import read_world, Actors, PresenceAnchor
from native_peers import NativePeers
from controls import defaults
from retro import Core
from display import Display
from session import Session,server_address
from chat_overlay import ChatOverlay
from player_overlay import PlayerOverlay
from saves import load_rom, StableSave
from trade_save import live_plan
from autosave import AutoSave, prepare as prepare_autosave, safe as autosave_safe
from pvp import LocalBattle

ROOT=Path(__file__).resolve().parent
FROZEN=getattr(sys,"frozen",False)
DATA_ROOT=(Path(os.environ.get("LOCALAPPDATA",str(Path.home())))/"BNOnline"
           if FROZEN else ROOT/"data")

def play(core_path,sdl_path,rom,session,slot,runtime_factory=Core,display_factory=Display,frame_limit=None,bindings=None,native_peers=False,autosave=False,tango_exe=None):
    """Run the core from an authenticated server checkpoint. No local .sav files."""
    display=core=chat=players=pvp=None
    auto=AutoSave() if autosave else None
    native=NativePeers() if native_peers else None
    journal=StableSave(session.open_slot(slot))
    try:
        display=display_factory(sdl_path)
        display.configure_controls(bindings or defaults())
        core=runtime_factory(core_path,root_system(),display.video,display.sound,
                             lambda: set() if auto and auto.active else display.pressed)
        print(f"Core {core.name} {core.version}",flush=True)
        run_rom=native.prepare(rom) if native else rom
        if auto:
            try:
                run_rom=prepare_autosave(run_rom)
            except (ValueError,RuntimeError) as exc:
                print("Autosave disabled; manual save remains available:",exc,flush=True)
                auto=None
        fps,rate=core.load(run_rom,journal.previous)
        print(f"ROM loaded. {fps:.4f} FPS / {rate} Hz. Server slot {slot}: " +
              (f"revision {session.revision}" if journal.previous is not None else "blank"),flush=True)
        print("Save authority: server",flush=True)
        display.start_audio(rate)
        session.start()
        if frame_limit is None:
            chat=ChatOverlay(session)
            display.set_chat(chat)
            players=PlayerOverlay(session,rom)
            players.trade.autosave=auto is not None
            players.pvp_enabled=bool(tango_exe and auto)
            pvp=LocalBattle(players.transport,tango_exe,rom,session,bindings or defaults())
            display.players=players
        actors=Actors()
        anchor=PresenceAnchor()
        world=None
        reported=False
        warned=False
        last_room=None
        last_avatar=None
        period=1/fps
        target=time.perf_counter()
        frames=0
        state=None
        while display.poll() and not core.stop_requested:
            if chat:
                chat.pump()
            now=time.perf_counter()
            prefix=f"BN Online • Gregar (US) • {session.character_name} • Slot {slot}"
            # Accepted battles pause the story core; only a native save may
            # advance it until the isolated Tango process has closed.
            error=pvp.sync() if pvp else ""
            if pvp and pvp.active and not (auto and auto.active):
                if chat:
                    chat.set_available(False)
                players.available=False
                players.menu=players.invite=None
                players.transport.set_ready(True)
                display.pressed.clear()
                display.mute(True)
                display.set_overlay([])
                if pvp.state["phase"]=="prepare" and anchor.pose:
                    session.set_pose(dict(anchor.pose,moving=False))
                else:
                    session.set_pose(None)
                label=pvp.tick(core,world,journal,auto,error)
                if not (auto and auto.active):
                    display.set_status(prefix+" • "+label)
                    display.present()
                    target=time.perf_counter()
                    time.sleep(.04)
                    continue
            # Chip trading still requires the resulting native save ACK.
            if auto and not auto.active and session.status()=="Online" and not (pvp and pvp.active):
                trade=players.trade if players else None
                if trade and trade.active and trade.preparing_save:
                    ident=trade.state["id"]
                    if auto.enabled and auto.trade_prepared==ident:
                        trade.auto_saved(ident,True)
                    elif not auto.enabled or journal.candidate is not None or not autosave_safe(world,core.read_ram,allow_moving=True):
                        trade.auto_saved(ident,False)
                    elif not auto.begin(core,world,"before trade",ident):
                        trade.auto_saved(ident,False)
            if auto and auto.active:
                # Do not interpret or publish masked game RAM during BN6's
                # native save. Keep the last safe presence and trade readiness.
                display.mute(True)
                if anchor.pose:
                    session.set_pose(dict(anchor.pose,moving=False))
                trade_id=auto.trade_id
                if auto.step(core,journal,session):
                    frames+=1
                if players and not auto.active:
                    if trade_id and players.trade.active and players.trade.state["id"]==trade_id:
                        players.trade.auto_saved(trade_id,auto.trade_prepared==trade_id)
                    if not auto.enabled:
                        players.trade.autosave=False
                        players.pvp_enabled=False
                display.set_status(prefix+" • "+(auto.label if auto.active else ("Automatic save finished" if auto.enabled else "Automatic save unavailable")))
                display.present()
                target=time.perf_counter()
                time.sleep(period if auto.stage=="native" else .04)
                continue
            transfer=session.pending_trade()
            if transfer:
                try:
                    current=read_world(core.read_ram)
                    if not current or not current.draw or not players or not players.trade.catalog:
                        raise ValueError("Trade sync requires an ordinary overworld frame.")
                    before=core.snapshot()
                    if hashlib.sha256(before).hexdigest()!=transfer[1]:
                        raise ValueError("Local cartridge no longer matches the original trade revision.")
                    after=transfer[4]
                    changes=live_plan(core.read_ram,before,after,players.trade.catalog)
                    core.apply_trade(changes,before,after)
                    journal.previous=after
                    journal.candidate=None
                    journal.age=0.0
                    session.finish_trade(transfer)
                    print(f"Trade synchronized: slot {slot}, revision {transfer[2]}",flush=True)
                except (ValueError,TypeError,IndexError,RuntimeError) as exc:
                    session.fail_trade(str(exc))
            new_state=session.status()
            if new_state!=state:
                print("Connection:",new_state,flush=True)
                state=new_state
            paused=state!="Online"
            frozen=bool(players and players.trade_frozen)
            display.mute(paused or frozen)
            if paused:
                if chat and state!="Saving to server":
                    chat.set_available(False)
                if players:
                    players.update(False,[])
                # Hide stale overlay while the client is suspended.
                actors.clear()
                if native:
                    native.hide()
                display.set_overlay([])
                if state.startswith("Session ended"):
                    session.set_pose(None)
                elif anchor.pose:
                    session.set_pose(dict(anchor.pose,moving=False))
                display.set_status(prefix+" • "+state)
                display.present()
                target=time.perf_counter()
                time.sleep(0.04)
                continue
            native_pose=None
            if not frozen:
                native_pose=native.before_frame(world,actors) if native else None
                core.frame()
                frames+=1
                if native and frames==1:
                    native.attach(core)
            world=read_world(core.read_ram)
            if chat:
                # Only expose the HUD while ordinary overworld movement is available.
                try:
                    chat.set_available(bool(world and world.draw and not core.read_ram(0x02001B90,1)[0]))
                except ValueError:
                    chat.set_available(False)
            if not reported and core.ram_maps:
                print("Work RAM mapped:",", ".join(f"0x{k:08X}" for k in core.ram_maps),flush=True)
                reported=True
            if not reported and not warned and frames>=120:
                print("WARNING: core has not exported work RAM descriptors. Presence hidden; saves still work.",flush=True)
                warned=True
            pose=anchor.publish(world,core.read_ram)
            if frozen and pose:
                pose["moving"]=False
            room=(pose["group"],pose["number"]) if pose else None
            if room!=last_room:
                print("Presence map:",f"{room[0]:02X}:{room[1]:02X}" if room else "hidden (outside map or fading)",flush=True)
                last_room=room
            if world and world.avatar!=last_avatar:
                last_avatar=world.avatar
                print("Presence avatar:",last_avatar,flush=True)
            session.set_pose(pose)
            markers=actors.frame(world,session.peer_snapshot())
            if native and not frozen:
                markers=native.overlay(markers,world,native_pose)
            display.set_overlay(markers)
            if players:
                players.update(chat.available,markers,core.read_ram,core.snapshot)
                if players.trade.active and chat.opened:
                    chat.close_panel()
            stable=journal.observe(core.snapshot(),period)
            if stable is not None:
                session.queue_save(stable)
            receipt=session.last_receipt
            tag=f" • Saved to server (r{session.revision})" if receipt is not None and now-receipt<4 else ""
            if stable is not None:
                tag=" • "+session.status()
            if world and not tag:
                tag=f" • Nearby: {len(markers)}"
            display.set_status(prefix+tag)
            display.present()
            if frame_limit is not None and frames>=frame_limit:
                break
            target+=period
            lag=target-time.perf_counter()
            if lag>0:
                time.sleep(lag)
            elif lag < -period*3:
                target=time.perf_counter()
        # A normal window close may finish an in-flight autosave or request
        # a final safe overworld save. Never manufacture a save in a battle,
        # a cutscene, a trade confirmation, or during a disconnected session.
        if auto and not core.stop_requested:
            if (not auto.active and auto.enabled and session.status()=="Online"
                    and not (pvp and pvp.active)
                    and journal.candidate is None and not (players and players.trade_frozen)
                    and autosave_safe(world,core.read_ram,allow_moving=True)):
                auto.begin(core,world,"logout")
            if auto.active:
                display.mute(True)
                deadline=time.monotonic()+10
                while auto.active and time.monotonic()<deadline and not core.stop_requested:
                    if auto.step(core,journal,session):
                        frames+=1
                    time.sleep(period if auto.stage=="native" else .04)
                if auto.active:
                    print("WARNING: final auto-save did not finish before exit; last acknowledged server save retained.",flush=True)
        session.set_pose(None)
        if journal.candidate is not None:
            print("WARNING: SRAM changed too recently. Previous server checkpoint retained. "
                  "Save in game and wait for the server receipt before closing.",flush=True)
        if not session.wait_pending(5):
            print("WARNING: checkpoint was not acknowledged. Server may have committed it; "
                  "reopen this slot to check its last revision. No local fallback was written.",flush=True)
        print(f"Closed: {frames} frames, {display.video_frames} video updates, "
              f"{display.sample_frames} audio frames, {session.ack_count} server checkpoints acknowledged.",flush=True)
        return frames,display.video_frames,display.sample_frames,session.ack_count
    finally:
        if pvp:
            pvp.close()
        if players:
            players.close()
        if chat:
            chat.close()
        if core:
            core.close()
        if display:
            display.close()

def root_system():
    path=DATA_ROOT/"system" if FROZEN else ROOT/"runtime"/"system"
    path.mkdir(parents=True,exist_ok=True)
    return path

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=8765,help="Local developer server port")
    parser.add_argument("--server",help="HTTPS server URL; loopback HTTP is allowed for private tests")
    parser.add_argument("--native-peers",action="store_true",
                        help="Experimental native NPC peers on supported story maps")
    parser.add_argument("--autosave",action="store_true",
                        help="Experimental automatic native checkpoints on the verified US Gregar ROM")
    parser.add_argument("--tango-exe",type=Path,
                        help="Dedicated BNOnline Tango build for local PvP tests")
    args=parser.parse_args()
    if FROZEN:
        args.native_peers=True
        args.autosave=True
        if args.tango_exe is None:
            args.tango_exe=ROOT/"tango"/"tango.exe"
    address=args.server or ("https://64.23.226.84" if FROZEN else args.port)
    try:
        server_address(address)
    except ValueError as exc:
        parser.error(str(exc))
    if args.tango_exe and (not args.autosave or not args.tango_exe.is_file()):
        parser.error("--tango-exe requires an existing executable and --autosave.")
    if not 1<=args.port<=65535:
        parser.error("Invalid local server port.")
    if ctypes.sizeof(ctypes.c_void_p)!=8:
        parser.error("Use 64-bit Python.")
    if sys.platform!="win32":
        parser.error("This launcher package targets 64-bit Windows. Linux runs the automated core tests.")
    core=ROOT/"runtime"/"mgba_libretro.dll"
    sdl=ROOT/"runtime"/"SDL2.dll"
    if not (core.is_file() and sdl.is_file()):
        print("Please run Setup-Windows.cmd first, or put the two official DLLs in runtime/.")
        return 1
    selected=select(address,DATA_ROOT/"client-settings.json",sdl)
    if selected is None:
        return 0
    session=selected["session"]
    try:
        play(core,sdl,selected["rom"],session,selected["slot"],bindings=selected["bindings"],
             native_peers=args.native_peers,autosave=args.autosave,tango_exe=args.tango_exe)
        return 0
    finally:
        session.close()

if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("ERROR:",exc, file=sys.stderr)
        logging.exception("Client stopped")
        sys.exit(1)

