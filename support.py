"""Local operator commands. Never expose these as player HTTP routes."""
import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from store import DEFAULT_DB, Problem, require
from cartridge import CartridgeStore, SIZE

def migrate(source, dest):
    """Copy a Phase 0 database without modifying it or overwriting Phase 2."""
    source=Path(source).resolve()
    dest=Path(dest).resolve()
    require(source.is_file(),"Source database does not exist.")
    require(source!=dest,"Choose a separate destination.")
    dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    # Reserve a fresh destination, then use SQLite's consistent backup API.
    with dest.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True)) as old:
            for table in ("accounts","sessions","journal"):
                require(old.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                    (table,)).fetchone(),"This is not a compatible BN Online database.")
            with closing(sqlite3.connect(dest)) as new:
                old.backup(new)
                new.execute("DELETE FROM sessions")
                new.commit()
                require(new.execute("PRAGMA integrity_check").fetchone()[0]=="ok","Backup integrity failed.")
        store=CartridgeStore(dest)
        with store.transaction(True) as db:
            db.execute("DELETE FROM cartridge_leases")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",type=Path,default=DEFAULT_DB)
    cmds=p.add_subparsers(dest="cmd",required=True)
    cmds.add_parser("migrate-phase0").add_argument("source",type=Path)
    cmds.add_parser("migrate-phase2").add_argument("source",type=Path)
    cmds.add_parser("backup").add_argument("destination",type=Path)
    for cmd in ("history","refund","relocate","cartridge-history","cartridge-import","cartridge-restore"):
        sub=cmds.add_parser(cmd)
        sub.add_argument("account")
        sub.add_argument("slot",type=int,choices=(1,2,3))
        if cmd in ("refund","relocate","cartridge-restore"):
            sub.add_argument("source",type=int)
            sub.add_argument("--head",required=True,type=int)
            sub.add_argument("--reason",required=True)
        if cmd=="cartridge-import":
            sub.add_argument("file",type=Path)
            sub.add_argument("--reason",required=True)
    args=p.parse_args()
    try:
        if args.cmd in ("migrate-phase0","migrate-phase2"):
            migrate(args.source,args.db)
            print("Account database copied:",args.db)
            return
        require(args.db.is_file(),"Database missing. Start the server or migrate Phase 0.")
        store=CartridgeStore(args.db)
        if args.cmd=="backup":
            args.destination.parent.mkdir(parents=True,exist_ok=True)
            store.backup(args.destination)
            print("Backup verified:",args.destination)
            return
        if args.cmd=="history":
            result=store.history(args.account,args.slot)
        elif args.cmd=="cartridge-history":
            result=store.cartridge_history(args.account,args.slot)
        elif args.cmd=="cartridge-restore":
            result=store.restore_cartridge(args.account,args.slot,args.source,args.head,args.reason)
        elif args.cmd=="cartridge-import":
            with args.file.open("rb") as f:
                image=f.read(SIZE+1)
            result=store.import_cartridge(args.account,args.slot,image,args.reason)
        else:
            result=store.correct(args.account,args.slot,args.cmd,args.source,args.head,args.reason)
        print(json.dumps(result,indent=2))
    except (Problem,OSError,sqlite3.Error) as exc:
        p.exit(1,f"Operator command failed. {exc}\n")

if __name__=="__main__":
    main()
