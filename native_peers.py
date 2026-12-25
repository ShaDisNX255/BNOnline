"""Opt-in native multiplayer peers on supported story maps.

Private ROM scripts are initialized in genuinely free NPC objects after map load.
Original NPC lists, ROM files, story scripts and save RAM are not modified.

ROM table layout and NPC command meanings: Cyberworld Endless,
src/map/mapslot.c, src/online/puppet.c and src/emu/bn6.h.
"""
import struct
import time
from collections import Counter
from overworld import project

ROM=0x08000000
ROM_SIZE=0x800000
EXTENDED_SIZE=0x1000000
SPRITE_TABLE=0x08031CC4
RW_NPCS=0x08034638
NET_NPCS=0x080347E0
RW_LOADER=0x08030904
NET_LOADER=0x0803093C
NPC_OBJECTS=0x020057B0
NPC_SIZE=0xD8
NPC_COUNT=16
# Limit this first dynamic allocation test; leave two live slots for story actors.
MAX_REMOTE=3
STORY_RESERVE=2
# Documented US BN6 map group/room counts. Ignore unused group and HP IDs.
REAL_COUNTS=(2,5,11,5,5,4,5)
NET_ROOMS={
    0x80:range(2),0x81:range(3),0x82:range(3),0x83:range(3),
    0x85:range(5),0x88:(0,1,3,5,6),0x8C:range(16),0x8D:range(16),
    0x90:range(3),0x91:range(3),0x92:range(2),0x93:range(2),
    0x94:range(3),0x95:range(4),0x96:range(3),
}
ROOMS=tuple((g,i) for g,count in enumerate(REAL_COUNTS) for i in range(count)) + tuple(
    (g,i) for g,rooms in NET_ROOMS.items() for i in rooms)
SPRITES={"lan":0x00,"megaman":0x37,"heatman":0x47,"elecman":0x49,
         "slashman":0x4B,"eraseman":0x50,"chargeman":0x4F}
NET_AVATARS=("megaman","heatman","elecman","slashman","eraseman","chargeman")

def read(data,address,size):
    offset=address-ROM
    if not (0<=offset and offset+size<=ROM_SIZE):
        raise ValueError("Table pointer outside the verified ROM.")
    return data[offset:offset+size]

def u32(data,address):
    return struct.unpack("<I",read(data,address,4))[0]

def u16(data,address):
    return struct.unpack("<H",read(data,address,2))[0]

def entry(data,table,group,number):
    return u32(data,table+group*4)+number*4

def npc_list(data,address):
    scripts=[]
    for i in range(65):
        ptr=u32(data,address+i*4)
        if ptr==0xFF:
            return scripts
        read(data,ptr,1)
        scripts.append(ptr)
    raise ValueError("NPC list has no bounded terminator.")

def sprite_load_table(data,group):
    root=RW_LOADER if group<0x80 else NET_LOADER
    index=group if group<0x80 else group-0x80
    fn=u32(data,root+index*4)&~1
    # Map loader: lsls r1, r1, #2; ldr r0, [pc, #imm]; ldr r0, [r0,r1].
    for pc in range(fn,fn+160,2):
        op=u16(data,pc+2)
        if u16(data,pc)==0x0089 and op&0xFF00==0x4800 and u16(data,pc+4)==0x5840:
            return u32(data,((pc+6)&~3)+(op&255)*4)
    raise ValueError("Could not locate map sprite load table.")

def sprite_bytes(data,category,index):
    if not 0<=category<=9:
        raise ValueError("Unknown sprite category.")
    table=u32(data,SPRITE_TABLE+category*4)
    pointer=u32(data,table+index*4)
    address=pointer&0x7FFFFFFF
    read(data,address,4)
    if not pointer&0x80000000:
        return 0
    header=u32(data,address)
    size=header>>8
    if header&255!=0x10 or not 0<size<=0x8800:
        raise ValueError("Unrecognized compressed sprite.")
    return size

def sprite_options(data,group,number,names):
    """Return allowed avatar IDs and, if needed, a preserved sprite load list."""
    available={}
    compressed=[]
    for name in names:
        index=SPRITES[name]
        try:
            needed=sprite_bytes(data,6,index)
        except ValueError:
            continue
        if needed:
            compressed.append((name,index,needed))
        else:
            available[name]=index
    if not compressed:
        return available,None
    try:
        slot=sprite_load_table(data,group)+number*4
        address=u32(data,slot)
        sprites=[]
        for i in range(13):
            cat,idx=read(data,address+i*2,2)
            if cat==idx==0xFF:
                break
            if cat%4 or cat>36:
                raise ValueError("Unrecognized map sprite list.")
            sprites.append((cat,idx))
        else:
            raise ValueError("Sprite list has no bounded terminator.")
    except ValueError:
        # Uncompressed sprites are still usable without changing the list.
        return available,None
    for name,index,_ in compressed:
        if (24,index) in sprites:
            available[name]=index
    try:
        used=sum(sprite_bytes(data,c//4,i) for c,i in sprites)
    except ValueError:
        return available,None
    changed=False
    for name,index,needed in compressed:
        if name in available:
            continue
        if len(sprites)>=12 or used+needed>0x8800:
            continue
        sprites.append((24,index))
        used+=needed
        available[name]=index
        changed=True
    extra=(slot,bytes(v for pair in sprites+[(255,255)] for v in pair)) if changed else None
    return available,extra

class NativePeers:
    def __init__(self):
        self.scripts={}
        self.avatars={}
        self.core=None
        self.available=False
        self.last_room=None
        self.last_owner=None
        self.assignments={}
        self.visible_loops=set()
        self.script_indices={}
        self.retiring=set()
        self.ready_frames=0
        self.allocation_refused=False

    def prepare(self,rom):
        if len(rom)!=ROM_SIZE:
            print("Native peers: expected an 8 MiB original ROM; using overlay.",flush=True)
            return rom
        work=bytearray(rom)
        def alloc(payload):
            while len(work)%4:
                work.append(0xFF)
            address=ROM+len(work)
            work.extend(payload)
            return address

        # Some maps can share pointer tables. Do not redirect an entry unless
        # it belongs to just one supported room.
        npc_entries={}
        sprite_entries={}
        for room in ROOMS:
            group,number=room
            g=group if group<0x80 else group-0x80
            try:
                slot=entry(rom,RW_NPCS if group<0x80 else NET_NPCS,g,number)
                u32(rom,slot)
                npc_entries[room]=slot
            except ValueError:
                pass
            try:
                slot=sprite_load_table(rom,group)+number*4
                u32(rom,slot)
                sprite_entries[room]=slot
            except ValueError:
                pass
        entry_counts=Counter(list(npc_entries.values())+list(sprite_entries.values()))
        used_slots=set()
        skipped=0
        for room in ROOMS:
            group,number=room
            main="lan" if group<0x80 else "megaman"
            names=("lan","megaman") if group<0x80 else NET_AVATARS
            try:
                slot=npc_entries.get(room)
                if slot is None or entry_counts[slot]!=1:
                    raise ValueError("Unverified or shared NPC list pointer.")
                original=npc_list(rom,u32(rom,slot))
                avatars,extra=sprite_options(rom,group,number,names)
                if main not in avatars:
                    raise ValueError("No safe default avatar sprite.")
                edit_slots={slot}
                if extra:
                    edit_slots.add(extra[0])
                    if len(edit_slots)!=2 or entry_counts[extra[0]]!=1:
                        raise ValueError("Overlapping or shared map tables.")
                if edit_slots&used_slots:
                    raise ValueError("Map table shares an already patched pointer.")
                # Prepare peer scripts, but let the original map load unmodified.
                scripts=[]
                for peer_index in range(MAX_REMOTE):
                    index=avatars[main]
                    init=bytes((0x09,0x25,index,24,0x0A,0,0x1F,0x0E,0x13))
                    dynamic=bytes((0x09,0x25,index,24,0x16,0,0x14))+struct.pack("<hhh",0,0,0)
                    code=init+dynamic+bytes((0x10,1,0x02))+bytes(4)
                    script=alloc(code)
                    loop=script+len(init)
                    struct.pack_into("<I",work,script-ROM+len(code)-4,loop)
                    scripts.append((script,loop,len(code)))
                    self.script_indices[script]=len(original)+peer_index
                if extra:
                    sprite_slot,payload=extra
                    new_sprites=alloc(payload)
                    struct.pack_into("<I",work,sprite_slot-ROM,new_sprites)
                used_slots.update(edit_slots)
                self.scripts[room]=tuple(scripts)
                self.avatars[room]=avatars
            except (ValueError,struct.error) as exc:
                skipped+=1
                print(f"Native peers: skipped {group:02X}:{number:02X}: {exc}",flush=True)
        print(f"Native peers: prepared {len(self.scripts)} maps; {skipped} skipped. "
              f"Up to {MAX_REMOTE} remote NPCs per map.",flush=True)
        if not self.scripts:
            return rom
        # A power-of-two cartridge size permits an in-memory mGBA mapping.
        work.extend(b"\xff"*(EXTENDED_SIZE-len(work)))
        return bytes(work)

    def attach(self,core):
        self.core=core
        self.available=bool(self.scripts and core.private_rom_alias())
        if self.scripts and not self.available:
            raise RuntimeError("Native peers: mGBA did not map our private ROM buffer. "
                               "Restart without --native-peers and report this message.")
        print("Native peers: "+("private ROM backing confirmed" if self.available else
                               "no supported map (using overlay)"),flush=True)

    def hide(self):
        if self.available:
            if not self.core.private_rom_alias():
                self.available=False
            else:
                for loop in self.visible_loops:
                    self.core.write_rom_extension(loop,b"\x09")
        self.visible_loops.clear()

    def owned_slots(self,scripts):
        owned={}
        initialized=set()
        active=0
        for i in range(NPC_COUNT):
            npc=NPC_OBJECTS+i*NPC_SIZE
            if not self.core.read_ram(npc,1)[0]&1:
                continue
            active+=1
            pending=self.core.read_ram(npc+8,1)[0]==0
            # Before the native initializer runs, the script pointer is at +0x60.
            at=struct.unpack("<I",self.core.read_ram(npc+(0x60 if pending else 0x4C),4))[0]
            for script,_,size in scripts:
                if script<=at<script+size:
                    owned[script]=i
                    if not pending:
                        initialized.add(script)
                    break
        return owned,initialized,active

    def retire_room(self,room):
        # Let our own bytecode invoke the game's usual NPC cleanup.
        for script,loop,_ in self.scripts.get(room,()):
            if self.core.write_rom_extension(loop,b"\x03"):
                self.retiring.add(script)

    def before_frame(self,world,actors):
        self.hide()
        if not self.available:
            return []
        room=world.room if world else None
        if room!=self.last_room:
            self.retire_room(self.last_room)
            self.last_room=room
            self.last_owner=None
            self.assignments.clear()
            self.ready_frames=0
            self.allocation_refused=False
        if room not in self.scripts or not world.draw or actors.room!=room:
            self.retire_room(room)
            self.ready_frames=0
            return []
        scripts=self.scripts[room]
        try:
            if self.core.read_ram(0x02001B90,1)[0]:
                self.retire_room(room)
                self.ready_frames=0
                return []
            owned,initialized,active=self.owned_slots(scripts)
        except ValueError:
            return []
        self.ready_frames+=1
        self.retiring.intersection_update(owned)
        stock=active-len(owned)
        state=(stock,tuple(sorted(owned)))
        if state!=self.last_owner:
            self.last_owner=state
            print(f"Native peers: map {room[0]:02X}:{room[1]:02X}, "
                  f"stock {stock}, native {len(owned)}, free {NPC_COUNT-active}",flush=True)
        now=time.monotonic()
        allowed=self.avatars[room]
        candidates=[(name,actor,peer) for name,(actor,peer) in actors.peers.items()
                    if peer.get("avatar") in allowed and now-actors.last_sample<=1]
        candidates.sort(key=lambda item:(max(abs(item[2]["x"]-world.x),
                                             abs(item[2]["y"]-world.y)),item[0].casefold()))
        capacity=max(0,NPC_COUNT-STORY_RESERVE-stock)
        candidates=candidates[:min(MAX_REMOTE,capacity)]
        selected={name for name,_,_ in candidates}
        usable=set(owned)-self.retiring
        assignments={name:script for name,script in self.assignments.items()
                     if name in selected and script in usable}
        free=[script for script in owned if script in usable and script not in assignments.values()]
        for name,_,_ in candidates:
            if name not in assignments and free:
                assignments[name]=free.pop(0)
        self.assignments=assignments
        loops={script:loop for script,loop,_ in scripts}
        # Retire spare objects on departure or if story occupancy rises.
        for script in free:
            if self.core.write_rom_extension(loops[script],b"\x03"):
                self.retiring.add(script)
        # Allocate at most one object per frame, only in a settled overworld.
        # Uninitialized and retiring objects still count against the pool.
        if self.ready_frames>=5 and len(assignments)<len(candidates) and not self.retiring:
            for script,loop,_ in scripts:
                if script not in owned:
                    if self.core.write_rom_extension(loop,b"\x09"):
                        result=self.core.allocate_native_peer(script,self.script_indices[script],STORY_RESERVE)
                        if result:
                            self.allocation_refused=False
                        elif not self.allocation_refused:
                            self.allocation_refused=True
                            print(f"Native peers: allocation guard refused in {room[0]:02X}:{room[1]:02X}",flush=True)
                    break
        rendered=[]
        for name,actor,peer in candidates:
            script=assignments.get(name)
            if script not in initialized or script in self.retiring:
                continue
            loop=loops[script]
            x,y,z=(round(v) for v in actors.at(actor,now))
            facing=peer["facing"]
            moving=peer["moving"]
            animation=facing+(8 if moving else 0)
            sprite=allowed[peer["avatar"]]
            # NPC bytecode changes native sprite ID, animation and position.
            # The game reloads its sprite only when the ID changes.
            pose=bytes((0x08,0x25,sprite,24,0x16,animation,0x14))+struct.pack("<hhh",x,y,z)
            if self.core.write_rom_extension(loop,pose):
                self.visible_loops.add(loop)
                rendered.append((room,name,(x,y,z),facing,moving))
        return rendered

    @staticmethod
    def overlay(markers,world,native):
        if not native or world is None or not world.draw:
            return markers
        drawn=[peer for peer in native if peer[0]==world.room]
        names={peer[1] for peer in drawn}
        remaining=[marker for marker in markers if marker[2] not in names]
        # Native sprites are drawn by the GBA; SDL only adds their labels.
        for _,name,pos,facing,moving in drawn:
            px,py=project(*pos,world.camera)
            if 0<=px<240 and 0<=py<160:
                remaining.append((px,py,name,facing,moving,True))
        return remaining
