"""Authenticated Phase 3 loopback client; upload and presence share one worker."""
import base64
import hashlib
import http.client
import json
import re
import secrets
import threading
import time

from cartridge import GAME, FORMAT, SIZE, identity
from presence import PROTOCOL as PRESENCE_PROTOCOL, MAX_PEERS, valid_position
from store import Problem

class ProtocolError(RuntimeError):
    pass

class Retryable(RuntimeError):
    pass

class Session:
    def __init__(self,port,username,password):
        self.port=port
        self.token=""
        self.lock=threading.Lock()
        self.stop=threading.Event()
        self.wake=threading.Event()
        self.worker=None
        self.slot=None
        self.lease=None
        self.revision=0
        self.digest=None
        self.last_receipt=None
        self.ack_count=0
        self.pending=None
        self.pose=None
        self.peers=[]
        self.peers_at=0
        self.last_ok=0.0
        self.state="Connecting"
        try:
            self.check_identity(self.request("cartridge/info"))
            if self.request("presence/info").get("protocol")!=PRESENCE_PROTOCOL:
                raise ProtocolError("Wrong presence protocol.")
        except ProtocolError as exc:
            raise ProtocolError("Start the Phase 3 server and try again.") from exc
        self.token=self.request("login",{"name":username,"password":password})["token"]
        try:
            summary=self.request("cartridge/slots")
            self.check_identity(summary)
            self.name=summary["name"]
            if not re.fullmatch("[a-zA-Z0-9_]{3,24}",self.name):
                raise ProtocolError("Unexpected account identifier.")
            self.slots=summary["slots"]
            self.last_ok=time.monotonic()
            self.state="Online"
        except BaseException:
            self.close()
            raise

    @staticmethod
    def check_identity(summary):
        if any(summary.get(k)!=v for k,v in identity().items()):
            raise ProtocolError("Start the Phase 3 server for this game.")

    def request(self,endpoint,body=None):
        conn=http.client.HTTPConnection("127.0.0.1",self.port,timeout=2)
        try:
            headers={"Content-Type":"application/json"}
            if self.token:
                headers["Authorization"]="Bearer "+self.token
            conn.request("GET" if body is None else "POST","/api/"+endpoint,
                         json.dumps(body,separators=(",",":")) if body is not None else None,headers)
            resp=conn.getresponse()
            raw=resp.read(1024*1024+1)
            if len(raw)>1024*1024:
                raise ProtocolError("Unexpected response size.")
            data=json.loads(raw)
            if not isinstance(data,dict):
                raise ProtocolError("Unexpected server response.")
            if resp.status==401:
                raise PermissionError(data.get("error","Session ended."))
            if resp.status in (429,500,502,503,504):
                raise Retryable(data.get("error",f"HTTP {resp.status}"))
            if resp.status!=200:
                raise ProtocolError(data.get("error",f"HTTP {resp.status}"))
            return data
        finally:
            conn.close()

    @staticmethod
    def check_meta(data):
        rev=data.get("revision")
        digest=data.get("sha256")
        if type(rev) is not int or rev<0 or not (
                (rev==0 and digest is None) or
                (rev>0 and isinstance(digest,str) and re.fullmatch("[0-9a-f]{64}",digest))):
            raise ProtocolError("Invalid checkpoint metadata.")
        return rev,digest

    def open_slot(self,slot):
        if self.worker or self.slot is not None:
            raise RuntimeError("A cartridge slot is already open.")
        data=self.request("cartridge/open",{"slot":slot})
        self.check_identity(data)
        rev,digest=self.check_meta(data)
        lease=data.get("lease")
        if data.get("slot")!=slot or not isinstance(lease,str) or not re.fullmatch("[0-9a-f]{32}",lease):
            raise ProtocolError("Unexpected slot session.")
        encoded=data.get("image")
        if rev==0:
            if encoded is not None:
                raise ProtocolError("Unexpected image in empty slot.")
            image=None
        else:
            try:
                image=base64.b64decode(encoded,validate=True)
            except (TypeError,ValueError):
                raise ProtocolError("Invalid checkpoint encoding.") from None
            if len(image)!=SIZE or hashlib.sha256(image).hexdigest()!=digest:
                raise ProtocolError("Server checkpoint failed size or checksum verification.")
        self.slot,self.lease=slot,lease
        self.revision,self.digest=rev,digest
        self.last_ok=time.monotonic()
        return image

    def queue_save(self,image):
        if len(image)!=SIZE:
            raise ValueError("Invalid SRAM size.")
        with self.lock:
            if self.state.startswith("Session ended"):
                # A heartbeat may revoke the session during a running frame.
                # Leave the server checkpoint untouched; the next frame pauses.
                return False
            if self.pending is not None or self.slot is None:
                raise RuntimeError("Cannot queue this checkpoint.")
            digest=hashlib.sha256(image).hexdigest()
            if digest==self.digest:
                return False
            self.pending=dict(slot=self.slot,lease=self.lease,base=self.revision,
                              request_id=secrets.token_hex(16),game=GAME,format=FORMAT,
                              sha256=digest,image=base64.b64encode(image).decode("ascii"))
        self.wake.set()
        return True

    def set_pose(self,pose):
        with self.lock:
            self.pose=pose

    def peer_snapshot(self):
        with self.lock:
            return self.peers,self.peers_at

    @staticmethod
    def parse_peers(data):
        peers=data.get("peers")
        if not isinstance(peers,list) or len(peers)>MAX_PEERS:
            raise ProtocolError("Invalid presence response.")
        clean=[]
        names=set()
        for peer in peers:
            if not isinstance(peer,dict) or not isinstance(peer.get("name"),str) or not re.fullmatch("[A-Za-z0-9_]{3,24}",peer["name"]):
                raise ProtocolError("Invalid peer identity.")
            try:
                pose=valid_position({k:v for k,v in peer.items() if k!="name"})
            except Problem as exc:
                raise ProtocolError("Invalid peer coordinates.") from exc
            if pose is None or peer["name"].casefold() in names:
                raise ProtocolError("Invalid peer list.")
            names.add(peer["name"].casefold())
            clean.append(dict(pose,name=peer["name"]))
        return clean

    def tick(self):
        with self.lock:
            pending=self.pending
            expected=(self.revision,self.digest)
            pose=self.pose
        try:
            if pending is not None:
                # Retry exactly this request ID and exact bytes after a lost reply.
                data=self.request("cartridge/checkpoint",pending)
                rev,digest=self.check_meta(data)
                if (rev,digest,data.get("slot"),data.get("request_id")) != (
                    pending["base"]+1,pending["sha256"],self.slot,pending["request_id"]):
                    raise ProtocolError("Checkpoint receipt did not match the request.")
                with self.lock:
                    self.revision,self.digest=rev,digest
                    self.pending=None
                    self.ack_count+=1
                    self.last_receipt=time.monotonic()
                    self.state="Online"
                    self.last_ok=time.monotonic()
                print(f"Saved to server: slot {self.slot}, revision {rev}, SHA-256 {digest[:16]}"
                      + (" (receipt recovered)" if data.get("replay") else ""),flush=True)
            else:
                data=self.request("presence",{"slot":self.slot,"lease":self.lease,"position":pose})
                if data.get("slot")!=self.slot or self.check_meta(data)!=expected:
                    raise ProtocolError("Server checkpoint changed. Close and reload.")
                peers=self.parse_peers(data)
                with self.lock:
                    self.peers=peers
                    self.peers_at=time.monotonic()
                    self.state="Online"
                    self.last_ok=time.monotonic()
        except (PermissionError,ProtocolError) as exc:
            with self.lock:
                self.state="Session ended - close and sign in"
                self.peers=[]
                self.peers_at=0
            print(f"Server session ended: {exc}",flush=True)
        except (OSError,ValueError,Retryable,http.client.HTTPException) as exc:
            with self.lock:
                was=self.state
                self.state="Disconnected - paused"
                self.peers=[]
                self.peers_at=0
            if was!="Disconnected - paused":
                print(f"Connection interrupted: {exc}",flush=True)

    def status(self):
        with self.lock:
            if self.state=="Online":
                if self.pending is not None:
                    return "Saving to server"
                if time.monotonic()-self.last_ok>3:
                    return "Disconnected - paused"
            return self.state

    def start(self):
        if self.slot is None or self.worker is not None:
            raise RuntimeError("Open one slot before starting the network worker.")
        def watch():
            while not self.stop.is_set():
                self.wake.clear()
                self.tick()
                if self.status().startswith("Session ended"):
                    return
                self.wake.wait(.5 if self.status()=="Disconnected - paused" else .1)
        self.worker=threading.Thread(target=watch,daemon=True)
        self.worker.start()

    def wait_pending(self,timeout=5):
        end=time.monotonic()+timeout
        while True:
            with self.lock:
                if self.pending is None:
                    return True
                if self.state.startswith("Session ended"):
                    return False
            if time.monotonic()>=end:
                return False
            time.sleep(.05)

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.worker:
            self.worker.join(3)
        if self.token:
            try:
                self.request("logout",{})
            except (OSError,ValueError,RuntimeError,http.client.HTTPException):
                pass
            self.token=""
