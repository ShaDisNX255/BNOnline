"""SDL2 video, sound, keyboard input. The core supplies the game frame; original multiplayer avatars are drawn above it."""
import ctypes as C
import ctypes.util
import os
import sys
import struct
import time
from controls import defaults, mapping
from marker import draw_marker
from chat_font import W as CHAT_W, H as CHAT_H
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

CONTROLLER_API = [
            ("NumJoysticks", I, ()),
            ("IsGameController", I, (I,)), ("GameControllerOpen", P, (I,)),
            ("GameControllerClose", V, (P,)), ("GameControllerGetAttached", I, (P,)),
            ("GameControllerGetButton", UI8, (P,I)), ("GameControllerGetAxis", C.c_int16, (P,I)),
]

class ControllerInput:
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

class ControllerCapture(ControllerInput):
    """Poll SDL controllers while the native launcher is open."""
    def __init__(self,path):
        self.lib=C.CDLL(str(path))
        self.pad=None
        self.pad_enabled=False
        self.last_pad_scan=0.0
        for name,result,args in CONTROLLER_API + [
            ("SetMainReady",V,()), ("Init",I,(U,)), ("Quit",V,()),
            ("GetError",S,()), ("SetHint",I,(S,S)),
            ("PollEvent",I,(P,)), ("GameControllerUpdate",V,())
        ]:
            bind(self.lib,"SDL_"+name,result,*args)
        self.lib.SDL_SetMainReady()
        self.lib.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS",b"1")
        if self.lib.SDL_Init(0x2000)!=0:
            error=(self.lib.SDL_GetError() or b"unknown").decode(errors="replace")
            self.lib.SDL_Quit()
            raise RuntimeError("Controller initialization: "+error)
        self.pad_enabled=True

    def poll(self):
        event=(C.c_uint64*16)()
        while self.lib.SDL_PollEvent(event):
            pass
        self.lib.SDL_GameControllerUpdate()
        return self.pad_state()

    def close(self):
        if self.pad:
            self.lib.SDL_GameControllerClose(self.pad)
            self.pad=None
        if self.pad_enabled:
            self.lib.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS",b"0")
            self.lib.SDL_Quit()
            self.pad_enabled=False

class Display(ControllerInput):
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
        self.chat=None
        self.players=None
        self.player_texture=None
        self.chat_texture=None
        self.chat_text_active=False
        self.chat_escape=False
        self.chat_guard=False
        self.chat_select_guard=False
        self.chat_prev_keys=set()
        self.chat_prev_pad=set()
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
            ("SetTextureBlendMode", I, (P,I)),
            ("StartTextInput", V, ()), ("StopTextInput", V, ()),
            ("GetClipboardText", P, ()), ("free", V, (P,)),
            ("PollEvent", I, (P,)), ("GetKeyboardState", C.POINTER(UI8), (C.POINTER(I),)),
            ("InitSubSystem", I, (U,)),
            ("OpenAudioDevice", U, (S,I,C.POINTER(AudioSpec),C.POINTER(AudioSpec),I)),
            ("CloseAudioDevice", V, (U,)), ("PauseAudioDevice", V, (U,I)),
            ("QueueAudio", I, (U,P,U)), ("GetQueuedAudioSize", U, (U,)),
            ("ClearQueuedAudio", V, (U,))
        ]
        for name, result, args in api + CONTROLLER_API:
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
            self.lib.SDL_StopTextInput()
            self.lib.SDL_SetRenderDrawColor(self.renderer,0,0,0,255)
        except BaseException:
            self.close()
            raise

    def configure_controls(self,bindings):
        self.keys=mapping(bindings,"keyboard")
        self.pad_bindings=mapping(bindings,"controller")

    def set_chat(self,chat):
        self.chat=chat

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
        if self.chat and self.chat.available:
            pixels=self.chat.frame()
            if pixels is not None:
                if not self.chat_texture:
                    # SDL_PIXELFORMAT_RGBA32 is ABGR8888 on little endian, RGBA8888 otherwise.
                    fmt=0x16762004 if sys.byteorder=="little" else 0x16462004
                    self.chat_texture=self.lib.SDL_CreateTexture(
                        self.renderer,fmt,1,CHAT_W,CHAT_H)
                    self.require(self.chat_texture,"Chat texture")
                    self.require(self.lib.SDL_SetTextureBlendMode(self.chat_texture,1)==0,
                                 "Chat alpha blending")
                buffer=C.create_string_buffer(pixels)
                self.require(self.lib.SDL_UpdateTexture(self.chat_texture,None,buffer,CHAT_W*4)==0,
                             "Chat upload")
            if self.chat_texture:
                self.lib.SDL_RenderCopy(self.renderer,self.chat_texture,None,None)
        if self.players and self.players.visible and not (self.chat and self.chat.opened):
            pixels=self.players.frame()
            if pixels is not None:
                if not self.player_texture:
                    fmt=0x16762004 if sys.byteorder=="little" else 0x16462004
                    self.player_texture=self.lib.SDL_CreateTexture(self.renderer,fmt,1,CHAT_W,CHAT_H)
                    self.require(self.player_texture,"Player overlay texture")
                    self.require(self.lib.SDL_SetTextureBlendMode(self.player_texture,1)==0,
                                 "Player overlay blending")
                buffer=C.create_string_buffer(pixels)
                self.require(self.lib.SDL_UpdateTexture(self.player_texture,None,buffer,CHAT_W*4)==0,
                             "Player overlay upload")
            if self.player_texture:
                self.lib.SDL_RenderCopy(self.renderer,self.player_texture,None,None)
        self.lib.SDL_RenderPresent(self.renderer)

    def player_event(self,event,kind):
        players=self.players
        if not players or not players.available or (self.chat and self.chat.opened):
            return False
        if kind==0x401:
            button=bytes(event)[16]
            x,y=struct.unpack_from("=ii",event,20)
            consumed=(players.right_click(x,y) if button==3 else
                      players.click(x*2,y*2,self.chat) if button==1 else False)
            if consumed:
                self.chat_guard=True
            return consumed
        if kind==0x403 and players.trade.active:
            y,direction=struct.unpack_from("=iI",event,20)
            players.trade.scroll_by((-y if direction==1 else y)*3)
            return True
        if kind==0x300 and players.opened:
            scan=struct.unpack_from("=i",event,16)[0]
            if scan==41:
                players.dismiss()
                self.chat_escape=True
                self.chat_guard=True
                return True
            if players.trade.active:
                players.trade.key(scan)
                return True
        return False

    def chat_event(self,event,kind):
        chat=self.chat
        if not chat or not chat.available:
            return
        if kind==0x401:  # SDL_MOUSEBUTTONDOWN: already scaled by RenderSetLogicalSize
            button=bytes(event)[16]
            if button==1 or (button==3 and chat.opened):
                x,y=struct.unpack_from("=ii",event,20)
                before=chat.opened
                chat.click(x*2,y*2,button)
                if before or chat.opened:
                    self.chat_guard=True
        elif kind==0x403 and chat.opened:  # SDL_MOUSEWHEEL
            y,direction=struct.unpack_from("=iI",event,20)
            chat.scroll_by((-y if direction==1 else y)*3)
        elif kind==0x300 and chat.opened:  # SDL_KEYDOWN
            scan=struct.unpack_from("=i",event,16)[0]
            mod=struct.unpack_from("=H",event,24)[0]
            ctrl=bool(mod&0xC0)
            if scan==41:  # Escape belongs to chat until released.
                chat.close_panel()
                self.chat_escape=True
                self.chat_guard=True
            elif ctrl and scan==25 and chat.editing:
                ptr=self.lib.SDL_GetClipboardText()
                if ptr:
                    try:
                        chat.insert(C.string_at(ptr).decode("utf-8",errors="replace"))
                    finally:
                        self.lib.SDL_free(ptr)
            else:
                chat.key(scan,ctrl)
        elif kind in (0x302,0x303) and chat.editing:  # SDL_TEXTEDITING / SDL_TEXTINPUT
            text=bytes(event)[12:44].split(b"\0",1)[0].decode("utf-8",errors="replace")
            if kind==0x303:
                chat.insert(text)
            else:
                chat.compose(text)

    def poll(self):
        # SDL_Event is 56 bytes in SDL2 on x64. Allocate aligned extra space.
        event=(C.c_uint64*16)()
        was_open=bool(self.chat and self.chat.opened)
        while self.lib.SDL_PollEvent(event):
            kind=C.cast(event,C.POINTER(U))[0]
            if kind==0x100:
                return False
            if not self.player_event(event,kind):
                self.chat_event(event,kind)
        count=I()
        keys=self.lib.SDL_GetKeyboardState(C.byref(count))
        focused=bool(self.lib.SDL_GetWindowFlags(self.window)&0x200)
        esc=bool(focused and count.value>41 and keys[41])
        if esc and self.chat and self.chat.opened:
            self.chat.close_panel()
            self.chat_escape=True
            self.chat_guard=True
        if esc and not self.chat_escape:
            return False
        if not esc:
            self.chat_escape=False
        pad=self.pad_state()
        logical_keys={key for key,scan in self.keys.items() if focused and scan<count.value and keys[scan]}
        logical_pad={key for key,code in self.pad_bindings.items() if focused and code in pad}
        raw=logical_keys|logical_pad
        if self.players and self.players.trade.active:
            self.players.trade.pad_action(logical_pad-self.chat_prev_pad)
        if self.chat and self.chat.available and not (self.players and self.players.opened):
            key_select=2 in logical_keys and 2 not in self.chat_prev_keys
            pad_select=2 in logical_pad and 2 not in self.chat_prev_pad
            # A mapped keyboard SELECT may also be a letter or Backspace.
            # While editing it must remain a text key; a pad SELECT always toggles.
            if self.chat.opened==was_open:
                if pad_select or (key_select and not self.chat.editing):
                    self.chat.toggle()
                elif self.chat.opened:
                    self.chat.pad_action(logical_pad-self.chat_prev_pad)
            if 2 in raw:
                self.chat_select_guard=True
        if 2 not in raw:
            self.chat_select_guard=False
        self.chat_prev_keys=logical_keys
        self.chat_prev_pad=logical_pad
        opened=bool((self.chat and self.chat.opened) or (self.players and self.players.opened))
        if was_open or opened:
            self.chat_guard=True
        if self.chat_guard:
            self.pressed=set()
            if not raw and not opened:
                self.chat_guard=False
        else:
            self.pressed=raw-{2} if self.chat_select_guard else raw
        text_active=bool(focused and self.chat and self.chat.editing)
        if text_active!=self.chat_text_active:
            if text_active:
                self.lib.SDL_StartTextInput()
            else:
                self.lib.SDL_StopTextInput()
            self.chat_text_active=text_active
        return True

    def close(self):
        if self.player_texture:
            self.lib.SDL_DestroyTexture(self.player_texture)
            self.player_texture=None
        if self.chat_text_active:
            self.lib.SDL_StopTextInput()
            self.chat_text_active=False
        if self.chat_texture:
            self.lib.SDL_DestroyTexture(self.chat_texture)
            self.chat_texture=None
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

