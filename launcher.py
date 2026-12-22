"""Small native launcher and persistent control settings."""
import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from controls import BUTTONS, OPTIONS, defaults, validate
from preferences import Preferences
from saves import load_rom
from session import Session

def controls_dialog(parent,prefs):
    dialog=tk.Toplevel(parent)
    dialog.title("Controls")
    dialog.resizable(False,False)
    dialog.transient(parent)
    dialog.grab_set()
    panel=ttk.Frame(dialog,padding=16)
    panel.grid()
    ttk.Label(panel,text="Button",font=("Segoe UI",10,"bold")).grid(row=0,column=0,sticky="w")
    ttk.Label(panel,text="Keyboard",font=("Segoe UI",10,"bold")).grid(row=0,column=1,sticky="w",padx=8)
    ttk.Label(panel,text="Gamepad",font=("Segoe UI",10,"bold")).grid(row=0,column=2,sticky="w")
    entries={d:{} for d in OPTIONS}
    for row,(name,_) in enumerate(BUTTONS,1):
        ttk.Label(panel,text=name).grid(row=row,column=0,sticky="w",pady=4)
        for col,(device,options) in enumerate(OPTIONS.items(),1):
            var=tk.StringVar(value=prefs.bindings[device][name])
            entries[device][name]=var
            ttk.Combobox(panel,textvariable=var,values=list(options),state="readonly",
                         width=18).grid(row=row,column=col,sticky="ew",padx=(8,0),pady=3)
    ttk.Label(panel,text="Esc closes the game. Gamepad input works when the game window has focus.",
              wraplength=350).grid(row=11,columnspan=3,sticky="w",pady=(8,12))
    buttons=ttk.Frame(panel)
    buttons.grid(row=12,column=0,columnspan=3,sticky="ew")
    def reset():
        for device,values in defaults().items():
            for name,value in values.items():
                entries[device][name].set(value)
    def save():
        try:
            selected=validate({device:{name:v.get() for name,v in items.items()} for device,items in entries.items()})
            old=prefs.bindings
            prefs.bindings=selected
            try:
                prefs.write()
            except OSError:
                prefs.bindings=old
                raise
        except (OSError,ValueError) as exc:
            messagebox.showerror("Controls",str(exc),parent=dialog)
            return
        dialog.destroy()
    ttk.Button(buttons,text="Defaults",command=reset).pack(side="left")
    ttk.Button(buttons,text="Save",command=save).pack(side="right")
    ttk.Button(buttons,text="Cancel",command=dialog.destroy).pack(side="right",padx=6)
    parent.wait_window(dialog)

def select(port,settings):
    prefs=Preferences(settings)
    root=tk.Tk()
    root.title("BN Online")
    root.resizable(False,False)
    if os.name=="nt" and "vista" in ttk.Style().theme_names():
        ttk.Style().theme_use("vista")
    result={}
    panel=ttk.Frame(root,padding=22)
    panel.grid(sticky="nsew")
    user=tk.StringVar(value=prefs.user)
    rom=tk.StringVar(value=prefs.rom)
    slot=tk.IntVar(value=prefs.slot)
    message=prefs.warning
    try:
        saved=prefs.password()
    except (OSError,ValueError):
        saved=""
        message="Saved password could not be opened. Please enter your password again."
    pw=tk.StringVar(value=saved)
    remember=tk.BooleanVar(value=bool(saved) and os.name=="nt")
    header=ttk.Frame(panel)
    header.grid(row=0,column=0,columnspan=3,sticky="ew",pady=(0,18))
    ttk.Label(header,text="BN Online",font=("Segoe UI",19,"bold")).pack(anchor="w")
    ttk.Label(header,text="Gregar (US)  •  Local multiplayer test",font=("Segoe UI",10)).pack(anchor="w")
    fields={}
    for row,label,var in [(1,"Account",user),(2,"Password",pw),(4,"ROM file",rom)]:
        ttk.Label(panel,text=label).grid(row=row,column=0,sticky="w",padx=(0,12),pady=5)
        field=ttk.Entry(panel,textvariable=var,width=38,show="*" if row==2 else "")
        field.grid(row=row,column=1,sticky="ew",pady=5)
        fields[label]=field
    def toggle():
        if not remember.get() and prefs.password_blob:
            prefs.password_blob=""
            try:
                prefs.write()
            except OSError as exc:
                messagebox.showerror("Settings",str(exc),parent=root)
    remember_check=ttk.Checkbutton(panel,text="Remember password on this PC",variable=remember,command=toggle)
    remember_check.grid(row=3,column=1,sticky="w",pady=(0,7))
    if os.name!="nt":
        remember_check.state(["disabled"])
    def forget():
        try:
            prefs.forget()
            user.set("")
            pw.set("")
            remember.set(False)
            fields["Account"].focus_set()
        except OSError as exc:
            messagebox.showerror("Settings",str(exc),parent=root)
    ttk.Button(panel,text="Forget login",command=forget).grid(row=3,column=2,sticky="w",padx=(8,0))
    def choose():
        filename=filedialog.askopenfilename(parent=root,title="Select your own verified Gregar ROM",
                                            filetypes=[("Game Boy Advance","*.gba")])
        if filename:
            rom.set(filename)
    ttk.Button(panel,text="Browse…",command=choose).grid(row=4,column=2,padx=(8,0))
    ttk.Label(panel,text="Save slot").grid(row=5,column=0,sticky="w",pady=10)
    slots=ttk.Frame(panel)
    slots.grid(row=5,column=1,sticky="w")
    for value in (1,2,3):
        ttk.Radiobutton(slots,text=str(value),variable=slot,value=value).pack(side="left",padx=(0,20))
    ttk.Button(panel,text="Controls…",command=lambda:controls_dialog(root,prefs)).grid(row=5,column=2,sticky="ew",padx=(8,0))
    ttk.Separator(panel).grid(row=6,columnspan=3,sticky="ew",pady=(10,8))
    msg=tk.StringVar(value=message)
    ttk.Label(panel,textvariable=msg,wraplength=445).grid(row=7,columnspan=3,sticky="w",pady=(0,8))
    buttons=ttk.Frame(panel)
    buttons.grid(row=8,columnspan=3,sticky="e")
    ttk.Button(buttons,text="Cancel",command=root.destroy).pack(side="right",padx=(8,0))
    def play(event=None):
        try:
            data=load_rom(rom.get())
        except (OSError,ValueError) as exc:
            messagebox.showerror("ROM file",str(exc),parent=root)
            return
        msg.set("Connecting to the Phase 3 server…")
        root.update_idletasks()
        try:
            ses=Session(port,user.get().strip(),pw.get())
        except Exception as exc:
            pw.set("")
            msg.set("Verify your account and that the Phase 3 server is running.")
            messagebox.showerror("Sign in",str(exc),parent=root)
            return
        try:
            prefs.remember(ses.name,pw.get(),rom.get(),slot.get(),remember.get())
        except (OSError,ValueError) as exc:
            # A settings failure cannot prevent a valid authenticated session.
            messagebox.showwarning("Settings","Could not save local preferences. "+str(exc),parent=root)
        result.update(rom=data,session=ses,slot=slot.get(),bindings=prefs.bindings)
        pw.set("")
        root.destroy()
    ttk.Button(buttons,text="Play",command=play).pack(side="right")
    root.bind("<Return>",play)
    if saved and rom.get():
        root.after(100,lambda: fields["Password"].focus_set())
    else:
        fields["Account" if not user.get() else "Password"].focus_set()
    root.mainloop()
    return result or None
