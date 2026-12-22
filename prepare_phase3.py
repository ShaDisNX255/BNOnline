"""Reuse the user's tested Phase 2 runtime and copy Phase 2 database."""
import argparse
import os
import shutil
import sqlite3
from pathlib import Path
from support import migrate
from store import DEFAULT_DB, Problem

ROOT=Path(__file__).resolve().parent

def prepare(phase2):
    source=phase2/"data"/"local.sqlite3"
    if DEFAULT_DB.exists():
        print("Keeping existing Phase 3 database. No account data overwritten.")
    elif source.is_file():
        migrate(source,DEFAULT_DB)
        print("Phase 2 accounts and real cartridge history copied.")
    else:
        print("Phase 2 database not found:",source)
        print("If you want to keep your existing account, migrate its database before starting Phase 3.")
        print("Otherwise create a fresh test account on the Phase 3 page.")
    runtime=ROOT/"runtime"
    runtime.mkdir(exist_ok=True)
    missing=[]
    for name in ("mgba_libretro.dll","SDL2.dll"):
        dest=runtime/name
        old=phase2/"runtime"/name
        if dest.is_file():
            print("Keeping existing",name)
        elif old.is_file():
            with old.open("rb") as src:
                with dest.open("xb") as dst:
                    try:
                        shutil.copyfileobj(src,dst)
                    except BaseException:
                        dst.close()
                        dest.unlink(missing_ok=True)
                        raise
            print("Reused tested Phase 2",name)
        else:
            missing.append(name)
    if missing:
        print("Missing:",", ".join(missing),"- run Setup-Windows.cmd to obtain these libraries.")
    print("Your previous Phase 2 files remain unchanged.")
    print("Start-Server.cmd, then Start-Client.cmd.")

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--phase2",type=Path,default=ROOT.parent/"BN-Online-Phase-2")
    a=p.parse_args()
    try:
        prepare(a.phase2)
    except (Problem,OSError,sqlite3.Error) as exc:
        p.exit(1,f"Preparation stopped: {exc}\nExisting files were not overwritten. See README.md.\n")
