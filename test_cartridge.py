"""Phase 2 tests. Generated SRAM only; no actual game assets or player data."""
import base64
import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cartridge import CartridgeStore, GAME, FORMAT, SIZE
from client import play
from saves import StableSave,load_rom
from server import Handler,LocalServer
from session import Session
from store import Store,Problem
from support import migrate

ROOT=Path(__file__).resolve().parent
CREDENTIALS={"name":"FieldTester","password":"Temporary-test-password"}
OTHER={"name":"SecondTester","password":"Another-test-password"}
def img(n):
    return bytes([n])*SIZE
def digest(data):
    return hashlib.sha256(data).hexdigest()
def request(port,endpoint,body=None,token="",status=200):
    with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=5)) as conn:
        headers={"Content-Type":"application/json"}
        if token:
            headers["Authorization"]="Bearer "+token
        conn.request("GET" if body is None else "POST","/api/"+endpoint,
                     json.dumps(body) if body is not None else None,headers)
        response=conn.getresponse()
        result=json.loads(response.read())
        if response.status!=status:
            raise AssertionError(f"{endpoint}: expected {status}, got {response.status}: {result}")
        return result

def body(opened,base=0,image=img(1),rid=None):
    return dict(game=GAME,format=FORMAT,base=base,slot=opened["slot"],lease=opened["lease"],
                request_id=rid or secrets.token_hex(16),sha256=digest(image),
                image=base64.b64encode(image).decode("ascii"))

class DropReply(Handler):
    def send_data(self,status,body,mime="application/json; charset=utf-8"):
        if self.path=="/api/cartridge/checkpoint" and status==200 and self.server.drop_next:
            self.server.drop_next=False
            self.close_connection=True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        return super().send_data(status,body,mime)

class Cloud(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/"cloud.sqlite3"
        self.server=None
        self.thread=None
        self.start()
        self.addCleanup(self.stop)
        self.token=self.req("register",CREDENTIALS,token="")["token"]

    def start(self,port=0):
        self.server=LocalServer(self.db,port,handler=DropReply)
        self.server.drop_next=False
        self.port=self.server.server_port
        self.thread=threading.Thread(target=self.server.serve_forever,args=(.02,),daemon=True)
        self.thread.start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.thread.join()
            self.server.server_close()
            self.server=None

    def req(self,endpoint,payload=None,token=None,status=200):
        return request(self.port,endpoint,payload,self.token if token is None else token,status)

    def opened(self,slot=1,token=None):
        return self.req("cartridge/open",{"slot":slot},token)

    def checkpoint(self,payload,token=None,status=200):
        return self.req("cartridge/checkpoint",payload,token,status)

    def test_three_slots_account_isolation_and_fixture_separation(self):
        self.req("action",dict(slot=1,base=0,request_id=secrets.token_hex(16),action="create"))
        a=self.opened(1)
        self.assertEqual(a["revision"],0)
        self.checkpoint(body(a,image=img(1)))
        b=self.opened(2)
        self.assertEqual(b["revision"],0)
        self.checkpoint(body(b,image=img(2)))
        self.assertEqual(self.opened(3)["revision"],0)
        self.assertEqual(base64.b64decode(self.opened(2)["image"]),img(2))
        self.assertEqual(base64.b64decode(self.opened(1)["image"]),img(1))
        other=self.req("register",OTHER,token="")["token"]
        self.assertEqual(self.opened(1,other)["revision"],0)
        self.assertEqual(self.req("saves")["slots"][0]["state"]["zenny"],1000)
        self.assertEqual([s["revision"] for s in self.req("cartridge/slots")["slots"]],[1,1,0])
        self.req("cartridge/slots",token="",status=401)

    def test_idempotency_validation_and_compare_and_swap(self):
        a=self.opened(1)
        op=body(a)
        result=self.checkpoint(op)
        self.assertEqual(result["revision"],1)
        self.assertFalse(result["replay"])
        self.assertTrue(self.checkpoint(op)["replay"])
        self.checkpoint(body(a,0,img(2),op["request_id"]),status=409)
        self.checkpoint(body(a,0,img(2)),status=409)
        bad=body(a,1,img(2))
        self.checkpoint(dict(bad,sha256="0"*64),status=400)
        self.checkpoint(dict(bad,image="abc"),status=400)
        self.checkpoint(dict(bad,image="!"*len(bad["image"])),status=400)
        self.checkpoint(dict(bad,format="not-sram"),status=400)
        self.checkpoint(body(a,1,b"\xff"*SIZE),status=400)
        self.checkpoint(body(a,1,b"\0"*SIZE),status=400)
        self.checkpoint(dict(bad,base=True),status=400)
        self.checkpoint(dict(bad,slot=2),status=409)
        self.checkpoint(dict(bad,lease="0"*32),status=409)
        self.checkpoint(bad,token="",status=401)
        self.assertEqual(self.checkpoint(bad)["revision"],2)
        self.assertEqual(len(CartridgeStore(self.db).cartridge_history(CREDENTIALS["name"],1)),2)

    def test_takeover_and_new_slot_lease_reject_previous_writer(self):
        a=self.opened()
        self.checkpoint(body(a))
        new=self.req("login",CREDENTIALS)["token"]
        self.checkpoint(body(a,1,img(2)),status=401)
        b=self.opened(1,new)
        self.assertEqual(b["revision"],1)
        self.assertEqual(base64.b64decode(b["image"]),img(1))
        self.opened(2,new)
        self.checkpoint(body(b,1,img(2)),token=new,status=409)
        self.req("cartridge/status",dict(slot=1,lease=b["lease"]),new,409)

    def test_concurrent_write_one_winner(self):
        a=self.opened()
        x,y=body(a,image=img(4)),body(a,image=img(5))
        def compete(op):
            try:
                self.checkpoint(op)
                return True
            except AssertionError as e:
                self.assertIn("got 409",str(e))
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(compete,[x,y])),1)
        self.assertEqual(len(self.server.store.cartridge_history(CREDENTIALS["name"],1)),1)

    def test_duplicate_concurrent_requests_only_one_revision(self):
        op=body(self.opened())
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(self.checkpoint,[op,op]))
        self.assertEqual([r["revision"] for r in replies],[1,1])
        self.assertEqual(sum(r["replay"] for r in replies),1)

    def test_lost_receipt_restart_and_retry_exact_bytes(self):
        s=Session(self.port,**{"username":CREDENTIALS["name"],"password":CREDENTIALS["password"]})
        self.addCleanup(s.close)
        self.assertIsNone(s.open_slot(1))
        s.queue_save(img(3))
        self.server.drop_next=True
        port=self.port
        s.tick()
        self.assertEqual(s.status(),"Disconnected - paused")
        self.assertEqual(s.revision,0)
        self.assertIsNotNone(s.pending)
        request_id=s.pending["request_id"]
        self.stop()
        s.tick()
        self.assertEqual(s.status(),"Disconnected - paused")
        self.start(port)
        s.tick()
        self.assertEqual(s.status(),"Online")
        self.assertEqual(s.revision,1)
        self.assertEqual(s.ack_count,1)
        rows=self.server.store.cartridge_history(CREDENTIALS["name"],1)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["request_id"],request_id)
        s.tick()
        self.assertEqual(s.status(),"Online")

    def test_server_offline_before_commit_then_resume(self):
        s=Session(self.port,CREDENTIALS["name"],CREDENTIALS["password"])
        self.addCleanup(s.close)
        s.open_slot(1)
        port=self.port
        self.stop()
        s.queue_save(img(8))
        s.tick()
        self.assertEqual(s.status(),"Disconnected - paused")
        self.assertEqual(s.ack_count,0)
        self.start(port)
        s.tick()
        self.assertEqual(s.revision,1)
        self.assertEqual(s.ack_count,1)

    def test_restore_audited_new_revision_and_revocation(self):
        a=self.opened()
        self.checkpoint(body(a))
        self.checkpoint(body(a,1,img(2)))
        store=self.server.store
        with self.assertRaises(Problem):
            store.restore_cartridge(CREDENTIALS["name"],1,1,3,"Test rollback")
        self.assertEqual(store.restore_cartridge(CREDENTIALS["name"],1,1,2,"Test rollback")["revision"],3)
        self.checkpoint(body(a,2,img(3)),status=401)
        token=self.req("login",CREDENTIALS)["token"]
        restored=self.opened(1,token)
        self.assertEqual(base64.b64decode(restored["image"]),img(1))
        history=store.cartridge_history(CREDENTIALS["name"],1)
        self.assertEqual([r["action"] for r in history],["save","save","restore"])
        self.assertEqual(history[-1]["source_rev"],1)
        self.assertEqual(history[-1]["reason"],"Test rollback")

    def test_import_blank_only_and_verified_backup(self):
        store=self.server.store
        result=store.import_cartridge(CREDENTIALS["name"],2,img(9),"Phase 1 test migration")
        self.assertEqual(result["revision"],1)
        with self.assertRaises(Problem):
            store.import_cartridge(CREDENTIALS["name"],2,img(8),"Overwrite")
        new=self.req("login",CREDENTIALS)["token"]
        self.assertEqual(base64.b64decode(self.opened(2,new)["image"]),img(9))
        backup=Path(self.temp.name)/"backup.sqlite3"
        store.backup(backup)
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cartridge_leases").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT snapshot FROM cartridge_journal").fetchone()[0],img(9))
        with self.assertRaises(FileExistsError):
            store.backup(backup)

    def test_integrity_error_preserves_revision(self):
        self.checkpoint(body(self.opened()))
        with self.server.store.transaction(True) as db:
            db.execute("UPDATE cartridge_journal SET sha256=?",("0"*64,))
        self.req("cartridge/open",{"slot":1},status=409)
        self.assertEqual(len(self.server.store.cartridge_history(CREDENTIALS["name"],1)),1)

    def test_process_crash_before_commit_rolls_back(self):
        a=self.opened()
        self.checkpoint(body(a))
        self.stop()
        script="""import os,sys
from cartridge import CartridgeStore
from server import LocalServer
insert=CartridgeStore.insert
def crash(*a,**k):
    insert(*a,**k)
    os._exit(37)
CartridgeStore.insert=staticmethod(crash)
s=LocalServer(sys.argv[1],0)
print(s.server_port,flush=True)
s.serve_forever()
"""
        proc=subprocess.Popen([sys.executable,"-u","-c",script,str(self.db)],cwd=ROOT,stdout=subprocess.PIPE,text=True)
        try:
            port=int(proc.stdout.readline())
            with self.assertRaises((http.client.HTTPException,OSError)):
                request(port,"cartridge/checkpoint",body(a,1,img(2)),self.token)
            self.assertEqual(proc.wait(timeout=5),37)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()
        self.start()
        self.assertEqual(self.req("cartridge/status",dict(slot=1,lease=a["lease"]))["revision"],1)
        self.assertEqual(base64.b64decode(self.opened()["image"]),img(1))

    def test_sdl_emulator_fixture_load_save_reload(self):
        if sys.platform!="linux" or not shutil.which("gcc"):
            self.skipTest("Linux synthetic libretro test")
        library=Path(self.temp.name)/"probe.so"
        subprocess.run(["gcc","-shared","-fPIC","-std=c11","-Wall","-Werror",
                        str(ROOT/"tests/probe_core.c"),"-o",str(library)],check=True)
        os.environ["SDL_VIDEODRIVER"]="dummy"
        os.environ["SDL_AUDIODRIVER"]="dummy"
        self.server.drop_next=True
        for slot,expected in [(1,9),(1,10),(2,9)]:
            s=Session(self.port,CREDENTIALS["name"],CREDENTIALS["password"])
            try:
                self.assertEqual(play(library,None,b"12345678",s,slot,frame_limit=68),
                                 (68,68,68*800,1))
                self.assertTrue(s.wait_pending())
                # Inspect DB, not a local client save.
                with self.server.store.transaction() as db:
                    uid=self.server.store.user_id(db,CREDENTIALS["name"])
                    row=self.server.store.row(db,uid,slot,s.revision)
                    self.assertEqual(len(row["snapshot"]),SIZE)
                    self.assertEqual(row["snapshot"][0],expected)
                    self.assertEqual(row["snapshot"][2],42)
            finally:
                s.close()

class Local(unittest.TestCase):
    def test_stability_and_autodetection(self):
        j=StableSave(None)
        self.assertIsNone(j.observe(b"\xff"*131072,1))
        self.assertIsNone(j.observe(b"\xff"*SIZE,10))
        self.assertIsNone(j.observe(b"\x00"*SIZE,10))
        self.assertIsNone(j.observe(img(1),0))
        self.assertIsNone(j.observe(img(1),.9))
        self.assertIsNone(j.observe(img(2),.9))
        self.assertEqual(j.observe(img(2),1),img(2))
        self.assertIsNone(j.observe(img(2),5))
        with self.assertRaises(RuntimeError):
            j.observe(b"X"*42,1)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"bad.gba"
            p.write_bytes(b"fixture")
            with self.assertRaises(ValueError):
                load_rom(p)
            self.assertEqual(p.read_bytes(),b"fixture")

    def test_prepare_reuses_runtime_and_never_overwrites(self):
        from prepare_phase3 import prepare
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            old2,new=[root/f"p{i}" for i in (2,3)]
            old=CartridgeStore(old2/"data"/"local.sqlite3")
            old.authenticate(**CREDENTIALS,register=True)
            old.import_cartridge(CREDENTIALS["name"],1,img(8),"Phase 2 test save")
            (old2/"runtime").mkdir(parents=True)
            (old2/"runtime"/"mgba_libretro.dll").write_bytes(b"tested-core")
            (old2/"runtime"/"SDL2.dll").write_bytes(b"tested-sdl")
            new.mkdir()
            db=new/"data"/"local.sqlite3"
            with patch("prepare_phase3.ROOT",new),patch("prepare_phase3.DEFAULT_DB",db):
                prepare(old2)
                self.assertTrue(db.is_file())
                core=new/"runtime"/"mgba_libretro.dll"
                self.assertEqual(core.read_bytes(),b"tested-core")
                saved=CartridgeStore(db)
                token=saved.authenticate(**CREDENTIALS)
                self.assertEqual(base64.b64decode(saved.open_slot(token,1)["image"]),img(8))
                core.write_bytes(b"working-local-copy")
                previous=db.read_bytes()
                prepare(old2)
                self.assertEqual(core.read_bytes(),b"working-local-copy")
                self.assertEqual(db.read_bytes(),previous)

    def test_migrate_phase0_without_modification(self):
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/"phase0.sqlite3"
            dst=Path(tmp)/"phase2.sqlite3"
            old=Store(src)
            token=old.authenticate(**CREDENTIALS,register=True)
            old.apply(token,1,0,secrets.token_hex(16),"create")
            before=src.read_bytes()
            migrate(src,dst)
            self.assertEqual(src.read_bytes(),before)
            new=CartridgeStore(dst)
            with self.assertRaises(Problem):
                new.cartridge_slots(token)
            fresh=new.authenticate(**CREDENTIALS)
            self.assertEqual(new.summary(fresh)["slots"][0]["revision"],1)
            self.assertEqual(new.cartridge_slots(fresh)["slots"][0]["revision"],0)
            with self.assertRaises(FileExistsError):
                migrate(src,dst)
            self.assertEqual(src.read_bytes(),before)

if __name__=="__main__":
    unittest.main()
