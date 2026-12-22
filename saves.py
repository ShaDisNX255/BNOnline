"""ROM identity and stable cartridge image detection. No local save authority."""
import hashlib
from pathlib import Path

from cartridge import ROM_SHA1, SIZE

EXPECTED_SHA1=ROM_SHA1

def load_rom(path):
    with Path(path).open("rb") as f:
        data=f.read(8*1024*1024+1)
    digest=hashlib.sha1(data).hexdigest()
    if len(data)!=8*1024*1024 or digest!=EXPECTED_SHA1:
        raise ValueError("Expected unmodified US Gregar (8 MiB).\n"
                         f"Expected SHA-1: {EXPECTED_SHA1}\nSelected SHA-1: {digest}\n"
                         "Keep the original file. Select the supported edition.")
    return data

class StableSave:
    """A candidate must be identical for one second of emulated frames."""
    def __init__(self,previous):
        self.previous=previous
        self.candidate=None
        self.age=0.0
        self.region_size=None

    def observe(self,image,elapsed):
        if len(image)!=self.region_size:
            self.region_size=len(image)
            print(f"Cartridge save region: {self.region_size} bytes",flush=True)
        # mGBA can expose the 128 KiB detection buffer before detecting SRAM.
        # Never send that buffer, even if it appears non-erased.
        if len(image)==131072:
            self.candidate=None
            self.age=0.0
            return None
        if len(image)!=SIZE:
            raise RuntimeError(f"Expected {SIZE} bytes SRAM, got {len(image)}. Last server checkpoint retained.")
        if image==self.previous or image in (b"\xff"*SIZE,b"\0"*SIZE):
            self.candidate=None
            self.age=0.0
            return None
        if image!=self.candidate:
            self.candidate=image
            self.age=0.0
            return None
        self.age+=elapsed
        if self.age<1.0:
            return None
        # The client stops running frames while this immutable image awaits ACK.
        self.previous=image
        self.candidate=None
        self.age=0.0
        return image
