"""BN Online Phase 3: read-only multiplayer overworld presence."""
import argparse
import ctypes
import logging
import os
from pathlib import Path
import sys
import time
from launcher import select
from overworld import read_world, Actors
from controls import defaults
from retro import Core
from display import Display
from session import Session
from saves import load_rom, StableSave

ROOT=Path(__file__).resolve().parent

def play(core_path,sdl_path,rom,session,slot,runtime_factory=Core,display_factory=Display,frame_limit=None,bindings=None):
    """Run the core from an authenticated server checkpoint. No local .sav files."""
    display=core=None
    journal=StableSave(session.open_slot(slot))
    try:
        display=display_factory(sdl_path)
        display.configure_controls(bindings or defaults())
        core=runtime_factory(core_path,root_system(),display.video,display.sound,lambda:display.pressed)
        print(f"Core {core.name} {core.version}",flush=True)
        fps,rate=core.load(rom,journal.previous)
        print(f"ROM loaded. {fps:.4f} FPS / {rate} Hz. Server slot {slot}: " +
              (f"revision {session.revision}" if journal.previous is not None else "blank"),flush=True)
        print("Save authority: server",flush=True)
        display.start_audio(rate)
        session.start()
        actors=Actors()
        world=None
        reported=False
        warned=False
        last_room=None
        period=1/fps
        target=time.perf_counter()
        frames=0
        state=None
        while display.poll() and not core.stop_requested:
            now=time.perf_counter()
            new_state=session.status()
            if new_state!=state:
                print("Connection:",new_state,flush=True)
                state=new_state
            paused=state!="Online"
            display.mute(paused)
            prefix=f"BN Online • Gregar (US) • {session.name} • Slot {slot}"
            if paused:
                # Hide stale overlay while the client is suspended.
                actors.clear()
                display.set_overlay([])
                if state!="Saving to server":
                    session.set_pose(None)
                display.set_status(prefix+" • "+state)
                display.present()
                target=time.perf_counter()
                time.sleep(0.04)
                continue
            core.frame()
            frames+=1
            world=read_world(core.read_ram)
            if not reported and core.ram_maps:
                print("Read-only work RAM mapped:",", ".join(f"0x{k:08X}" for k in core.ram_maps),flush=True)
                reported=True
            if not reported and not warned and frames>=120:
                print("WARNING: core has not exported work RAM descriptors. Presence hidden; saves still work.",flush=True)
                warned=True
            room=world.room if world else None
            if room!=last_room:
                print("Presence map:",f"{room[0]:02X}:{room[1]:02X}" if room else "hidden (outside map or fading)",flush=True)
                last_room=room
            session.set_pose(world.position() if world else None)
            markers=actors.frame(world,session.peer_snapshot())
            display.set_overlay(markers)
            stable=journal.observe(core.snapshot(),period)
            if stable is not None:
                session.queue_save(stable)
            receipt=session.last_receipt
            tag=f" • Saved to server (r{session.revision})" if receipt is not None and now-receipt<4 else ""
            if stable is not None:
                tag=" • "+session.status()
            if world and not tag:
                tag=f" • Nearby: {len(markers)}"
            display.set_status(prefix+tag)
            display.present()
            if frame_limit is not None and frames>=frame_limit:
                break
            target+=period
            lag=target-time.perf_counter()
            if lag>0:
                time.sleep(lag)
            elif lag < -period*3:
                target=time.perf_counter()
        session.set_pose(None)
        if journal.candidate is not None:
            print("WARNING: SRAM changed too recently. Previous server checkpoint retained. "
                  "Save in game and wait for the server receipt before closing.",flush=True)
        if not session.wait_pending(5):
            print("WARNING: checkpoint was not acknowledged. Server may have committed it; "
                  "reopen this slot to check its last revision. No local fallback was written.",flush=True)
        print(f"Closed: {frames} frames, {display.video_frames} video updates, "
              f"{display.sample_frames} audio frames, {session.ack_count} server checkpoints acknowledged.",flush=True)
        return frames,display.video_frames,display.sample_frames,session.ack_count
    finally:
        if core:
            core.close()
        if display:
            display.close()

def root_system():
    path=ROOT/"runtime"/"system"
    path.mkdir(parents=True,exist_ok=True)
    return path

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=8765,help="Phase 3 localhost port")
    args=parser.parse_args()
    if not 1<=args.port<=65535:
        parser.error("Invalid local server port.")
    if ctypes.sizeof(ctypes.c_void_p)!=8:
        parser.error("Use 64-bit Python.")
    if sys.platform!="win32":
        parser.error("This launcher package targets 64-bit Windows. Linux runs the automated core tests.")
    core=ROOT/"runtime"/"mgba_libretro.dll"
    sdl=ROOT/"runtime"/"SDL2.dll"
    if not (core.is_file() and sdl.is_file()):
        print("Please run Setup-Windows.cmd first, or put the two official DLLs in runtime/.")
        return 1
    selected=select(args.port,ROOT/"data"/"client-settings.json")
    if selected is None:
        return 0
    session=selected["session"]
    try:
        play(core,sdl,selected["rom"],session,selected["slot"],bindings=selected["bindings"])
        return 0
    finally:
        session.close()

if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("ERROR:",exc, file=sys.stderr)
        logging.exception("Client stopped")
        sys.exit(1)

