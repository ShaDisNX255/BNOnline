"""Minimal libretro frontend for a user-supplied mGBA core. No game assets."""
import ctypes as C
import os
from pathlib import Path

P, U, I, B, SZ, V, S = C.c_void_p, C.c_uint, C.c_int, C.c_bool, C.c_size_t, None, C.c_char_p
Environment = C.CFUNCTYPE(B, U, P)
Video = C.CFUNCTYPE(V, P, U, U, SZ)
Audio = C.CFUNCTYPE(V, C.c_int16, C.c_int16)
Batch = C.CFUNCTYPE(SZ, P, SZ)
Poll = C.CFUNCTYPE(V)
Input = C.CFUNCTYPE(C.c_int16, U, U, U, U)

class Info(C.Structure):
    _fields_ = [("name", S), ("version", S), ("extensions", S),
                ("fullpath", B), ("block_extract", B)]

class Game(C.Structure):
    _fields_ = [("path", S), ("data", P), ("size", SZ), ("meta", S)]

class Geometry(C.Structure):
    _fields_ = [("width", U), ("height", U), ("max_width", U), ("max_height", U),
                ("aspect", C.c_float)]

class Timing(C.Structure):
    _fields_ = [("fps", C.c_double), ("sample_rate", C.c_double)]

class AV(C.Structure):
    _fields_ = [("geometry", Geometry), ("timing", Timing)]

class Variable(C.Structure):
    _fields_ = [("key", S), ("value", S)]

class MemoryDescriptor(C.Structure):
    _fields_ = [("flags", C.c_uint64), ("ptr", P), ("offset", SZ), ("start", SZ),
                ("select", SZ), ("disconnect", SZ), ("length", SZ), ("addrspace", S)]

class MemoryMap(C.Structure):
    _fields_ = [("descriptors", C.POINTER(MemoryDescriptor)), ("count", U)]

def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype = result
    fn.argtypes = args
    return fn

class Core:
    def __init__(self, dll, folder, video, sound, buttons):
        self.lib = C.CDLL(str(dll))
        self.folder = os.fsencode(folder)
        self.pixel = 0  # RETRO_PIXEL_FORMAT_0RGB1555
        self.video = video
        self.sound = sound
        self.buttons = buttons
        self.error = None
        self.stop_requested = False
        self.started = self.loaded = False
        self.ram_maps = {}
        self.cart_map = None
        self.options = {b"mgba_use_bios": b"OFF", b"mgba_skip_bios": b"OFF",
                        b"mgba_frameskip": b"disabled"}
        for name, result, args in [
            ("retro_api_version", U, ()),
            ("retro_get_system_info", V, (C.POINTER(Info),)),
            ("retro_get_system_av_info", V, (C.POINTER(AV),)),
            ("retro_init", V, ()), ("retro_deinit", V, ()),
            ("retro_load_game", B, (C.POINTER(Game),)),
            ("retro_unload_game", V, ()), ("retro_run", V, ()),
            ("retro_get_memory_data", P, (U,)), ("retro_get_memory_size", SZ, (U,)),
            ("retro_set_controller_port_device", V, (U,U))
        ]:
            bind(self.lib, name, result, *args)
        if self.lib.retro_api_version() != 1:
            raise RuntimeError("The core uses an unsupported libretro API.")
        info = Info()
        self.lib.retro_get_system_info(C.byref(info))
        self.name = (info.name or b"").decode(errors="replace")
        self.version = (info.version or b"").decode(errors="replace")
        if "mgba" not in self.name.lower() or info.fullpath:
            raise RuntimeError("Use the in-memory mGBA libretro core.")
        # Keep callback objects alive for the lifetime of the loaded core.
        self.callbacks = [
            ("environment", Environment(self.env), Environment),
            ("video_refresh", Video(self.on_video), Video),
            ("audio_sample", Audio(self.on_sample), Audio),
            ("audio_sample_batch", Batch(self.on_batch), Batch),
            ("input_poll", Poll(lambda: None), Poll),
            ("input_state", Input(self.on_input), Input),
        ]
        try:
            for name, cb, sig in self.callbacks:
                bind(self.lib, "retro_set_" + name, V, sig)(cb)
            self.lib.retro_init()
            self.started = True
        except BaseException:
            self.close()
            raise

    def env(self, cmd, data):
        try:
            # Unknown optional interfaces are reported as unsupported.
            if cmd == 7:  # shutdown
                self.stop_requested = True
                return True
            if cmd == 10 and data:  # pixel format
                value = C.cast(data, C.POINTER(I))[0]
                if value in (0, 1, 2):
                    self.pixel = value
                    return True
                return False
            if cmd in (9, 31) and data:  # system and save directories
                C.cast(data, C.POINTER(S))[0] = self.folder
                return True
            if cmd == 15 and data:  # GET_VARIABLE
                var = C.cast(data, C.POINTER(Variable)).contents
                var.value = self.options.get(var.key)
                return bool(var.value)
            if cmd == 16 and data:  # SET_VARIABLES, select declared defaults
                arr = C.cast(data, C.POINTER(Variable))
                for i in range(256):
                    key, desc = arr[i].key, arr[i].value
                    if not key:
                        break
                    if desc and b";" in desc:
                        value = desc.split(b";",1)[1].strip().split(b"|",1)[0]
                        self.options.setdefault(key, value)
                return True
            if cmd == 17 and data:  # options have not changed
                C.cast(data, C.POINTER(B))[0] = False
                return True
            if cmd in (3, 18) and data:  # can dupe / support no game (input)
                if cmd == 3:
                    C.cast(data, C.POINTER(B))[0] = True
                return True
            if cmd in (8, 11, 35):  # performance level, input descriptors, controller info
                return True
            if cmd == (36 | 0x10000) and data:  # SET_MEMORY_MAPS
                maps=C.cast(data,C.POINTER(MemoryMap)).contents
                self.ram_maps={}
                self.cart_map=None
                if maps.count>64 or not maps.descriptors:
                    return False
                # Copy only the exact, documented GBA work RAM descriptors.
                # The descriptor array itself is temporary stack storage in mGBA.
                for i in range(maps.count):
                    d=maps.descriptors[i]
                    if d.start==0x08000000 and d.ptr and d.offset==0:
                        self.cart_map=(int(d.ptr),int(d.length))
                    expected={0x02000000:0x40000,0x03000000:0x8000}.get(d.start)
                    if expected and d.ptr and d.offset==0 and d.length==expected and not d.disconnect:
                        self.ram_maps[d.start]=(int(d.ptr),int(d.length))
                return True
            if cmd in (52, 39) and data:  # core options version 0, English
                C.cast(data, C.POINTER(U))[0] = 0
                return True
            return False
        except Exception as exc:
            self.error = exc
            return False

    def guarded(self, func, *args):
        if self.error is None:
            try:
                return func(*args)
            except Exception as exc:
                self.error = exc
        return None

    def on_video(self, data, w, h, pitch):
        if data:
            self.guarded(self.video, data, w, h, pitch, self.pixel)

    def on_sample(self, left, right):
        frames = (C.c_int16 * 2)(left, right)
        self.guarded(self.sound, C.addressof(frames), 1)

    def on_batch(self, data, frames):
        self.guarded(self.sound, data, frames)
        return frames

    def on_input(self, port, device, index, key):
        if port == index == 0 and device & 255 == 1:
            try:
                return int(key in self.buttons())
            except Exception as exc:
                self.error = exc
        return 0

    def load(self, rom, previous=None):
        # The mGBA libretro core defers connecting cartridge save RAM until
        # its first retro_run. Populate it immediately after retro_load_game.
        self.ram_maps={}
        self.cart_map=None
        buffer = C.create_string_buffer(rom)
        self.rom = buffer
        game = Game(None, C.addressof(buffer), len(rom), None)
        if not self.lib.retro_load_game(C.byref(game)):
            raise RuntimeError("mGBA could not load the selected file.")
        self.loaded = True
        self.lib.retro_set_controller_port_device(0, 1)
        if previous is not None:
            pointer, size = self.save_region()
            if len(previous) > size:
                raise RuntimeError(f"Save is {len(previous)} bytes; core exposes {size}.")
            C.memmove(pointer, previous, len(previous))
        av = AV()
        self.lib.retro_get_system_av_info(C.byref(av))
        if (av.geometry.width, av.geometry.height) != (240, 160):
            raise RuntimeError("Expected a 240x160 GBA display.")
        if not 50 <= av.timing.fps <= 70 or not 8000 <= av.timing.sample_rate <= 96000:
            raise RuntimeError("Core returned unexpected frame or sample rates.")
        self.check()
        return av.timing.fps, round(av.timing.sample_rate)

    def save_region(self):
        p, n = self.lib.retro_get_memory_data(0), self.lib.retro_get_memory_size(0)
        if not p or not 0 < n <= 131072:
            raise RuntimeError(f"Invalid cartridge save region: {n} bytes.")
        return p, n

    def snapshot(self):
        p, n = self.save_region()
        return C.string_at(p, n)

    def read_ram(self,address,size):
        """Read only via exact core-provided RAM descriptors. Never guess a pointer."""
        if not self.loaded or type(address) is not int or type(size) is not int or not 0<size<=64:
            raise ValueError("RAM read unavailable.")
        for base,(ptr,length) in self.ram_maps.items():
            if base<=address and address+size<=base+length:
                return C.string_at(ptr+address-base,size)
        raise ValueError("RAM field outside an exported work RAM region.")

    def autosave_mailbox(self,value):
        """One documented scratch word, outside the game's saved work RAM."""
        address=0x0203FFF0
        if value not in (0,0x424E5301):
            raise ValueError("Invalid autosave mailbox command.")
        self.read_ram(address,4)
        ptr,length=self.ram_maps.get(0x02000000,(0,0))
        if not ptr or length!=0x40000:
            raise ValueError("Autosave requires the verified EWRAM mapping.")
        C.memmove(ptr+address-0x02000000,value.to_bytes(4,"little"),4)

    def apply_trade(self, changes, before, after):
        """Apply only prevalidated chip fields and the committed SRAM image.
        Must run on the emulation thread between retro_run calls.
        """
        pointer,size=self.save_region()
        if size!=32768 or len(before)!=size or len(after)!=size or self.snapshot()!=before:
            raise ValueError("Local SRAM changed since the trade was confirmed.")
        addresses=[]
        for address,old,new in changes:
            if len(old)!=len(new) or not old or self.read_ram(address,len(old))!=old:
                raise ValueError("Live chip fields changed since the trade was confirmed.")
            for base,(ptr,length) in self.ram_maps.items():
                if base==0x02000000 and base<=address and address+len(old)<=base+length:
                    addresses.append((ptr+address-base,new))
                    break
            else:
                raise ValueError("Trade field outside verified work RAM.")
        # The emulator is stopped between frames; no game logic can observe
        # a half-applied exchange. Failure leaves the client paused to reload.
        for address,data in addresses:
            C.memmove(address,data,len(data))
        C.memmove(pointer,after,size)
        if self.snapshot()!=after or any(self.read_ram(a,len(new))!=new for a,_,new in changes):
            raise ValueError("Trade write verification failed; reopen the server slot.")

    def private_rom_alias(self):
        if not self.loaded or not self.cart_map:
            return False

        ptr, length = self.cart_map
        if length != 0x1000000:
            return False

        if getattr(self, "_verified_cart_map", None) == self.cart_map:
            return True

        if ptr != C.addressof(self.rom):
            if os.name != "nt" or self.version != "0.11-199-0756cfb":
                return False

            class MemoryInfo(C.Structure):
                _fields_ = [
                    ("BaseAddress", P),
                    ("AllocationBase", P),
                    ("AllocationProtect", U),
                    ("PartitionId", C.c_uint16),
                    ("RegionSize", SZ),
                    ("State", U),
                    ("Protect", U),
                    ("Type", U),
                ]

            info = MemoryInfo()
            query = C.WinDLL("kernel32").VirtualQuery
            query.argtypes = [P, P, SZ]
            query.restype = SZ

            if query(ptr, C.byref(info), C.sizeof(info)) != C.sizeof(info):
                return False

            if (
                info.BaseAddress != ptr
                or info.AllocationBase != ptr
                or info.RegionSize < length
                or info.State != 0x1000
                or info.Protect != 0x04
                or info.Type != 0x20000
            ):
                return False

            if C.string_at(ptr, length) != self.rom.raw[:-1]:
                return False

        self._verified_cart_map = self.cart_map
        return True

    def allocate_native_peer(self,script,script_index,reserve):
        """Reserve a free native NPC object for a private extension script.

        This is called between retro_run calls only, on the verified core.
        It never writes to an existing live object or to cartridge save RAM.
        """
        if self.version!="0.11-199-0756cfb" or not self.private_rom_alias():
            return None
        if not (0x08800000<=script<0x09000000 and script%4==0 and 0<=script_index<256 and 0<=reserve<16):
            return None
        if C.string_at(self.cart_map[0]+script-0x08000000,1)!=b"\x09":
            return None
        mapping=self.ram_maps.get(0x02000000)
        if not mapping or mapping[1]!=0x40000:
            return None
        base=mapping[0]
        bitmap_ptr=base+0x10E0
        bitmap=int.from_bytes(C.string_at(bitmap_ptr,4),"little")
        free=[]
        for i in range(16):
            ptr=base+0x57B0+i*0xD8
            header=C.string_at(ptr,4)
            mask=0x80000000>>i
            # Both native occupancy representations must agree. Keep the
            # engine-initialized type/sprite offset and list index intact.
            if header[3]!=i or bool(header[0]&1)!=bool(bitmap&mask):
                return None
            if not bitmap&mask and header[0]==0:
                free.append((ptr,mask))
        if len(free)<=reserve:
            return None
        ptr,mask=free[0]
        # Initialize only the unused object header and its pre-sprite fields.
        # The engine handles sprite initialization through the script at +0x60.
        payload=bytearray(0x9C)
        payload[0x10-4]=script_index
        payload[0x60-4:0x64-4]=script.to_bytes(4,"little")
        C.memmove(ptr+4,bytes(payload),len(payload))
        C.memmove(ptr,b"\x09\x00",2)
        C.memmove(bitmap_ptr,(bitmap|mask).to_bytes(4,"little"),4)
        return True

    def write_rom_extension(self, address, data):
        if not self.private_rom_alias():
            return False

        if not isinstance(data, bytes) or not (
            0 < len(data) <= 16
            and 0x08800000 <= address
            and address + len(data) <= 0x09000000
        ):
            raise ValueError("Write outside private ROM extension.")

        C.memmove(
            self.cart_map[0] + address - 0x08000000,
            data,
            len(data)
        )
        return True

    def check(self):
        if self.error is not None:
            raise RuntimeError(f"Core callback failed: {self.error}") from self.error

    def frame(self):
        self.lib.retro_run()
        self.check()

    def close(self):
        if self.loaded:
            self.lib.retro_unload_game()
            self.loaded = False
            self.ram_maps={}
            self.cart_map=None
        if self.started:
            self.lib.retro_deinit()
            self.started = False

