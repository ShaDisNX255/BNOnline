"""Local preferences. Passwords are opt-in and encrypted by Windows DPAPI."""
import base64
import ctypes as C
import json
import os
from pathlib import Path
import tempfile

from controls import defaults,validate

class Blob(C.Structure):
    _fields_=[("size",C.c_uint32),("data",C.POINTER(C.c_ubyte))]

def dpapi(value, encrypt):
    if os.name!="nt":
        raise OSError("Remembered passwords require Windows DPAPI.")
    if not isinstance(value,bytes) or not 0<len(value)<=8192:
        raise ValueError("Invalid credential size.")
    raw=(C.c_ubyte*len(value)).from_buffer_copy(value)
    source=Blob(len(value),raw)
    output=Blob()
    crypt=C.WinDLL("crypt32",use_last_error=True)
    kernel=C.WinDLL("kernel32",use_last_error=True)
    protect=crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    # Both signatures have seven arguments; description is input for Protect and
    # optional output for Unprotect. No prompts or machine-wide protection.
    protect.argtypes=[C.POINTER(Blob),C.c_void_p,C.POINTER(Blob),C.c_void_p,
                      C.c_void_p,C.c_uint32,C.POINTER(Blob)]
    protect.restype=C.c_int
    kernel.LocalFree.argtypes=[C.c_void_p]
    kernel.LocalFree.restype=C.c_void_p
    try:
        if not protect(C.byref(source),None,None,None,None,1,C.byref(output)):
            raise C.WinError(C.get_last_error())
        if not 0<output.size<=8192 or not output.data:
            raise OSError("Invalid encrypted credential.")
        return C.string_at(output.data,output.size)
    finally:
        C.memset(raw,0,len(value))
        if output.data:
            if output.size<=8192:
                C.memset(output.data,0,output.size)
            kernel.LocalFree(C.cast(output.data,C.c_void_p))

def seal(password):
    return base64.b64encode(dpapi(password.encode("utf-8"),True)).decode("ascii")

def unseal(cipher):
    return dpapi(base64.b64decode(cipher,validate=True),False).decode("utf-8")

class Preferences:
    def __init__(self,path):
        self.path=Path(path)
        self.user=""
        self.rom=""
        self.slot=1
        self.password_blob=""
        self.bindings=defaults()
        self.warning=""
        try:
            if self.path.is_file():
                if self.path.stat().st_size>65536:
                    raise ValueError("Settings too large.")
                obj=json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(obj,dict):
                    raise ValueError("Invalid preferences.")
                self.user=obj.get("user","") if isinstance(obj.get("user",""),str) else ""
                self.rom=obj.get("rom","") if isinstance(obj.get("rom",""),str) else ""
                self.slot=obj.get("slot",1) if type(obj.get("slot")) is int and obj["slot"] in (1,2,3) else 1
                blob=obj.get("password_dpapi","")
                self.password_blob=blob if isinstance(blob,str) and len(blob)<=12000 else ""
                self.bindings=validate(obj.get("bindings",defaults()))
        except (OSError,ValueError,TypeError):
            self.warning="Some saved settings could not be read; defaults are available."

    def password(self):
        return unseal(self.password_blob) if self.password_blob else ""

    def write(self):
        data=dict(user=self.user,rom=self.rom,slot=self.slot,bindings=validate(self.bindings),
                  password_dpapi=self.password_blob)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(prefix="settings-",dir=self.path.parent)
        try:
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                json.dump(data,f,indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def remember(self,user,password,rom,slot,enabled):
        self.user=user
        self.rom=rom
        self.slot=slot
        self.password_blob=seal(password) if enabled else ""
        self.write()

    def forget(self):
        self.password_blob=""
        self.user=""
        self.write()
