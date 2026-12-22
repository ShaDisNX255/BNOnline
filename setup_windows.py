"""Install only the two official runtime libraries for this local test."""
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import struct
import sys
import tempfile
import urllib.request
import zipfile

ROOT=Path(__file__).resolve().parent/"runtime"
DEPENDENCIES=(
    ("mgba_libretro.dll","https://buildbot.libretro.com/nightly/windows/x86_64/latest/mgba_libretro.dll.zip"),
    ("SDL2.dll","https://www.libsdl.org/release/SDL2-2.32.10-win32-x64.zip"),
)
LIMIT=8*1024*1024

def extract_dll(archive, file):
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        matches=[m for m in z.infolist() if not m.is_dir() and
                 PurePosixPath(m.filename.replace("\\","/")).name.casefold()==file.casefold()]
        if len(matches)!=1 or matches[0].file_size>LIMIT:
            raise ValueError("Unexpected archive contents: "+file)
        data=z.read(matches[0])
    if len(data)<256 or data[:2]!=b"MZ":
        raise ValueError("Not a Windows executable image.")
    pe=struct.unpack_from("<I",data,0x3c)[0]
    if data[pe:pe+4]!=b"PE\0\0" or data[pe+4:pe+6]!=b"\x64\x86":
        raise ValueError("Expected an AMD64 DLL.")
    return data

def install():
    if os.name!="nt" or struct.calcsize("P")!=8:
        sys.exit("Use 64-bit Python on Windows.")
    ROOT.mkdir(exist_ok=True)
    receipts=[]
    for name,url in DEPENDENCIES:
        out=ROOT/name
        if out.exists():
            print("Keeping existing",name)
            continue
        print("Downloading from",url,flush=True)
        with urllib.request.urlopen(url,timeout=45) as res:
            if not res.geturl().startswith("https://"):
                raise ValueError("Expected an HTTPS download.")
            archive=res.read(LIMIT+1)
        if len(archive)>LIMIT:
            raise ValueError("Runtime download exceeds expected size.")
        data=extract_dll(archive,name)
        with out.open("xb") as dest:
            dest.write(data)
        entry=dict(file=name, source=url,sha256=hashlib.sha256(data).hexdigest())
        receipts.append(entry)
        with (ROOT/"downloads.jsonl").open("a",encoding="utf-8") as f:
            f.write(json.dumps(entry)+"\n")
        print("Installed",name,entry["sha256"][:16])
    print("Done. Open Start-Client.cmd with the Phase 3 server running.")

if __name__=="__main__":
    try:
        install()
    except Exception as exc:
        sys.exit(f"Setup stopped: {exc}\nSee README.md for the manual DLL download option.")

