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
EVENT_FLAGS=0x02001C88
COPYBOT_FLAG=0x1729
SPRITE_OVERRIDE=0x02000AA4
PET_AVATARS=("megaman","heatman","elecman","slashman","eraseman","chargeman")

def controlled_avatar(read,group):
    # The native player loader uses GameState.CurPETNavi on the net and
    # Lan on land unless the CopyBot-active flag is set.
    if group<0x80:
        flag=read(EVENT_FLAGS+COPYBOT_FLAG//8,1)[0]
        if not flag & (0x80>>(COPYBOT_FLAG%8)):
            return "lan"
        return "unknown" if read(SPRITE_OVERRIDE,1)[0] else "megaman"
    if read(SPRITE_OVERRIDE,1)[0]:
        return "unknown"
    navi=read(GAMESTATE+1,1)[0]
    return PET_AVATARS[navi] if navi<len(PET_AVATARS) else "unknown"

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
    avatar:str="unknown"

    def position(self):
        return dict(group=self.group,number=self.number,x=self.x,y=self.y,z=self.z,
                    facing=self.facing,moving=self.moving,avatar=self.avatar)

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
        return World(group,number,*position,facing,u8(PLAYER+9) in (4,8),camera,draw,
                     controlled_avatar(read,group))
    except (ValueError,IndexError,struct.error,TypeError):
        return None

class PresenceAnchor:
    """Publish a stationary last map position during known non-overworld modes."""
    def __init__(self):
        self.pose=None

    def publish(self, world, read):
        try:
            mode_ptr=struct.unpack("<I",read(TOOLKIT,4))[0]
            mode=read(mode_ptr,1)[0]
            sub=read(GAMESTATE,1)[0]
            room=tuple(read(GAMESTATE+4,2))
            warp=read(0x02011BC0,1)[0]
            if warp:
                self.pose=None
                return None
            if world is not None and world.draw:
                self.pose=world.position()
                return dict(self.pose)
            # The PET menu, mail, shop and chip trader leave the map UI;
            # battle is a sub-mode of the game. Never invent new coordinates.
            menu=mode in (0x28,0x2C,0x34,0x48) or (mode==4 and sub==0x18)
            battle=mode==4 and sub in (8,0x0C)
            dialog=(mode==4 and sub==4 and
                    (read(GAMESTATE+0x0A,1)[0] or read(GAMESTATE+0x10,1)[0]
                     or read(CHAT_FLAGS,1)[0]&0x80))
            if self.pose and room==(self.pose["group"],self.pose["number"]) and (menu or battle or dialog):
                return dict(self.pose,moving=False)
            if world is not None:
                self.pose=world.position()
                return dict(self.pose,moving=False)
        except (ValueError,IndexError,TypeError,struct.error):
            pass
        self.pose=None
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
        start,end,when,duration=actor
        t=max(0,min(1,(now-when)/duration))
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
            duration=max(.06,min(.18,sampled-self.last_sample)) if self.last_sample else .1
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
                active[name]=((start,end,now,duration),peer)
            self.peers=active
            self.last_sample=sampled
        visible=[]
        for name,(actor,peer) in self.peers.items():
            px,py=project(*self.at(actor,now),world.camera)
            if 0<=px<240 and 0<=py<160:
                visible.append((px,py,name,peer["facing"],peer["moving"]))
        return sorted(visible,key=lambda p:p[1])
