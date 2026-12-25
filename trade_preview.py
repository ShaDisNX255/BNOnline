"""Original pixel-art trade window and two-sided confirmation."""
import hashlib
import struct
import textwrap
import time

from chat_font import Canvas, INK, DIM, TEAL, GOLD, RED
from chip_inventory import Catalog, code_name
from chat_skin import get_skin
from trade_save import SavedPack, live_plan

BG = (19, 38, 50, 255)
PANEL = (79, 93, 160, 255)
BORDER = (167, 194, 214, 255)
BOX = (30, 50, 95, 255)
ACTIVE = (57, 110, 139, 255)
DARK_INK = (18, 37, 56, 255)
LIST = (6, 64, 274, 162)
ROW_H = 12
ROWS = 13
SPARES = (6, 30, 86, 24)
ALL = (96, 30, 78, 24)
SORT = (178, 30, 102, 24)
OFFER = (204, 290, 84, 24)
CONFIRM = (292, 290, 104, 24)
CLOSE = (398, 290, 76, 24)


def inside(rect, x, y):
    a, b, w, h = rect
    return a <= x < a+w and b <= y < b+h


class TradePreview:
    def __init__(self, rom, transport):
        self.transport = transport
        self.skin = get_skin()
        self.catalog = None
        self.catalog_error = ""
        try:
            self.catalog = Catalog(rom)
        except (ValueError, TypeError, IndexError, struct.error) as exc:
            self.catalog_error = str(exc)
            print("Trade catalog unavailable:", exc, flush=True)
        self.state = None
        self.inventory = ()
        self.last_read = 0
        self.error = ""
        self.note = ""
        self.selected = None
        self.offset = 0
        self.show_all = False
        self.sort = 0
        self.last_frame = None
        self.read = self.snapshot = None
        self.confirmed_revision = None
        self.autosave = False
        self.preparing_save = False
        self.prepared_id = None

    @property
    def active(self):
        return self.state is not None

    def rows(self):
        rows = [r for r in self.inventory if self.show_all or r[4] > 0]
        if self.sort == 1:
            rows.sort(key=lambda r: (self.catalog.records[r[0]]["name"].casefold(), r[0], r[1]))
        elif self.sort == 2:
            rows.sort(key=lambda r: (r[1], r[0]))
        return rows

    def update(self, state, read, note="", snapshot=None):
        self.read, self.snapshot = read, snapshot
        previous = self.state["id"] if self.state else None
        self.state = state
        if not state:
            self.inventory = ()
            self.selected = None
            self.last_frame = None
            return
        if state["id"] != previous:
            self.confirmed_revision = None
            self.last_read = -1e9
            self.last_frame = None
            self.selected = None
            self.offset = 0
            self.show_all = False
            self.preparing_save = self.autosave and self.prepared_id!=state["id"]
            self.note = "Preparing automatic save..." if self.preparing_save else ""
        if note:
            self.note = note
        now = time.monotonic()
        if now - self.last_read >= .5:
            self.last_read = now
            try:
                if not self.catalog or read is None:
                    raise ValueError(self.catalog_error or "Work RAM unavailable.")
                self.inventory = self.catalog.inventory(read)
                self.error = ""
            except (ValueError, TypeError, IndexError, struct.error) as exc:
                message = str(exc)
                if message != self.error:
                    print("Trade inventory unavailable:", message, flush=True)
                self.error = message
                self.inventory = ()
            rows = self.rows()
            if self.selected not in [r[:2] for r in rows]:
                self.selected = rows[0][:2] if rows else None
            self.offset = min(self.offset, max(0, len(rows)-ROWS))

    def auto_saved(self, trade_id, success):
        self.prepared_id=trade_id
        self.preparing_save=False
        self.note=("Auto-save acknowledged. Choose a chip." if success else
                   "Auto-save unavailable here. Save in game if needed.")
        self.last_frame=None

    def selected_row(self):
        return next((r for r in self.inventory if r[:2] == self.selected), None)

    def scroll_by(self, amount):
        self.offset = max(0, min(self.offset+amount, max(0, len(self.rows())-ROWS)))

    def move(self, amount):
        rows = self.rows()
        if not rows:
            return
        i = next((i for i,r in enumerate(rows) if r[:2] == self.selected), 0)
        i = max(0, min(len(rows)-1, i+amount))
        self.selected = rows[i][:2]
        if i < self.offset:
            self.offset = i
        elif i >= self.offset+ROWS:
            self.offset = i-ROWS+1

    def offer(self):
        if self.preparing_save:
            self.note = "Wait for automatic save."
            return
        row = self.selected_row()
        if not self.state or not row or row[4] <= 0 or self.error:
            self.note = "Select a spare chip first."
            return
        chip, code = row[:2]
        if self.catalog.records[chip]["category"] != "Standard":
            self.note = "Only Standard chips for this test."
            return
        if not self.transport.submit(action="preview_offer", id=self.state["id"], chip=chip, code=code):
            self.note = "Request busy. Try again."
        else:
            self.note = "Offer sent. Review both offers."

    def confirm(self):
        if self.preparing_save:
            self.note = "Wait for automatic save."
            return
        state = self.state
        if not state or state["mine_confirmed"]:
            return
        if not self.catalog or self.error:
            self.note = "Inventory unavailable."
            return
        if not state["enabled"]:
            self.note = "Trading disabled on server."
            return
        if not state["mine"] or not state["theirs"]:
            self.note = "Both players must offer a chip."
            return
        try:
            session = self.transport.session
            with session.lock:
                revision, digest = session.revision, session.digest
                pending = session.pending is not None
            if not revision or pending or self.snapshot is None or self.read is None:
                raise ValueError("Save in game before trading.")
            image = self.snapshot()
            if hashlib.sha256(image).hexdigest() != digest:
                raise ValueError("Save in game and wait for the receipt.")
            saved = SavedPack(image, self.catalog)
            if saved.rows != self.catalog.inventory(self.read):
                raise ValueError("Live inventory changed. Save in game first.")
            # Preflight the live update before the server can commit the exchange.
            after = saved.exchange(state["mine"], state["theirs"])
            live_plan(self.read,image,after,self.catalog)
            if not self.transport.submit(action="preview_confirm", id=state["id"],
                                         generation=state["generation"], revision=revision,
                                         sha256=digest):
                self.note = "Request busy. Try again."
            else:
                self.confirmed_revision = revision
                self.note = "Confirming. Wait for both players."
        except (ValueError, TypeError, IndexError, struct.error) as exc:
            self.note = str(exc)
            print("Trade confirmation unavailable:", exc, flush=True)

    def dismiss(self):
        if self.state:
            if self.transport.submit(action="preview_close", id=self.state["id"]):
                self.note = "Closing trade..."
            else:
                self.note = "Request busy. Try again."

    def click(self, x, y):
        if inside(SPARES, x, y) or inside(ALL, x, y):
            self.show_all = inside(ALL, x, y)
            self.offset = 0
            rows = self.rows()
            self.selected = rows[0][:2] if rows else None
        elif inside(SORT, x, y):
            self.sort = (self.sort+1)%3
            self.offset = 0
            rows = self.rows()
            self.selected = rows[0][:2] if rows else None
        elif inside(LIST, x, y):
            index = self.offset+(y-LIST[1]-3)//ROW_H
            rows = self.rows()
            if y >= LIST[1]+3 and self.offset <= index < min(len(rows), self.offset+ROWS):
                self.selected = rows[index][:2]
        elif inside(OFFER, x, y):
            self.offer()
        elif inside(CONFIRM, x, y):
            self.confirm()
        elif inside(CLOSE, x, y):
            self.dismiss()

    def key(self, scan):
        if scan in (82, 81, 75, 78):
            self.move({82:-1, 81:1, 75:-ROWS, 78:ROWS}[scan])
        elif scan in (40, 88):
            self.offer()
        elif scan == 6:  # C
            self.confirm()

    def pad_action(self, pressed):
        if 0 in pressed:
            self.dismiss()
        elif 8 in pressed:
            self.offer()
        elif 3 in pressed:
            self.confirm()
        elif 4 in pressed:
            self.move(-1)
        elif 5 in pressed:
            self.move(1)
        elif 10 in pressed:
            self.move(-ROWS)
        elif 11 in pressed:
            self.move(ROWS)

    @staticmethod
    def panel(c, rect, fill=BOX):
        x,y,w,h = rect
        c.rect(x,y,w,h,BORDER)
        c.rect(x+1,y+1,w-2,h-2,fill)

    def button(self, c, rect, label, active=False):
        self.panel(c, rect, ACTIVE if active else PANEL)
        x,y,w,h = rect
        c.text(x+5,y+(h-9)//2,label,INK,(w-10)//6)

    def chip_label(self, offer):
        if not offer:
            return "No chip offered"
        chip,code = offer["chip"],offer["code"]
        if self.catalog and self.catalog.valid(chip,code):
            return self.catalog.records[chip]["name"]+" "+code_name(code)
        return "Unknown #%03d %s" % (chip,code_name(code))

    def draw_art(self, c, chip, x, y):
        art = self.catalog.art(chip) if self.catalog else None
        if art is None:
            self.panel(c, (x, y, 56, 48))
            return
        # Canvas is RGBA, 480 pixels wide; blit each original tile-decoded row.
        for row in range(48):
            start = ((y+row)*480+x)*4
            c.pixels[start:start+56*4] = art[row*56*4:(row+1)*56*4]

    def draw_offer(self, c, x, label, offer, confirmed):
        self.panel(c, (x, 228, 232, 58), PANEL)
        if offer:
            self.draw_art(c, offer["chip"], x+5, 233)
        c.text(x+66, 233, label, TEAL, 26)
        c.text(x+66, 249, self.chip_label(offer), INK, 26)
        c.text(x+66, 266, "CONFIRMED" if confirmed else "NOT CONFIRMED",
               TEAL if confirmed else GOLD, 26)

    def frame(self):
        key = (self.state, self.inventory, self.error, self.note, self.selected,
               self.offset, self.show_all, self.sort)
        if key == self.last_frame or not self.state:
            return None
        self.last_frame = key
        c = Canvas()
        if self.skin:
            c.pixels[:] = self.skin.base
        else:
            self.panel(c,(0,0,480,320),BG)
        heading=DARK_INK if self.skin else DIM
        c.text(8,8,"CHIP TRADE",TEAL)
        c.text(410,8,str(self.state["seconds"])+"s",GOLD,10)
        c.text(218,8,self.state["player"],INK,24)
        self.button(c,SPARES,"SPARES",not self.show_all)
        self.button(c,ALL,"ALL",self.show_all)
        self.button(c,SORT,("ID","NAME","CODE")[self.sort])
        c.text(12,55,"CHIP                 CODE      SPARE",heading)
        rows = self.rows()
        self.panel(c,LIST)
        for i,row in enumerate(rows[self.offset:self.offset+ROWS]):
            chip,code,have,used,spare = row
            x,y = 10,LIST[1]+3+i*ROW_H
            if row[:2] == self.selected:
                c.rect(8,y,270,ROW_H,ACTIVE)
            name = self.catalog.records[chip]["name"]
            color = INK if spare else DIM
            c.text(x,y,name,color,20)
            c.text(138,y,code_name(code),TEAL)
            c.text(210,y,str(spare),color,5)
        if not rows:
            c.text(12,72,"Inventory unavailable." if self.error else "No chips in this view.",DIM)
        c.text(286,32,"SELECTED CHIP",heading)
        self.panel(c,(286,46,188,180))
        row = self.selected_row()
        if row:
            chip,code,have,used,spare = row
            rec = self.catalog.records[chip]
            c.text(294,54,rec["name"],INK,28)
            self.draw_art(c, chip, 294, 69)
            c.text(358,70,"CODE "+code_name(code),TEAL,18)
            c.text(358,85,rec["category"],DIM,18)
            power = rec["power"]
            c.text(358,101,"ATK "+(str(power) if power is not None else "-"),DIM,18)
            c.rect(292,123,176,1,BORDER)
            c.text(294,133,"IN PACK: "+str(have),INK)
            c.text(294,150,"IN FOLDERS: "+str(used),INK)
            c.text(294,167,"SPARE COPIES: "+str(spare),TEAL if spare else RED)
            c.text(294,194,("Standard chips only" if rec["category"] != "Standard"
                            else "Available to offer" if spare else "Protected by folders"),GOLD,28)
        else:
            c.text(294,54,"Select a chip.",DIM)
        state = self.state
        self.draw_offer(c, 6, "YOUR OFFER", state["mine"], state["mine_confirmed"])
        self.draw_offer(c, 242, "THEIR OFFER", state["theirs"], state["theirs_confirmed"])
        msg = self.error or self.note or "Save in game before trading."
        for i, line in enumerate(textwrap.wrap(msg, 31)[:2]):
            c.text(8,292+i*11,line,RED if self.error else (DARK_INK if self.skin else GOLD),31)
        self.button(c,OFFER,"OFFER",bool(row and row[4] and not self.error))
        self.button(c,CONFIRM,"CONFIRMED" if state["mine_confirmed"] else "CONFIRM",
                    bool(state["enabled"] and state["mine"] and state["theirs"] and
                         not state["mine_confirmed"]))
        self.button(c,CLOSE,"CLOSE")
        return bytes(c.pixels)
