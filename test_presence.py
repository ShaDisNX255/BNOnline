"""Two-account LAN/loopback presence, read-only memory adapter, settings and controls."""
import ctypes
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from client import play
from controls import defaults,validate,pressed_buttons
from display import Display
from marker import draw_marker
from overworld import read_world,project,Actors,TOOLKIT,GAMESTATE,PLAYER,FADE,CHAT_FLAGS
from preferences import Preferences,seal,unseal
from presence import Presence,TTL
from retro import Core
from server import LocalServer
from session import Session
from test_cartridge import request,CREDENTIALS,OTHER

ROOT=Path(__file__).resolve().parent
def position(**updates):
    return dict(dict(group=0x80,number=1,x=100,y=200,z=0,facing=2,moving=False),**updates)

class Relay(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server=LocalServer(Path(self.tmp.name)/"relay.sqlite3",0)
        self.now=10
        self.server.presence=Presence(lambda:self.now)
        self.thread=threading.Thread(target=self.server.serve_forever,args=(.02,),daemon=True)
        self.thread.start()
        self.addCleanup(self.shutdown)
        self.port=self.server.server_port
        for credentials in (CREDENTIALS,OTHER):
            request(self.port,"register",credentials)
        self.a=Session(self.port,CREDENTIALS["name"],CREDENTIALS["password"])
        self.b=Session(self.port,OTHER["name"],OTHER["password"])
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.a.open_slot(1)
        self.b.open_slot(1)

    def shutdown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def sync(self,session,pose):
        session.set_pose(pose)
        session.tick()
        return session.peer_snapshot()[0]

    def test_two_players_same_map_movement_and_map_switch(self):
        self.assertEqual(self.sync(self.a,position()),[])
        peers=self.sync(self.b,position(x=110))
        self.assertEqual([p["name"] for p in peers],[self.a.name])
        peers=self.sync(self.a,position(x=104,facing=4,moving=True))
        self.assertEqual(peers[0]["x"],110)
        peers=self.sync(self.b,position(x=117,facing=1,moving=True))
        self.assertEqual((peers[0]["x"],peers[0]["facing"],peers[0]["moving"]),(104,4,True))
        self.assertEqual(self.sync(self.a,position(number=2)),[])
        self.assertEqual(self.sync(self.b,position()),[])
        self.assertEqual(self.sync(self.a,position(x=800)),[])
        self.assertEqual(self.sync(self.b,position()),[])

    def test_hide_ttl_and_session_takeover(self):
        self.sync(self.a,position())
        self.assertEqual(len(self.sync(self.b,position())),1)
        self.sync(self.a,None)
        self.assertEqual(self.sync(self.b,position()),[])
        self.sync(self.a,position())
        self.now+=TTL+.01
        self.assertEqual(self.sync(self.b,position()),[])
        self.sync(self.a,position())
        newer=Session(self.port,CREDENTIALS["name"],CREDENTIALS["password"])
        self.addCleanup(newer.close)
        newer.open_slot(1)
        self.assertEqual(self.sync(self.b,position()),[])
        self.sync(self.a,position())
        self.assertTrue(self.a.status().startswith("Session ended"))
        self.assertEqual(self.a.peer_snapshot()[0],[])

    def test_reject_bad_fields_fake_identity_or_wrong_lease(self):
        base=dict(slot=1,lease=self.a.lease,position=position())
        invalid=[dict(base,lease="0"*32),dict(base,slot=2)]
        for item in invalid:
            request(self.port,"presence",item,self.a.token,status=409)
        for p in (position(x=True),position(z=9000),position(name="Fake"),position(facing=8),
                  position(moving=1),{"group":0}):
            request(self.port,"presence",dict(base,position=p),self.a.token,status=400)
        request(self.port,"presence",base,status=401)

    def test_sdl_overlay_with_real_peer_and_memory_descriptors(self):
        if sys.platform!="linux" or not shutil.which("gcc"):
            self.skipTest("Synthetic Linux core and SDL dummy drivers")
        path=Path(self.tmp.name)/"probe.so"
        subprocess.run(["gcc","-shared","-fPIC","-std=c11","-Wall","-Werror",
                        str(ROOT/"tests/probe_core.c"),"-o",str(path)],check=True)
        self.sync(self.b,position(x=111,y=205))
        self.b.start()
        os.environ["SDL_VIDEODRIVER"]="dummy"
        os.environ["SDL_AUDIODRIVER"]="dummy"
        observed=[]
        class Capture(Display):
            def set_overlay(self,markers):
                observed.extend(markers)
                super().set_overlay(markers)
        # Open a fresh session since play opens its own chosen slot.
        c=Session(self.port,CREDENTIALS["name"],CREDENTIALS["password"])
        self.addCleanup(c.close)
        self.assertEqual(play(path,None,b"12345678",c,1,display_factory=Capture,frame_limit=75)[3],1)
        self.assertTrue(any(m[2]==self.b.name and m[0]==136 and m[1]==79 for m in observed),
                        f"No matching marker; observed {observed[:5]}")

class Local(unittest.TestCase):
    def reader(self):
        ew=bytearray(0x40000)
        iw=bytearray(0x8000)
        def write(a,data):
            if a>=0x03000000:
                iw[a-0x03000000:a-0x03000000+len(data)]=data
            else:
                ew[a-0x02000000:a-0x02000000+len(data)]=data
        def read(a,n):
            for base,mem in ((0x02000000,ew),(0x03000000,iw)):
                if base<=a and a+n<=base+len(mem):
                    return bytes(mem[a-base:a-base+n])
            raise ValueError("Outside mapped region")
        write(TOOLKIT,struct.pack("<I",0x03000000))
        write(0x03000000,b"\x04")
        write(TOOLKIT+12,struct.pack("<I",0x02001000))
        write(GAMESTATE,b"\x04")
        write(GAMESTATE+4,b"\x80\x01")
        write(PLAYER+8,b"\x04\x08")
        write(PLAYER+0x10,b"\x02")
        write(PLAYER+0x1c,struct.pack("<iii",100<<16,200<<16,-4<<16))
        write(0x0200103c,struct.pack("<iii",100<<16,200<<16,-4<<16))
        return read,write

    def test_map_camera_modes_and_bounded_reads(self):
        read,write=self.reader()
        world=read_world(read)
        self.assertEqual(world.room,(128,1))
        self.assertEqual(world.position(),position(z=-4,moving=True))
        self.assertEqual(project(world.x,world.y,world.z,world.camera),(120,82))
        self.assertEqual(project(110,200,-4,world.camera),(130,77))
        write(CHAT_FLAGS,b"\x80")
        self.assertFalse(read_world(read).draw)
        write(CHAT_FLAGS,b"\x00")
        write(FADE,b"\x01")
        self.assertIsNone(read_world(read))
        write(FADE,b"\x00")
        write(GAMESTATE,b"\x0c")
        self.assertIsNone(read_world(read))
        write(GAMESTATE,b"\x04")
        write(TOOLKIT+12,struct.pack("<I",0x06000000))
        self.assertIsNone(read_world(read))
        write(TOOLKIT,struct.pack("<I",0xffffffff))
        self.assertIsNone(read_world(read))

    def test_interpolation_and_overlay_expiry(self):
        read,_=self.reader()
        world=read_world(read)
        actors=Actors()
        peer=dict(position(x=110,z=-4),name="TestPeer")
        self.assertEqual(actors.frame(world,([peer],10),10)[0][:2],(130,77))
        peer["x"]=120
        self.assertEqual(actors.frame(world,([peer],10.1),10.1)[0][0],130)
        self.assertEqual(actors.frame(world,([peer],10.1),10.15)[0][0],135)
        self.assertEqual(actors.frame(world,([peer],10.1),10.2)[0][0],140)
        self.assertEqual(actors.frame(world,([peer],10.1),11.2),[])
        self.assertEqual(actors.frame(None,([peer],12),12),[])
        rects=[]
        draw_marker(lambda *args:rects.append(args),120,82,"TestPeer",2,True)
        self.assertGreater(len(rects),20)

    def test_bindings_conflict_reset_and_combined_inputs(self):
        values=defaults()
        values["keyboard"]["A"]="Q"
        values["controller"]["B"]="X / Square"
        self.assertEqual(pressed_buttons({20},{2},values),{8,0})
        self.assertNotIn(8,pressed_buttons({27},set(),values))
        self.assertEqual(validate(values),values)
        values["keyboard"]["B"]="Q"
        with self.assertRaises(ValueError):
            validate(values)

    def test_preferences_roundtrip_forget_and_no_plain_password(self):
        with tempfile.TemporaryDirectory() as temp:
            file=Path(temp)/"settings.json"
            p=Preferences(file)
            p.bindings["keyboard"]["A"]="Q"
            with patch("preferences.seal",return_value="TEST-CIPHER"), patch("preferences.unseal",return_value="My test password"):
                p.remember("Tester","My test password","C:/games/own.gba",2,True)
                self.assertNotIn("My test password",file.read_text())
                restored=Preferences(file)
                self.assertEqual(restored.password(),"My test password")
                self.assertEqual(restored.rom,"C:/games/own.gba")
                self.assertEqual(restored.slot,2)
                self.assertEqual(restored.bindings["keyboard"]["A"],"Q")
                restored.forget()
                self.assertEqual(Preferences(file).password_blob,"")
                self.assertEqual(Preferences(file).bindings["keyboard"]["A"],"Q")
                restored.remember("Tester","Never save this","C:/games/own.gba",3,False)
                self.assertEqual(Preferences(file).password_blob,"")
                self.assertNotIn("Never save this",file.read_text())
            file.write_text("{broken")
            self.assertTrue(Preferences(file).warning)

    @unittest.skipUnless(os.name=="nt","DPAPI is only available on Windows")
    def test_dpapi_windows_real_roundtrip(self):
        opaque=seal("Temporary test password")
        self.assertNotIn("Temporary test password",opaque)
        self.assertEqual(unseal(opaque),"Temporary test password")

if __name__=="__main__":
    unittest.main()
