"""Original SDL player menu and invitation HUD; independent of chat artwork."""
import http.client
import threading
import time

from chat_font import Canvas, W, H, INK, DIM, TEAL, GOLD, RED
from trade_preview import TradePreview
from chat_skin import get_skin

BORDER = (167, 194, 214, 255)
BG = (95, 110, 183, 255)
HEADER = (20, 74, 94, 255)
BUTTON = (79, 93, 160, 255)
LIGHT = (169, 193, 213, 255)
DARK_INK = (19, 40, 57, 255)
MUTED = (193, 201, 221, 255)

MENU_W, MENU_H = 218, 106
INVITE = (66, 4, 348, 82)
ACCEPT = (108, 58, 126, 22)
DECLINE = (246, 58, 126, 22)
CANCEL = (174, 58, 132, 22)


def menu_rows(x, y):
    return [(x+8, y+28+i*24, MENU_W-16, 21) for i in range(3)]


def inside(rect, x, y):
    a, b, w, h = rect
    return a <= x < a + w and b <= y < b + h


class InviteTransport:
    def __init__(self, session):
        self.session = session
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.ready = False
        self.action = None
        self.busy = False
        self.data = {}
        self.data_at = 0.0
        self.error = ""
        self.error_until = 0
        self.worker = threading.Thread(target=self.watch, daemon=True)
        self.worker.start()

    def set_ready(self, ready):
        with self.lock:
            self.ready = ready
            if not ready:
                self.action = None

    def submit(self, **action):
        with self.lock:
            if not self.ready or self.action is not None or self.busy:
                return False
            self.action = action
            return True

    def snapshot(self):
        with self.lock:
            return self.data, self.error if time.monotonic() < self.error_until else ""

    def watch(self):
        while not self.stop.is_set():
            with self.lock:
                ready = self.ready
                action = self.action if ready else None
                self.action = None
                self.busy = action is not None
            try:
                data = self.session.request("interactions", dict(
                    slot=self.session.slot, lease=self.session.lease,
                    ready=ready, action=action))
                with self.lock:
                    self.data = data
                    self.data_at = time.monotonic()
                    self.busy = False
                    if action is not None:
                        self.error = ""
            except PermissionError:
                with self.lock:
                    self.data = {}
                    self.data_at = time.monotonic()
                    self.error = "Interaction session ended."
                    self.error_until = time.monotonic() + 8
                    self.busy = False
                return
            except (RuntimeError, OSError, ValueError, http.client.HTTPException) as exc:
                if action is not None:
                    print("Trade/interaction rejected:", exc, flush=True)
                with self.lock:
                    self.error = str(exc)
                    self.error_until = time.monotonic() + 5
                    self.busy = False
            self.stop.wait(.35)

    def close(self):
        self.stop.set()
        self.worker.join(2.5)


class PlayerOverlay:
    def __init__(self, session, rom):
        self.transport = InviteTransport(session)
        self.trade = TradePreview(rom, self.transport)
        self.skin = get_skin()
        self.available = False
        self.markers = []
        self.menu = None
        self.invite = None
        self.notice = ""
        self.last_frame = None
        self.pvp_enabled = False

    def update(self, allowed, markers, read=None, snapshot=None):
        self.available = bool(allowed)
        self.transport.set_ready(self.available)
        self.markers = list(markers) if self.available else []
        data, error = self.transport.snapshot()
        self.invite = data.get("invite") if self.available else None
        self.notice = (error or data.get("notice") or "") if self.available else ""
        self.trade.update(data.get("preview") if self.available else None, read, error, snapshot)
        if (not self.available or self.invite or self.trade.active or
                self.menu and not any(m[2] == self.menu[0] for m in self.markers)):
            self.menu = None

    @property
    def trade_frozen(self):
        if self.trade.active:
            return True
        # A completion notice can arrive ahead of the checkpoint heartbeat.
        # Keep the emulator paused until its committed revision is installed.
        with self.transport.session.lock:
            revision=self.transport.session.revision
        data,_=self.transport.snapshot()
        return (self.trade.confirmed_revision==revision and
                (data.get("notice") or "").startswith("Trade complete."))

    @property
    def opened(self):
        return self.menu is not None or self.trade.active

    @property
    def visible(self):
        return self.available and bool(self.menu or self.invite or self.notice or self.trade.active)

    def dismiss(self):
        if self.trade.active:
            self.trade.dismiss()
        else:
            self.menu = None

    def right_click(self, x, y):
        if self.trade.active:
            return True
        if not self.available or self.invite:
            return False
        # The final SDL markers include the actual displayed positions of
        # both native NPC peers (name-only markers) and fallback actors.
        hits = [m for m in self.markers
                if (abs(x - m[0]) <= 10 and m[1] - 30 <= y <= m[1] + 3)
                or (abs(x - m[0]) <= max(12, len(m[2]) * 2 + 2)
                    and m[1] - 39 <= y <= m[1] - 14)]
        if not hits:
            was_open = self.opened
            self.menu = None
            return was_open
        marker = min(hits, key=lambda m: (abs(x-m[0]) + abs(y-(m[1]-12)), -m[1], m[2]))
        self.menu = (marker[2], min(max(4, x*2+8), W-MENU_W-4),
                     min(max(4, y*2-30), H-MENU_H-4))
        return True

    def click(self, x, y, chat):
        if not self.available:
            return False
        if self.trade.active:
            self.trade.click(x,y)
            return True
        if self.menu:
            name, left, top = self.menu
            rows = menu_rows(left, top)
            for i, rect in enumerate(rows):
                if inside(rect, x, y):
                    if i == 2:
                        chat.open_pm(name)
                    else:
                        if i == 0 and not self.pvp_enabled:
                            self.notice = "PvP needs --tango-exe and --autosave."
                        else:
                            self.transport.submit(action="invite",
                                                  kind=("battle", "trade")[i], target=name)
                    break
            self.menu = None
            return True
        if self.invite:
            if self.invite["outgoing"]:
                if inside(CANCEL, x, y):
                    self.transport.submit(action="cancel", id=self.invite["id"])
                    return True
            else:
                for rect, action in ((ACCEPT, "accept"), (DECLINE, "decline")):
                    if inside(rect, x, y):
                        if action != "accept" or self.invite["kind"] != "battle" or self.pvp_enabled:
                            self.transport.submit(action=action, id=self.invite["id"])
                        return True
            return inside(INVITE, x, y)
        return False

    def panel(self, c, rect):
        x, y, w, h = rect
        c.rect(x, y, w, h, BORDER)
        c.rect(x+1, y+1, w-2, h-2, BG)
        if self.skin:
            self.skin.draw_box(c, "panel", rect)
        self.header(c, (x+2, y+2, w-4, 22))

    def header(self, c, rect):
        x, y, w, h = rect
        c.rect(x, y, w, h, HEADER)
        if self.skin:
            self.skin.draw_box(c, "header", rect)

    def button(self, c, rect, label, primary=False, disabled=False, centered=True):
        x, y, w, h = rect
        primary = primary and not disabled
        c.rect(x, y, w, h, BORDER)
        c.rect(x+1, y+1, w-2, h-2, LIGHT if primary else BUTTON)
        if self.skin:
            self.skin.draw_box(c, "primary" if primary else "secondary", rect)
        color = MUTED if disabled else (DARK_INK if primary else INK)
        text_x = x+max(6, (w-len(label)*6)//2) if centered else x+10
        c.text(text_x, y+(h-9)//2, label, color, (w-16)//6)

    def frame(self):
        if self.trade.active:
            self.last_frame = None
            return self.trade.frame()
        key = (self.menu, self.invite, self.notice, self.pvp_enabled)
        if key == self.last_frame:
            return None
        self.last_frame = key
        c = Canvas()
        if self.menu:
            name, x, y = self.menu
            self.panel(c, (x, y, MENU_W, MENU_H))
            c.text(x+9, y+8, name, INK, 24)
            if self.skin:
                self.skin.draw(c, "close", x+MENU_W-25, y+4)
            else:
                c.text(x+MENU_W-16, y+8, "X", INK)
            labels = ("Challenge to battle" if self.pvp_enabled else "PvP (Tango required)",
                      "Trade chips", "Private message")
            for i, (rect, label) in enumerate(zip(menu_rows(x, y), labels)):
                self.button(c, rect, label, primary=i==0,
                            disabled=i==0 and not self.pvp_enabled, centered=False)
        if self.invite:
            inv = self.invite
            self.panel(c, INVITE)
            kind = "Battle" if inv["kind"] == "battle" else "Chip trade"
            c.text(76, 12, kind+" request", INK)
            countdown = str(inv["seconds"])+"s"
            c.text(402-len(countdown)*6, 12, countdown, GOLD)
            direction = "To" if inv["outgoing"] else "From"
            c.text(76, 31, f"{direction}: {inv['player']}", INK, 52)
            label = ("Waiting for response..." if inv["outgoing"] else
                     "Accept to begin battle." if inv["kind"] == "battle" else
                     "Accept to open chip trade.")
            if inv["kind"] == "battle" and not self.pvp_enabled:
                label = "PvP requires the Tango client."
            c.text(76, 44, label, MUTED, 52)
            if inv["outgoing"]:
                self.button(c, CANCEL, "Cancel")
            else:
                self.button(c, ACCEPT, "Accept", primary=True,
                            disabled=inv["kind"]=="battle" and not self.pvp_enabled)
                self.button(c, DECLINE, "Decline")
        elif self.notice:
            self.header(c, (6, 4, 468, 22))
            c.text(14, 10, self.notice, INK, 75)
        return bytes(c.pixels)

    def close(self):
        self.transport.close()
