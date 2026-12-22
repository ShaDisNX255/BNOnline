"""Read-only US Gregar overworld adapter, based on documented public RAM fields.

Source: Cyberworld Endless v0.29.2 src/emu/bn6.h, bn6_forms.h and
src/gfx/map_label.c. No ROM modifications, sprite data or game-state writes.
"""
from dataclasses import dataclass
import struct
import time

TOOLKIT=0x020093B0
GAMESTATE=0x02001B80
PLAYER=0x02009F40
FADE=0x0200A440
CHAT_FLAGS=0x02009F38

@dataclass(frozen=True)
class World:
    group:int
    number:int
    x:int
    y:int
    z:int
    facing:int
    moving:bool
    camera:tuple
    draw:bool

    def position(self):
        return dict(group=self.group,number=self.number,x=self.x,y=self.y,z=self.z,
                    facing=self.facing,moving=self.moving)

    @property
    def room(self):
        return (self.group,self.number)

def read_world(read):
    def u8(address):
        return read(address,1)[0]
    def u32(address):
        return struct.unpack("<I",read(address,4))[0]
    def xyz(address):
        return tuple(n>>16 for n in struct.unpack("<iii",read(address,12)))
    try:
        mode=u32(TOOLKIT)
        # All dereferences are bounded through read_ram. Unrecognized modes
        # and fades do not publish presence.
        if u8(mode)!=4 or u8(GAMESTATE)!=4 or u8(FADE)==1 or u8(FADE+3):
            return None
        if u8(PLAYER+8)!=4:
            return None
        group,number=read(GAMESTATE+4,2)
        if not (0<=group<=6 or 0x80<=group<=0x9f):
            return None
        facing=u8(PLAYER+0x10)
        if facing>7:
            return None
        position=xyz(PLAYER+0x1c)
        camera_ptr=u32(TOOLKIT+0x0c)
        if not 0x02000000<=camera_ptr<=0x02040000-80:
            return None
        camera=xyz(camera_ptr+0x3c)
        if any(abs(n)>8192 for n in (*position,*camera)):
            return None
        draw=not (u8(GAMESTATE+0x0a) or u32(CHAT_FLAGS)&0x80)
        return World(group,number,*position,facing,u8(PLAYER+9) in (4,8),camera,draw)
    except (ValueError,IndexError,struct.error,TypeError):
        return None

def project(x,y,z,camera):
    dx,dy,dz=x-camera[0],y-camera[1],z-camera[2]
    return round(120+dx+dy),round(82+(dy-dx)/2-dz)

class Actors:
    """Interpolate received positions on the local display, never in emulated RAM."""
    def __init__(self):
        self.room=None
        self.last_sample=0
        self.peers={}

    def clear(self):
        self.room=None
        self.last_sample=0
        self.peers.clear()

    @staticmethod
    def at(actor,now):
        start,end,when=actor
        t=max(0,min(1,(now-when)/.1))
        return tuple(a+(b-a)*t for a,b in zip(start,end))

    def frame(self,world,snapshot,now=None):
        now=time.monotonic() if now is None else now
        peers,sampled=snapshot
        if world is None or not world.draw or not sampled or now-sampled>1:
            self.clear()
            return []
        if world.room!=self.room:
            self.clear()
            self.room=world.room
        if sampled!=self.last_sample:
            active={}
            for peer in peers:
                if (peer["group"],peer["number"])!=world.room:
                    continue
                name=peer["name"]
                end=(peer["x"],peer["y"],peer["z"])
                previous=self.peers.get(name)
                start=self.at(previous[0],now) if previous else end
                if max(abs(a-b) for a,b in zip(start,end))>64:
                    start=end
                active[name]=((start,end,now),peer)
            self.peers=active
            self.last_sample=sampled
        visible=[]
        for name,(actor,peer) in self.peers.items():
            px,py=project(*self.at(actor,now),world.camera)
            if 0<=px<240 and 0<=py<160:
                visible.append((px,py,name,peer["facing"],peer["moving"]))
        return sorted(visible,key=lambda p:p[1])
