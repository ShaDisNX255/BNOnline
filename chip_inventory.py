"""Read-only chip catalog and pack decoder for the verified US Gregar ROM.

Technical reference: Cyberworld Endless docs/rom/chips.md and
src/emu/pack_spares.c. No ROM, RAM or cartridge writes.
"""
from collections import Counter
import struct

TOOLKIT = 0x020093B0
FOLDER_PTR = TOOLKIT + 0x48
PACK_PTR = TOOLKIT + 0x4C
FOLDERS = 3
FOLDER_SIZE = 60
PACK_IDS = 320
PACK_STRIDE = 12
RECORDS = 0x021DA8
RECORD_SIZE = 0x2C
NAME_ARCHIVES = (0x6E88D0, 0x6E92D8)
CLASSES = ("Standard", "Mega", "Giga", "Secret")


def code_name(code):
    return "*" if code == 26 else chr(ord("A") + code)


def read_name(rom, chip):
    base = NAME_ARCHIVES[chip >> 8]
    index = chip & 255
    offset = struct.unpack_from("<H", rom, base + index * 2)[0]
    start = base + offset
    end = NAME_ARCHIVES[1] if chip < 256 else 0x6E983C
    if not base <= start < end:
        return "Chip %03d" % chip
    chars = []
    for value in rom[start:min(start + 24, end)]:
        if value >= 0xE5:
            break
        if 1 <= value <= 10:
            chars.append(chr(47 + value))
        elif 0x0B <= value <= 0x24:
            chars.append(chr(65 + value - 0x0B))
        elif 0x26 <= value <= 0x3F:
            chars.append(chr(97 + value - 0x26))
        else:
            chars.append({0: " ", 0x25: "*", 0x98: "-", 0x9E: "+",
                          0xA6: "."}.get(value, "?"))
    name = "".join(chars).strip()
    return name if name else "Chip %03d" % chip


class Catalog:
    def __init__(self, rom):
        self.records = {}
        self.rom = rom
        self.art_cache = {}
        if len(rom) < 0x6E983C:
            raise ValueError("Chip tables are outside this ROM.")
        table_offset = struct.unpack_from("<I", rom, 0x021AB0)[0]
        if table_offset != 0x08021DA8:
            raise ValueError("Unrecognized chip record table.")
        for chip in range(1, PACK_IDS):
            offset = RECORDS + chip * RECORD_SIZE
            record = rom[offset:offset + RECORD_SIZE]
            if len(record) != RECORD_SIZE:
                raise ValueError("Incomplete chip record table.")
            library = record[7]
            codes = tuple((slot, code) for slot, code in enumerate(record[:4]) if code <= 26)
            # Skip placeholders, unlisted and non-library/pseudo chips.
            if library >= len(CLASSES) or record[0x16] & 0x20 or not record[0x15] or not codes:
                continue
            if len({code for _, code in codes}) != len(codes):
                continue
            power = struct.unpack_from("<H", record, 0x1A)[0]
            self.records[chip] = dict(name=read_name(rom, chip), codes=codes,
                                      category=CLASSES[library], mb=record[8],
                                      power=power if record[9] & 2 and power < 1000 else None)

    def valid(self, chip, code):
        record = self.records.get(chip)
        return record is not None and any(c == code for _, c in record["codes"])

    def art(self, chip):
        """Read an original 56x48 4bpp image from the player's verified ROM."""
        if chip in self.art_cache:
            return self.art_cache[chip]
        if chip not in self.records:
            return None
        art, pal = struct.unpack_from("<II", self.rom, RECORDS+chip*RECORD_SIZE+0x24)
        art -= 0x08000000
        pal -= 0x08000000
        if art == pal or not (0 <= art <= len(self.rom)-1344 and
                              0 <= pal <= len(self.rom)-32):
            return None
        colors = [bytes(((v & 31)*255//31, ((v >> 5) & 31)*255//31,
                         ((v >> 10) & 31)*255//31, 255))
                  for v in struct.unpack_from("<16H", self.rom, pal)]
        pixels = bytearray()
        for y in range(48):
            for x in range(56):
                tile = (y//8)*7 + x//8
                raw = self.rom[art+tile*32+(y%8)*4+(x%8)//2]
                pixels.extend(colors[(raw >> (4*(x%2))) & 15])
        self.art_cache[chip] = bytes(pixels)
        return self.art_cache[chip]

    @staticmethod
    def block(read, pointer, size):
        try:
            addr = struct.unpack("<I", read(pointer, 4))[0]
        except (ValueError, struct.error) as exc:
            raise ValueError(f"Inventory pointer 0x{pointer:08X}: {exc}") from exc
        if not 0x02000000 <= addr <= 0x02040000 - size:
            raise ValueError(f"Inventory pointer 0x{pointer:08X} returned 0x{addr:08X}, outside work RAM.")
        # Core.read_ram intentionally permits at most 64 bytes per call.
        # Keep that guard rather than allowing arbitrary large RAM reads.
        chunks = []
        for offset in range(0, size, 64):
            count = min(64, size-offset)
            address = addr+offset
            try:
                chunk = read(address, count)
            except ValueError as exc:
                raise ValueError(f"Inventory RAM 0x{address:08X} ({count} bytes): {exc}") from exc
            if len(chunk) != count:
                raise ValueError(f"Incomplete inventory RAM at 0x{address:08X}.")
            chunks.append(chunk)
        return b"".join(chunks)

    def inventory(self, read):
        folders = self.block(read, FOLDER_PTR, FOLDERS * FOLDER_SIZE)
        pack = self.block(read, PACK_PTR, PACK_IDS * PACK_STRIDE)
        return self.decode_inventory(folders, pack)

    def decode_inventory(self, folders, pack):
        reserved = Counter()
        for (entry,) in struct.iter_unpack("<H", folders):
            if entry in (0, 0xFFFF):
                continue
            chip, code = entry & 0x1FF, entry >> 9
            if chip == 0:
                continue
            if chip >= PACK_IDS or code > 26:
                raise ValueError("Unrecognized folder entry; preview disabled.")
            reserved[(chip, code)] += 1
        rows = []
        for chip, record in self.records.items():
            for slot, code in record["codes"]:
                have = pack[chip * PACK_STRIDE + slot]
                if have > 99:
                    raise ValueError("Unexpected chip count; preview disabled.")
                if not have:
                    continue
                used = reserved[(chip, code)]
                rows.append((chip, code, have, used, max(0, have - used)))
        return tuple(rows)
