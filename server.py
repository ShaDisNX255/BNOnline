"""Phase 5 loopback game service and optional private administration listener."""
import argparse
import getpass
import re
import secrets
import sys
import json
import os
import socket
import sqlite3
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from store import DEFAULT_DB, Problem, Store, require
from cartridge import CartridgeStore, identity
from presence import Presence, PROTOCOL as PRESENCE_PROTOCOL
from chat import Chat, PROTOCOL as CHAT_PROTOCOL, NOTICE
from interactions import Interactions, PROTOCOL as INTERACTION_PROTOCOL

WEB = Path(__file__).resolve().parent / "ui"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/lab.js": ("lab.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


class LocalServer(ThreadingHTTPServer):
    def __init__(self, path=DEFAULT_DB, port=8765, handler=None):
        self.store = CartridgeStore(path)
        self.presence = Presence()
        self.chat = Chat(self.store)
        self.interactions = Interactions(self.store, self.presence)
        self.auth_times = deque()
        self.auth_lock = threading.Lock()
        super().__init__(("127.0.0.1", port), handler or Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.host}"

    def check_rate(self):
        # All clients are on the same machine. Bound expensive password attempts.
        with self.auth_lock:
            now = time.monotonic()
            while self.auth_times and self.auth_times[0] < now - 60:
                self.auth_times.popleft()
            require(len(self.auth_times) < 20, "Wait a minute before signing in again.", 429)
            self.auth_times.append(now)


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalSaveLab"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(6)

    def log_message(self, *args):
        # Never print URL parameters, tokens, request data or passwords.
        pass

    def send_data(self, status, body, mime="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def token(self):
        header = self.headers.get("Authorization", "")
        return header[7:] if header.startswith("Bearer ") else ""

    def read_json(self, limit=4096):
        require(self.headers.get_content_type() == "application/json", "Send JSON.", 415)
        require(not self.headers.get("Transfer-Encoding"), "Use a fixed content length.")
        size = self.headers.get("Content-Length", "")
        require(self.headers.get_all("Content-Length") == [size] and size.isascii()
                and size.isdigit() and len(size) < 6 and 0 < int(size) <= limit,
                f"Use a request body of at most {limit} bytes.", 413)
        try:
            obj = json.loads(self.rfile.read(int(size)).decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            raise Problem(400, "Invalid JSON.") from None
        require(isinstance(obj, dict), "Expected a JSON object.")
        return obj

    def dispatch(self):
        require(self.headers.get_all("Host") == [self.server.host], "Use the printed local URL.", 403)
        require(self.headers.get("Origin", self.server.url) == self.server.url,
                "Use the local test page.", 403)
        return self.route()

    def route(self):
        service = self.server.store
        if self.command == "GET":
            if self.path in FILES:
                file, mime = FILES[self.path]
                return self.send_data(200, (WEB / file).read_bytes(), mime)
            if self.path == "/api/health":
                return self.send_data(200, {"online": True})
            if self.path == "/api/saves":
                return self.send_data(200, service.summary(self.token()))
            if self.path == "/api/chat/info":
                return self.send_data(200, {"protocol": CHAT_PROTOCOL, "notice": NOTICE})
            if self.path == "/api/interactions/info":
                return self.send_data(200, {"protocol": INTERACTION_PROTOCOL})
            if self.path == "/api/presence/info":
                return self.send_data(200, {"protocol": PRESENCE_PROTOCOL})
            if self.path == "/api/cartridge/info":
                return self.send_data(200, identity())
            if self.path == "/api/cartridge/slots":
                return self.send_data(200, service.cartridge_slots(self.token()))
        elif self.path.startswith("/api/chat/"):
            return self.send_data(200, self.server.chat.player_call(
                self.token(), self.path.removeprefix("/api/chat/"), self.read_json()))
        elif self.path == "/api/interactions":
            body = self.read_json()
            require(set(body) == {"slot", "lease", "ready", "action"}, "Invalid interaction fields.")
            return self.send_data(200, self.server.interactions.call(self.token(), **body))
        elif self.path == "/api/presence":
            body = self.read_json()
            require(set(body) == {"slot","lease","position"}, "Invalid presence fields.")
            return self.send_data(200, self.server.presence.update(service,self.token(),**body))
        elif self.path == "/api/cartridge/name":
            body = self.read_json()
            require(set(body) == {"slot","name"}, "Choose a slot and character name.")
            return self.send_data(200, service.name_character(self.token(), **body))
        elif self.path == "/api/cartridge/open":
            body = self.read_json()
            require(set(body) == {"slot"}, "Choose one slot.")
            return self.send_data(200, service.open_slot(self.token(), **body))
        elif self.path == "/api/cartridge/status":
            body = self.read_json()
            require(set(body) == {"slot", "lease"}, "Invalid slot session fields.")
            return self.send_data(200, service.cartridge_status(self.token(), **body))
        elif self.path == "/api/cartridge/checkpoint":
            body = self.read_json(65536)
            require(set(body) == {"slot", "lease", "base", "request_id", "game", "format",
                                  "sha256", "image"}, "Invalid checkpoint fields.")
            result = service.checkpoint(self.token(), **body)
            if not result["replay"]:
                print(f"Checkpoint accepted: slot {result['slot']} revision {result['revision']} "
                      f"SHA-256 {result['sha256'][:16]}", flush=True)
            return self.send_data(200, result)
        elif self.path in ("/api/register", "/api/login"):
            self.server.check_rate()
            body = self.read_json()
            require(set(body) == {"name", "password"}, "Provide name and password.")
            token = service.authenticate(**body, register=self.path == "/api/register")
            return self.send_data(200, {"token": token})
        elif self.path == "/api/logout":
            service.logout(self.token())
            return self.send_data(200, {"ok": True})
        elif self.path == "/api/action":
            body = self.read_json()
            require(set(body) == {"action", "request_id", "slot", "base"}, "Invalid action fields.")
            result = service.apply(self.token(), **body)
            if (self.headers.get("X-Test-Lose-Reply") == "1" and body["action"] == "buy"
                    and not result["replay"]):
                # Only entered after apply's SQL COMMIT. Intentionally return no status line.
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            return self.send_data(200, result)
        raise Problem(404, "No such route.")

    def handle_call(self):
        try:
            try:
                self.dispatch()
            except Problem as exc:
                self.send_data(exc.status, {"error": str(exc)})
            except UnicodeError:
                self.send_data(400, {"error": "Use valid Unicode text."})
            except sqlite3.Error:
                self.send_data(503, {"error": "Storage unavailable. Recheck the latest receipt."})
        except (ConnectionError, socket.timeout):
            pass

    do_GET = do_POST = handle_call


ADMIN_FILES = {
    "/": ("moderation.html", "text/html; charset=utf-8"),
    "/moderation.js": ("moderation.js", "text/javascript; charset=utf-8"),
    "/moderation.css": ("moderation.css", "text/css; charset=utf-8"),
}


class AdminHandler(Handler):
    server_version = "BNOnlineAdmin"

    def route(self):
        if self.command == "GET" and self.path in ADMIN_FILES:
            file, mime = ADMIN_FILES[self.path]
            return self.send_data(200, (WEB / file).read_bytes(), mime)
        if self.command == "POST" and self.path.startswith("/api/admin/"):
            self.server.check_admin(self.token())
            body=self.read_json()
            return self.send_data(200,self.server.chat.admin_call(
                self.path.removeprefix("/api/admin/"),body))
        raise Problem(404,"No such administration route.")


class AdminServer(ThreadingHTTPServer):
    def __init__(self,chat,port,secret):
        self.chat=chat
        self.secret=secret.encode("ascii")
        self.failed=deque()
        self.auth_lock=threading.Lock()
        super().__init__(("127.0.0.1",port),AdminHandler)
        self.host=f"127.0.0.1:{self.server_port}"
        self.url=f"http://{self.host}"

    def check_admin(self,token):
        if secrets.compare_digest(self.secret,token.encode("utf-8")):
            return
        with self.auth_lock:
            t=time.monotonic()
            while self.failed and self.failed[0]<t-60:
                self.failed.popleft()
            require(len(self.failed)<10,"Too many failed admin sign-ins.",429)
            self.failed.append(t)
        raise Problem(401,"Invalid administration token.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--admin", action="store_true",help="Enable private owner dashboard")
    parser.add_argument("--admin-port", type=int, default=8766)
    args = parser.parse_args()
    secret=None
    if args.admin:
        secret=os.environ.get("BNONLINE_ADMIN_TOKEN")
        if not secret:
            if not sys.stdin.isatty():
                parser.error("Set BNONLINE_ADMIN_TOKEN for noninteractive administration.")
            secret=getpass.getpass("Admin token (24–128 URL-safe characters): ")
        if not re.fullmatch(r"[A-Za-z0-9_-]{24,128}",secret):
            parser.error("Choose a random token with 24–128 URL-safe characters.")
        if not 1<=args.admin_port<=65535 or args.admin_port==args.port:
            parser.error("Choose a separate admin port.")
    try:
        server = LocalServer(args.db, args.port)
    except (OSError, sqlite3.Error) as exc:
        parser.exit(1, f"Could not start the local service. {exc}\n"
                       "If it is running already, use its printed URL or choose another --port.\n")
    with server:
        admin=None
        if args.admin:
            try:
                admin=AdminServer(server.chat,args.admin_port,secret)
            except OSError as exc:
                parser.exit(1,f"Could not start the administration listener: {exc}\n")
            threading.Thread(target=admin.serve_forever,daemon=True).start()
        print("BNOnline beta server / loopback backend")
        if admin:
            print("Private administration:",admin.url,flush=True)
        print("Open", server.url, flush=True)
        print("Database", server.store.path)
        print("Keep this window open. Ctrl+C stops the service.")
        if not args.no_browser:
            threading.Thread(target=webbrowser.open, args=(server.url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nLocal service stopped.")
        finally:
            if admin:
                admin.shutdown()
                admin.server_close()


if __name__ == "__main__":
    main()
