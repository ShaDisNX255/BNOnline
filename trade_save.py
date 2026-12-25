"""US Gregar SRAM chip exchange. Only the main saved block is edited.
Layout: Tango BN6 save dataview and Cyberworld Endless ROM/pack notes.
"""
from datetime import datetime
import struct
import time

from chip_inventory import PACK_IDS, PACK_STRIDE, FOLDERS, FOLDER_SIZE, FOLDER_PTR, PACK_PTR, TOOLKIT
from cartridge import SIZE
from store import require

START = 0x100
LENGTH = 0x6710
MASK = 0x1064
CHECKSUM = 0x1C6C
FOLDER = 0x2178
PACK = 0x2230
NEXT_STAMP = 0x65B4
KEYS = 0x08A0
MARKS = 0x4C20
FLAGS = 0x1C88
LIBRARY = 0x1E20
MAX_AGE = 300


def mask_block(block):
    key = bytes(block[MASK:MASK+4])
    result = bytearray(b ^ key[0] for b in block)
    result[MASK:MASK+4] = key
    return result


def checksum(block):
    return sum(block) - sum(block[CHECKSUM:CHECKSUM+4]) + 0x72


class SavedPack:
    def __init__(self, image, catalog):
        if len(image) != SIZE:
            raise ValueError("Unexpected SRAM size.")
        self.image = image
        self.catalog = catalog
        self.block = mask_block(image[START:START+LENGTH])
        b = self.block
        if (b[0x1C70:0x1C84] != b"REXE6 G 20060110a US"
                or struct.unpack_from("<I", b, 0x1060)[0] != 0
                or struct.unpack_from("<I", b, CHECKSUM)[0] != checksum(b)):
            raise ValueError("Unrecognized or invalid Gregar save checksum.")
        if not 1 <= b[0x1C09] <= FOLDERS:
            raise ValueError("Unrecognized saved folder count.")
        self.rows = catalog.decode_inventory(
            b[FOLDER:FOLDER+FOLDERS*FOLDER_SIZE],
            b[PACK:PACK+PACK_IDS*PACK_STRIDE])

    def find(self, offer):
        chip, code = offer["chip"], offer["code"]
        record = self.catalog.records.get(chip)
        if (not record or record["category"] != "Standard"
                or not self.catalog.valid(chip, code)):
            raise ValueError("Only valid Standard chips can be traded in this test.")
        variant = next(v for v, c in record["codes"] if c == code)
        return chip, variant, PACK+chip*PACK_STRIDE+variant

    @staticmethod
    def library_bit(chip):
        flag = LIBRARY + chip
        return FLAGS + flag//8, 0x80 >> (flag & 7)

    def exchange(self, outgoing, incoming):
        chip, variant, source = self.find(outgoing)
        received, received_variant, target = self.find(incoming)
        if source == target:
            raise ValueError("Choose two different chips or codes.")
        row = next((r for r in self.rows if r[:2] == (chip, outgoing["code"])), None)
        b = self.block
        flag, bit = self.library_bit(chip)
        if (not row or row[4] < 1 or not b[flag] & bit
                or b[MARKS+chip] != (b[KEYS+chip] ^ 0x17)):
            raise ValueError("Offered chip is not an owned spare in the saved inventory.")
        if b[target] >= 99:
            raise ValueError("Recipient's chip count is already 99.")
        order = struct.unpack_from("<H", b, NEXT_STAMP)[0]
        if not 1 <= order <= 0x7FFF:
            raise ValueError("Unrecognized or exhausted chip acquisition counter.")
        b[source] -= 1
        b[target] += 1
        if b[source] == 0:
            struct.pack_into("<H", b, PACK+chip*PACK_STRIDE+4+2*variant, 0)
        struct.pack_into("<H", b, PACK+received*PACK_STRIDE+4+2*received_variant, order)
        struct.pack_into("<H", b, NEXT_STAMP, order-1)
        flag, bit = self.library_bit(received)
        b[flag] |= bit
        b[MARKS+received] = b[KEYS+received] ^ 0x17
        struct.pack_into("<I", b, CHECKSUM, checksum(b))
        image = bytearray(self.image)
        image[START:START+LENGTH] = mask_block(b)
        return bytes(image)


def live_plan(read, before, after, catalog):
    """Derive the only legal one-for-one exchange from two verified saves.
    Compare the working inventory and exact changed fields before writing.
    RAM outside the inventory, acquisition metadata and Library is untouched.
    """
    old = SavedPack(before, catalog)
    new = SavedPack(after, catalog)
    prior, following = bytes(old.block), bytes(new.block)
    outgoing, incoming = [], []
    for chip,record in catalog.records.items():
        for variant,code in record["codes"]:
            offset = PACK+chip*PACK_STRIDE+variant
            delta = following[offset]-prior[offset]
            if delta == -1:
                outgoing.append(dict(chip=chip,code=code))
            elif delta == 1:
                incoming.append(dict(chip=chip,code=code))
            elif delta:
                raise ValueError("Unexpected trade count change.")
    if len(outgoing)!=1 or len(incoming)!=1:
        raise ValueError("Expected one chip in each direction.")
    if old.exchange(outgoing[0],incoming[0])!=after:
        raise ValueError("Trade image contains changes outside the expected exchange.")

    base=0x02000000
    for pointer,offset in ((FOLDER_PTR,FOLDER),(PACK_PTR,PACK),(TOOLKIT+0x7C,MARKS)):
        if struct.unpack("<I",read(pointer,4))[0]!=base+offset:
            raise ValueError("Live inventory layout differs from the verified save.")
    # All folder reservations and pack order stamps must still match.
    if (catalog.block(read,FOLDER_PTR,FOLDERS*FOLDER_SIZE)!=prior[FOLDER:FOLDER+FOLDERS*FOLDER_SIZE]
            or catalog.block(read,PACK_PTR,PACK_IDS*PACK_STRIDE)!=prior[PACK:PACK+PACK_IDS*PACK_STRIDE]):
        raise ValueError("Live inventory changed. Save in game again.")
    changes=[]
    chips={outgoing[0]["chip"],incoming[0]["chip"]}
    fields=[(NEXT_STAMP,2)]
    for chip in sorted(chips):
        flag,_=SavedPack.library_bit(chip)
        fields.extend(((PACK+chip*PACK_STRIDE,PACK_STRIDE),(KEYS+chip,1),
                       (MARKS+chip,1),(flag,1)))
    for offset,size in sorted(set(fields)):
        old_bytes,new_bytes=prior[offset:offset+size],following[offset:offset+size]
        if read(base+offset,size)!=old_bytes:
            raise ValueError(f"Live chip metadata changed at 0x{base+offset:08X}. Save in game again.")
        if old_bytes!=new_bytes:
            changes.append((base+offset,old_bytes,new_bytes))
    return changes


def saved_head(store, db, uid, slot, reference, catalog):
    head = store.head(db, uid, slot)
    require(head and (head["rev"], head["sha256"]) == reference,
            "Save changed. Cancel, save in game, then trade again.", 409)
    age = time.time() - datetime.fromisoformat(head["at"]).timestamp()
    require(0 <= age <= MAX_AGE, "Save in game before trading (both players).", 409)
    image = store.checked_bytes(store.row(db, uid, slot, head["rev"]))
    return SavedPack(image, catalog)
