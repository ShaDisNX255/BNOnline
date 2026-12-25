"""Ephemeral, same-map presence relay. Never stores player story state."""
import threading
import time

from store import require, fingerprint, GAME
from cartridge import meta

PROTOCOL=3
TTL=1.5  # invitations still require fresh presence
GHOST_TTL=15
NEAR=400
MAX_PEERS=32
FIELDS={"group","number","x","y","z","facing","moving","avatar"}
AVATARS={"lan","megaman","heatman","elecman","slashman","eraseman","chargeman","unknown"}

def valid_position(value):
    if value is None:
        return None
    require(isinstance(value,dict) and set(value)==FIELDS,"Invalid position fields.")
    for key in ("group","number","facing","x","y","z"):
        require(type(value[key]) is int,"Invalid position type.")
    require(type(value["moving"]) is bool,"Invalid movement flag.")
    require(isinstance(value["avatar"],str) and value["avatar"] in AVATARS,
            "Invalid avatar identity.")
    require((0<=value["group"]<=6 or 0x80<=value["group"]<=0x9f) and
            0<=value["number"]<=255 and 0<=value["facing"]<=7 and
            all(-8192<=value[k]<=8192 for k in ("x","y","z")),"Position outside supported bounds.")
    return dict(value)

class Presence:
    def __init__(self,clock=time.monotonic):
        self.clock=clock
        self.lock=threading.Lock()
        self.entries={}

    def update(self,store,token,slot,lease,position):
        pose=valid_position(position)
        with store.transaction() as db:
            uid=store.authorize(db,token,slot,lease)
            name=store.character(db,uid,slot)
            require(name is not None,"Choose a character name first.",409)
            # Only live, currently authorized slot leases can be returned.
            live={r["account"]:(r["session"],r["lease"]) for r in db.execute(
                "SELECT l.account,l.session,l.lease FROM cartridge_leases l "
                "JOIN sessions s ON s.account=l.account AND s.fingerprint=l.session "
                "WHERE l.game=? AND s.expires>?",(GAME,int(time.time())))}
            head=meta(store.head(db,uid,slot))
            with self.lock:
                now=self.clock()
                self.entries={u:e for u,e in self.entries.items()
                              if now-e[0]<GHOST_TTL and live.get(u)==e[1]}
                if pose is None:
                    self.entries.pop(uid,None)
                    return dict(slot=slot,peers=[],**head)
                self.entries[uid]=(now,(fingerprint(token),lease),dict(pose,name=name))
                peers=[]
                for other,entry in self.entries.items():
                    state=entry[2] if now-entry[0]<TTL else dict(entry[2],moving=False)
                    if other==uid or (state["group"],state["number"])!=(pose["group"],pose["number"]):
                        continue
                    distance=max(abs(state["x"]-pose["x"]),abs(state["y"]-pose["y"]))
                    if distance<=NEAR:
                        peers.append((distance,state))
                peers.sort(key=lambda e:(e[0],e[1]["name"].casefold()))
                return dict(slot=slot,peers=[p for _,p in peers[:MAX_PEERS]],**head)
