"""SDL2 video, sound, keyboard input. The core supplies the game frame; original presence markers are drawn above it."""
import ctypes as C
import ctypes.util
import os
import sys
import time
from controls import defaults, mapping
from marker import draw_marker
from retro import bind

P, U, I, V, S, UI16, UI8 = C.c_void_p, C.c_uint, C.c_int, None, C.c_char_p, C.c_uint16, C.c_uint8

class Rect(C.Structure):
    _fields_=[("x",I),("y",I),("w",I),("h",I)]

class AudioSpec(C.Structure):
    _fields_ = [("freq", I), ("format", UI16), ("channels", UI8),
                ("silence", UI8), ("samples", UI16), ("padding", UI16),
                ("size", U), ("callback", P), ("userdata", P)]

def pixel_format(t, layout, bits, size):
    return (1 << 28) | (t << 24) | (1 << 20) | (layout << 16) | (bits << 8) | size

FORMATS = {0: pixel_format(5,3,15,2), 1: pixel_format(6,6,24,4),
           2: pixel_format(5,5,16,2)}

class Display:
    def __init__(self, path=None, scale=4):
        self.lib = C.CDLL(str(path or ctypes.util.find_library("SDL2-2.0") or "libSDL2-2.0.so.0"))
        self.window = self.renderer = self.texture = None
        self.texture_format = None
        self.audio = 0
        self.rate = 0
        self.pressed = set()
        self.frame_ready = False
        self.title = ""
        self.paused = False
        self.sample_frames = 0
        self.video_frames = 0
        self.running = False
        self.overlay=[]
        self.pad=None
        self.pad_enabled=False
        self.last_pad_scan=0.0
        self.configure_controls(defaults())
        api = [
            ("SetMainReady", V, ()), ("Init", I, (U,)), ("Quit", V, ()),
            ("GetError", S, ()), ("GetVersion", V, (P,)),
            ("SetHint", I, (S,S)), ("CreateWindow", P, (S,I,I,I,I,U)),
            ("DestroyWindow", V, (P,)), ("GetWindowFlags", U, (P,)),
            ("SetWindowTitle", V, (P,S)), ("CreateRenderer", P, (P,I,U)),
            ("DestroyRenderer", V, (P,)), ("RenderSetLogicalSize", I, (P,I,I)),
            ("SetRenderDrawColor", I, (P,UI8,UI8,UI8,UI8)),
            ("RenderFillRect", I, (P,C.POINTER(Rect))),
            ("RenderClear", I, (P,)), ("RenderCopy", I, (P,P,P,P)),
            ("RenderPresent", V, (P,)), ("CreateTexture", P, (P,U,I,I,I)),
            ("DestroyTexture", V, (P,)), ("UpdateTexture", I, (P,P,P,I)),
            ("PollEvent", I, (P,)), ("GetKeyboardState", C.POINTER(UI8), (C.POINTER(I),)),
            ("InitSubSystem", I, (U,)), ("NumJoysticks", I, ()),
            ("IsGameController", I, (I,)), ("GameControllerOpen", P, (I,)),
            ("GameControllerClose", V, (P,)), ("GameControllerGetAttached", I, (P,)),
            ("GameControllerGetButton", UI8, (P,I)), ("GameControllerGetAxis", C.c_int16, (P,I)),
            ("OpenAudioDevice", U, (S,I,C.POINTER(AudioSpec),C.POINTER(AudioSpec),I)),
            ("CloseAudioDevice", V, (U,)), ("PauseAudioDevice", V, (U,I)),
            ("QueueAudio", I, (U,P,U)), ("GetQueuedAudioSize", U, (U,)),
            ("ClearQueuedAudio", V, (U,))
        ]
        for name, result, args in api:
            bind(self.lib, "SDL_" + name, result, *args)
        self.lib.SDL_SetMainReady()
        self.require(self.lib.SDL_Init(0x20 | 0x10) == 0, "SDL initialization")
        self.running = True
        self.pad_enabled=self.lib.SDL_InitSubSystem(0x2000)==0
        try:
            ver = (UI8 * 3)()
            self.lib.SDL_GetVersion(ver)
            print("SDL2", ".".join(map(str,ver)), flush=True)
            self.lib.SDL_SetHint(b"SDL_RENDER_SCALE_QUALITY", b"0")
            self.window = self.lib.SDL_CreateWindow(b"BN Online - Starting",
                0x2FFF0000,0x2FFF0000,240*scale,160*scale,0x24)
            self.require(self.window, "Window creation")
            self.renderer = self.lib.SDL_CreateRenderer(self.window,-1,2)
            if not self.renderer:
                self.renderer = self.lib.SDL_CreateRenderer(self.window,-1,1)
            self.require(self.renderer, "Renderer creation")
            self.require(self.lib.SDL_RenderSetLogicalSize(self.renderer,240,160)==0, "Logical size")
            self.lib.SDL_SetRenderDrawColor(self.renderer,0,0,0,255)
        except BaseException:
            self.close()
            raise

    def configure_controls(self,bindings):
        self.keys=mapping(bindings,"keyboard")
        self.pad_bindings=mapping(bindings,"controller")

    def pad_state(self):
        if not self.pad_enabled:
            return set()
        if self.pad and not self.lib.SDL_GameControllerGetAttached(self.pad):
            self.lib.SDL_GameControllerClose(self.pad)
            self.pad=None
        if not self.pad and time.monotonic()-self.last_pad_scan>.5:
            self.last_pad_scan=time.monotonic()
            for i in range(max(0,min(16,self.lib.SDL_NumJoysticks()))):
                if self.lib.SDL_IsGameController(i):
                    self.pad=self.lib.SDL_GameControllerOpen(i)
                    if self.pad:
                        print("Controller connected.",flush=True)
                        break
        if not self.pad:
            return set()
        pressed={i for i in range(15) if self.lib.SDL_GameControllerGetButton(self.pad,i)}
        x,y,lt,rt=(self.lib.SDL_GameControllerGetAxis(self.pad,i) for i in (0,1,4,5))
        for code,on in ((100,y<-16000),(101,y>16000),(102,x<-16000),(103,x>16000),
                        (104,lt>16000),(105,rt>16000)):
            if on:
                pressed.add(code)
        return pressed

    def set_overlay(self,markers):
        self.overlay=list(markers)

    def rect(self,x,y,w,h,color):
        r=Rect(x,y,w,h)
        self.lib.SDL_SetRenderDrawColor(self.renderer,*color,255)
        self.lib.SDL_RenderFillRect(self.renderer,C.byref(r))

    def require(self, ok, what):
        if not ok:
            raise RuntimeError(what + ": " + (self.lib.SDL_GetError() or b"unknown").decode(errors="replace"))

    def set_status(self, title):
        if title != self.title:
            self.lib.SDL_SetWindowTitle(self.window,title.encode("utf-8"))
            self.title = title

    def start_audio(self, rate):
        self.rate = rate
        desired = AudioSpec(rate, 0x8010 if sys.byteorder=="little" else 0x9010,
                            2,0,1024,0,0,None,None)
        got = AudioSpec()
        self.audio = self.lib.SDL_OpenAudioDevice(None,0,C.byref(desired),C.byref(got),0)
        if not self.audio:
            print("WARNING: audio unavailable:", self.lib.SDL_GetError().decode(errors="replace"), flush=True)
        else:
            self.lib.SDL_PauseAudioDevice(self.audio,0)

    def sound(self, data, frames):
        self.sample_frames += frames
        if self.audio and data and frames and not self.paused:
            # SDL converts the requested sample rate to the physical output device.
            # Bound queued audio if the output device falls behind.
            if self.lib.SDL_GetQueuedAudioSize(self.audio) > self.rate * 4 // 4:
                self.lib.SDL_ClearQueuedAudio(self.audio)
            self.require(self.lib.SDL_QueueAudio(self.audio,data,frames*4)==0,"Audio queue")

    def mute(self, value):
        if value != self.paused:
            self.paused = value
            if self.audio:
                self.lib.SDL_ClearQueuedAudio(self.audio)
                self.lib.SDL_PauseAudioDevice(self.audio,int(value))

    def video(self, addr, width, height, pitch, fmt):
        if (width,height)!=(240,160) or fmt not in FORMATS or pitch<width*(4 if fmt==1 else 2):
            raise RuntimeError("Unexpected video format from the core.")
        if self.texture_format != fmt:
            if self.texture:
                self.lib.SDL_DestroyTexture(self.texture)
            self.texture = self.lib.SDL_CreateTexture(self.renderer,FORMATS[fmt],1,width,height)
            self.require(self.texture, "Video texture")
            self.texture_format = fmt
        self.require(self.lib.SDL_UpdateTexture(self.texture,None,addr,pitch)==0,"Video upload")
        self.frame_ready = True
        self.video_frames += 1

    def present(self):
        self.lib.SDL_SetRenderDrawColor(self.renderer,0,0,0,255)
        self.lib.SDL_RenderClear(self.renderer)
        if self.frame_ready:
            self.lib.SDL_RenderCopy(self.renderer,self.texture,None,None)
        for marker in self.overlay:
            draw_marker(self.rect,*marker)
        self.lib.SDL_RenderPresent(self.renderer)

    def poll(self):
        # SDL_Event is 56 bytes in SDL2 on x64. Allocate aligned extra space.
        event = (C.c_uint64 * 16)()
        while self.lib.SDL_PollEvent(event):
            if C.cast(event,C.POINTER(U))[0] == 0x100:
                return False
        count=I()
        keys = self.lib.SDL_GetKeyboardState(C.byref(count))
        focused = bool(self.lib.SDL_GetWindowFlags(self.window) & 0x200)
        if focused and count.value>41 and keys[41]:  # Esc
            return False
        pad=self.pad_state()
        self.pressed = {key for key,scan in self.keys.items() if focused and scan<count.value and keys[scan]}
        if focused:
            self.pressed.update(key for key,code in self.pad_bindings.items() if code in pad)
        return True

    def close(self):
        if self.pad:
            self.lib.SDL_GameControllerClose(self.pad)
            self.pad=None
        if self.audio:
            self.lib.SDL_CloseAudioDevice(self.audio)
            self.audio=0
        if self.texture:
            self.lib.SDL_DestroyTexture(self.texture)
            self.texture=None
        if self.renderer:
            self.lib.SDL_DestroyRenderer(self.renderer)
            self.renderer=None
        if self.window:
            self.lib.SDL_DestroyWindow(self.window)
            self.window=None
        if self.running:
            self.lib.SDL_Quit()
            self.running=False

