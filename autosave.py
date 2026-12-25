"""Opt-in US Gregar native autosave. Only the private, verified ROM is patched.

Addresses: Cyberworld Endless docs/rom/game-state.md and
docs/engine/emulation/memory.md (former game-call mailbox).
The game itself writes SRAM. A completed native call and valid SRAM
checksum are required before the frontend uploads a checkpoint.
"""
import hashlib
import struct
import time

from cartridge import SIZE
from overworld import GAMESTATE, TOOLKIT, PLAYER, FADE, CHAT_FLAGS
from trade_save import START, LENGTH, MASK, CHECKSUM, mask_block, checksum

ROM_SIZE = 0x800000
EXT_SIZE = 0x1000000
ROM_BASE = 0x08000000
HOOK = 0x080050EC
SAVE = 0x0803F76C
STUB = 0x08FFF000
MAILBOX = 0x0203FFF0
REQUEST = 0x424E5301
BUSY = REQUEST + 1
DONE = REQUEST + 2
REJECTED = REQUEST + 3
NAME = b"REXE6 G 20060110a US"
NAME_OFFSET = 0x1C70
INTERVAL = 45.0
MIN_GAP = 2.0
CALL_TIMEOUT = 12.0

# Verify the original callback and the native save entry before installing.
HOOK_SIGNATURE = bytes.fromhex("F0 B5 06 48 55 46 ED 6B 29 78 40 58 FE 46 00 47 FC F7 0E FA FC F7 24 FA F0 BD")
SAVE_SIGNATURE = bytes.fromhex("FE B5 00 24 01 E0 FE B5 01 24")


def trampoline(table):
    """An original Thumb-1 wrapper: request -> native save -> original callback."""
    code = bytearray()
    literals = []
    branches = []
    labels = {}

    def emit(*words):
        for word in words:
            code.extend(struct.pack("<H", word))

    def literal(reg, value):
        literals.append((len(code), reg, value))
        emit(0)

    def branch(kind, label):
        branches.append((len(code), kind, label))
        emit(0, 0) if kind == "bl" else emit(0)

    def label(name):
        labels[name] = len(code)

    def mov(dst, src):
        emit(0x4600 | ((dst & 8) << 4) | (src << 3) | (dst & 7))

    def mem(op, reg, base, offset, scale):
        emit(op | ((offset // scale) << 6) | (base << 3) | reg)

    # Recreate only the displaced callback prologue. Its own remaining
    # instructions and literal table are always executed from the local ROM.
    emit(0xB5F0)                    # push {r4-r7,lr}
    literal(0, MAILBOX)
    mem(0x6800,3,0,0,4)           # ldr r3,[r0]
    literal(2, REQUEST)
    emit(0x4293)                    # cmp r3,r2
    branch("bne", "resume")
    literal(1, GAMESTATE)
    mem(0x7800,3,1,0,1)           # ldrb r3,[r1]
    emit(0x2B04)                    # cmp r3,#4 (ordinary map update)
    branch("bne", "reject")
    emit(0x3201)                    # adds r2,#1 (BUSY)
    mem(0x6000,2,0,0,4)           # str r2,[r0]

    # Preserve the original low and high callee-saved registers around
    # the game call; r10 carries the game's toolkit.
    emit(0xB4F0)
    for r in range(4,8):
        mov(r,r+4)
    emit(0xB4F0)

    # Stock save callers preserve the map to return to, and the
    # overworld entry fields use the player's current 16.16 coordinates.
    literal(1, GAMESTATE)
    literal(2, PLAYER)
    mem(0x8800,3,1,4,2)           # current map id
    mem(0x8000,3,1,0x0C,2)        # saved map id
    for source,target in ((0x1C,0x24),(0x20,0x28),(0x24,0x2C)):
        mem(0x6800,3,2,source,4)
        mem(0x6000,3,1,target,4)
    mem(0x7800,3,2,0x10,1)        # facing
    emit(0x3130)                    # adds r1,#0x30
    mem(0x7000,3,1,0,1)

    emit(0x2000,0x2100,0x2200)     # no save arguments
    literal(3,SAVE | 1)
    branch("bl","call_r3")         # BL supplies a Thumb return address
    emit(0xBCF0)
    for r in range(4,8):
        mov(r+4,r)
    emit(0xBCF0)
    literal(0,MAILBOX)
    literal(2,DONE)
    mem(0x6000,2,0,0,4)
    branch("b","resume")

    label("reject")
    literal(0,MAILBOX)
    literal(2,REJECTED)
    mem(0x6000,2,0,0,4)

    label("resume")
    literal(0,table)                # original PC-relative table load
    mov(5,10)
    mem(0x6800,5,5,0x3C,4)
    literal(3,(HOOK+8) | 1)
    emit(0x4718)                    # bx r3
    label("call_r3")
    emit(0x4718)

    for offset,kind,target in branches:
        delta=labels[target]-(offset+4)
        if kind == "bl":
            struct.pack_into("<HH",code,offset,0xF000|((delta>>12)&0x7FF),
                             0xF800|((delta>>1)&0x7FF))
        elif kind == "bne":
            if not -256<=delta<=254:
                raise ValueError("Autosave conditional branch out of range.")
            struct.pack_into("<H",code,offset,0xD100|((delta>>1)&0xFF))
        else:
            if not -2048<=delta<=2046:
                raise ValueError("Autosave branch out of range.")
            struct.pack_into("<H",code,offset,0xE000|((delta>>1)&0x7FF))
    if len(code)%4:
        emit(0x46C0)
    for offset,reg,value in literals:
        delta=len(code)-((offset+4)&~3)
        if delta<0 or delta%4 or delta>1020:
            raise ValueError("Autosave literal out of range.")
        struct.pack_into("<H",code,offset,0x4800|(reg<<8)|(delta//4))
        code.extend(struct.pack("<I",value))
    return bytes(code)


def prepare(rom):
    if len(rom) not in (ROM_SIZE,EXT_SIZE):
        raise ValueError("Unsupported private ROM size.")
    hook,save,stub=HOOK-ROM_BASE,SAVE-ROM_BASE,STUB-ROM_BASE
    if (rom[hook:hook+len(HOOK_SIGNATURE)]!=HOOK_SIGNATURE
            or rom[save:save+len(SAVE_SIGNATURE)]!=SAVE_SIGNATURE):
        raise ValueError("Native game/save entry signature did not match.")
    # LDR r0,[pc,#24] in the original callback points here.
    table=struct.unpack_from("<I",rom,((hook+2+4)&~3)+24)[0]
    if table!=0x0800510C:
        raise ValueError("Unexpected game callback table.")
    body=trampoline(table)
    work=bytearray(rom)
    if len(work)==ROM_SIZE:
        work.extend(b"\xff"*ROM_SIZE)
    if any(b!=0xFF for b in work[stub:stub+len(body)]):
        raise ValueError("Private autosave ROM region is already in use.")
    work[stub:stub+len(body)]=body
    # Aligned LDR r3,[pc,#0]; BX r3; literal Thumb entry.
    struct.pack_into("<HHI",work,hook,0x4B00,0x4718,STUB|1)
    print("Autosave: private native save hook prepared.",flush=True)
    return bytes(work)


def mode(read):
    pointer=struct.unpack("<I",read(TOOLKIT,4))[0]
    return read(pointer,1)[0],read(GAMESTATE,1)[0]


def safe(world, read, allow_moving=False):
    if not world or not world.draw or (world.moving and not allow_moving):
        return False
    try:
        if mode(read)!=(4,4) or tuple(read(GAMESTATE+4,2))!=world.room:
            return False
        for address in (GAMESTATE+0x0A,GAMESTATE+0x10,FADE,FADE+3,
                        0x02011BC0,0x02009CD0,0x0200ACE0,0x0200ACF5):
            if read(address,1)[0]:
                return False
        if read(CHAT_FLAGS,1)[0]&0x80 or any(read(0x02011C6C,4)):
            return False
        def flag(n):
            return bool(read(0x02001C88+n//8,1)[0] & (0x80>>(n%8)))
        return flag(0x1714) and not any(flag(n) for n in (0x1706,0x1707,0x1717))
    except (ValueError,TypeError,IndexError,struct.error):
        return False


def checked_image(core, room, before_digest):
    image=core.snapshot()
    if len(image)!=SIZE:
        raise ValueError("Native save did not produce 32 KiB SRAM.")
    block=mask_block(image[START:START+LENGTH])
    if (block[NAME_OFFSET:NAME_OFFSET+20]!=NAME
            or struct.unpack_from("<I",block,0x1060)[0]!=0
            or struct.unpack_from("<I",block,CHECKSUM)[0]!=checksum(block)
            or core.read_ram(0x02000000+NAME_OFFSET,20)!=NAME
            or core.read_ram(0x02000000+MASK,4)!=block[MASK:MASK+4]
            or tuple(block[0x1B8C:0x1B8E])!=room):
        raise ValueError("Native save checksum, map or unmasked work RAM did not match.")
    if hashlib.sha256(image).hexdigest()==before_digest:
        raise ValueError("Native save did not produce a new checkpoint.")
    return image


class AutoSave:
    def __init__(self):
        self.stage="idle"
        self.enabled=True
        self.last_save=time.monotonic()
        self.last_room=None
        self.battle_seen=False
        self.reason="initial"
        self.trade_id=None
        self.trade_prepared=None
        self.started=0.0
        self.last_receipt=None
        self.safe_since=None

    @property
    def active(self):
        return self.stage!="idle"

    @property
    def label(self):
        return "Automatic save: "+("writing cartridge" if self.stage=="native" else "waiting for server")

    def observe(self, world, read, receipt):
        now=time.monotonic()
        if receipt!=self.last_receipt:
            self.last_receipt=receipt
            self.last_save=now
            self.reason=None
        try:
            if mode(read) in ((4,8),(4,12)):
                self.battle_seen=True
        except (ValueError,IndexError,struct.error):
            pass
        if world and world.draw:
            if self.last_room!=world.room:
                self.reason="map transition" if self.last_room is not None else "initial"
                self.last_room=world.room
            if self.battle_seen:
                self.reason="after battle"
                self.battle_seen=False
        if safe(world,read):
            if self.safe_since is None:
                self.safe_since=now
        else:
            self.safe_since=None

    def due(self):
        now=time.monotonic()
        if self.safe_since is None or now-self.safe_since<.3 or now-self.last_save<MIN_GAP:
            return None
        return self.reason or ("periodic" if now-self.last_save>=INTERVAL else None)

    def begin(self, core, world, reason, trade_id=None):
        if self.active or not self.enabled:
            return False
        try:
            if struct.unpack("<I",core.read_ram(MAILBOX,4))[0]!=0:
                raise ValueError("Reserved game-call mailbox is not clear.")
            self.before_digest=hashlib.sha256(core.snapshot()).hexdigest()
            self.room=world.room
            core.autosave_mailbox(REQUEST)
        except (ValueError,RuntimeError,struct.error) as exc:
            self.enabled=False
            print("Autosave disabled; manual save remains available:",exc,flush=True)
            return False
        self.trade_id=trade_id
        self.started=time.monotonic()
        self.stage="native"
        print("Autosave requested:",reason,flush=True)
        return True

    def step(self, core, journal, session):
        """Advance only the local native call or its durable server receipt."""
        if self.stage=="native":
            core.frame()
            marker=struct.unpack("<I",core.read_ram(MAILBOX,4))[0]
            if marker==REJECTED or (marker==REQUEST and time.monotonic()-self.started>CALL_TIMEOUT):
                core.autosave_mailbox(0)
                self.stage="idle"
                self.enabled=False
                print("Autosave request not run; manual saving remains available.",flush=True)
            elif marker==DONE:
                try:
                    image=checked_image(core,self.room,self.before_digest)
                except ValueError as exc:
                    raise RuntimeError("Autosave could not be verified; reopen the last server checkpoint: "+str(exc)) from exc
                core.autosave_mailbox(0)
                self.digest=hashlib.sha256(image).hexdigest()
                if not session.queue_save(image):
                    raise RuntimeError("Autosave checkpoint was not queued; reopen the server slot.")
                journal.previous=image
                journal.candidate=None
                journal.age=0.0
                self.stage="upload"
            elif marker not in (REQUEST,BUSY) or time.monotonic()-self.started>CALL_TIMEOUT:
                raise RuntimeError("Autosave call did not finish safely; reopen the last server checkpoint.")
            return True
        if self.stage=="upload":
            with session.lock:
                complete=session.pending is None and session.digest==self.digest
                ended=session.state.startswith("Session ended")
            if ended:
                raise RuntimeError("Autosave server session ended; reopen the server slot.")
            if complete:
                self.stage="idle"
                self.last_save=time.monotonic()
                self.last_receipt=session.last_receipt
                self.reason=None
                if self.trade_id:
                    self.trade_prepared=self.trade_id
                self.trade_id=None
                print("Autosave acknowledged by server.",flush=True)
        return False
