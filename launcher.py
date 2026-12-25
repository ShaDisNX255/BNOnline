"""Small native launcher and persistent control settings."""
import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

from controls import BUTTONS, OPTIONS, defaults, validate, key_label
from display import ControllerCapture
from preferences import Preferences
from saves import load_rom
from session import Session

def controls_dialog(parent,prefs,sdl_path):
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
    active=None
    controller=None
    last_pad=set()
    timer=None
    hint=tk.StringVar(value="Click a binding to change it.")

    def cancel_capture():
        nonlocal active
        active=None
        hint.set("Click a binding to change it.")

    def assign(label):
        if active is None:
            return
        device,name=active
        # Swap bindings when the selected input is already in use.
        before=entries[device][name].get()
        if label!="Unbound":
            for other,var in entries[device].items():
                if other!=name and var.get()==label:
                    var.set(before)
                    break
        entries[device][name].set(label)
        cancel_capture()

    def capture(device,name):
        nonlocal active,controller,last_pad
        cancel_capture()
        if device=="controller":
            try:
                if controller is None:
                    controller=ControllerCapture(sdl_path)
                last_pad=controller.poll()
            except (OSError,RuntimeError) as exc:
                messagebox.showerror("Controller",str(exc),parent=dialog)
                return
        active=(device,name)
        hint.set(f"Press a {'key' if device=='keyboard' else 'gamepad button or direction'} for {name}. Esc cancels.")
        panel.focus_set()

    def keyboard(event):
        if active is None:
            return
        if event.keysym=="Escape":
            cancel_capture()
        elif active[0]=="keyboard":
            label=key_label(event.keysym)
            if label is not None:
                assign(label)
        return "break"

    def poll_pad():
        nonlocal timer,last_pad
        if active is not None and active[0]=="controller" and controller is not None:
            current=controller.poll()
            choices={code:label for label,code in OPTIONS["controller"].items() if code is not None}
            pressed=(current-last_pad)&choices.keys()
            last_pad=current
            if len(pressed)==1:
                assign(choices[next(iter(pressed))])
        timer=dialog.after(25,poll_pad)

    def close():
        if timer is not None:
            dialog.after_cancel(timer)
        if controller is not None:
            controller.close()
        dialog.destroy()

    dialog.bind("<KeyPress>",keyboard)
    dialog.protocol("WM_DELETE_WINDOW",close)
    for row,(name,_) in enumerate(BUTTONS,1):
        ttk.Label(panel,text=name).grid(row=row,column=0,sticky="w",pady=4)
        for col,device in enumerate(OPTIONS,1):
            var=tk.StringVar(value=prefs.bindings[device][name])
            entries[device][name]=var
            ttk.Button(panel,textvariable=var,width=18,
                       command=lambda d=device,n=name:capture(d,n)).grid(
                           row=row,column=col,sticky="ew",padx=(8,0),pady=3)
    ttk.Label(panel,textvariable=hint,wraplength=350).grid(
        row=11,column=0,columnspan=2,sticky="w",pady=(8,12))
    ttk.Button(panel,text="Unbind",command=lambda:assign("Unbound")).grid(
        row=11,column=2,sticky="e")
    timer=dialog.after(25,poll_pad)
    buttons=ttk.Frame(panel)
    buttons.grid(row=12,column=0,columnspan=3,sticky="ew")
    def reset():
        cancel_capture()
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
        close()
    ttk.Button(buttons,text="Defaults",command=reset).pack(side="left")
    ttk.Button(buttons,text="Save",command=save).pack(side="right")
    ttk.Button(buttons,text="Cancel",command=close).pack(side="right",padx=6)
    parent.wait_window(dialog)

def character_dialog(parent,ses,preferred):
    dialog=tk.Toplevel(parent)
    dialog.title("Select character")
    dialog.resizable(False,False)
    dialog.transient(parent)
    dialog.grab_set()
    panel=ttk.Frame(dialog,padding=18)
    panel.grid()
    selected=tk.IntVar(value=preferred)
    result=[]
    ttk.Label(panel,text="Choose your character",font=("Segoe UI",14,"bold")).pack(anchor="w",pady=(0,12))
    for item in ses.slots:
        name=item["character_name"] or ("Unnamed character" if item["revision"] else "Create character")
        status=f"Save revision {item['revision']}" if item["revision"] else "New game"
        ttk.Radiobutton(panel,text=f"Slot {item['slot']} — {name} ({status})",
                        value=item["slot"],variable=selected).pack(anchor="w",pady=5)
    def enter():
        slot=selected.get()
        item=next(item for item in ses.slots if item["slot"]==slot)
        if item["character_name"] is None:
            name=simpledialog.askstring("Character name",
                "Choose a unique public name (3–24 letters, digits or underscores).",parent=dialog)
            if name is None:
                return
            try:
                ses.name_character(slot,name.strip())
            except Exception as exc:
                messagebox.showerror("Character name",str(exc),parent=dialog)
                return
        result.append(slot)
        dialog.destroy()
    buttons=ttk.Frame(panel)
    buttons.pack(fill="x",pady=(16,0))
    ttk.Button(buttons,text="Play",command=enter).pack(side="right")
    ttk.Button(buttons,text="Cancel",command=dialog.destroy).pack(side="right",padx=8)
    parent.wait_window(dialog)
    return result[0] if result else None

def select(port,settings,sdl_path):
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
    ttk.Label(header,text="Gregar (US)  •  BNOnline beta",font=("Segoe UI",10)).pack(anchor="w")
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
    ttk.Label(panel,text="Choose your character after signing in.").grid(
        row=5,column=0,columnspan=2,sticky="w",pady=10)
    ttk.Button(panel,text="Controls…",command=lambda:controls_dialog(root,prefs,sdl_path)).grid(
        row=5,column=2,sticky="ew",padx=(8,0))
    ttk.Separator(panel).grid(row=6,columnspan=3,sticky="ew",pady=(10,8))
    msg=tk.StringVar(value=message)
    ttk.Label(panel,textvariable=msg,wraplength=445).grid(row=7,columnspan=3,sticky="w",pady=(0,8))
    buttons=ttk.Frame(panel)
    buttons.grid(row=8,columnspan=3,sticky="e")
    ttk.Button(buttons,text="Cancel",command=root.destroy).pack(side="right",padx=(8,0))
    def play(event=None,register=False):
        if register:
            confirmation=simpledialog.askstring("Create account","Confirm your password:",show="*",parent=root)
            if confirmation is None:
                return
            if confirmation!=pw.get():
                messagebox.showerror("Create account","Passwords do not match.",parent=root)
                return
        try:
            data=load_rom(rom.get())
        except (OSError,ValueError) as exc:
            messagebox.showerror("ROM file",str(exc),parent=root)
            return
        msg.set("Connecting to BNOnline…")
        root.update_idletasks()
        try:
            ses=Session(port,user.get().strip(),pw.get(),register=register)
        except Exception as exc:
            pw.set("")
            msg.set("Verify your account and server connection.")
            messagebox.showerror("Create account" if register else "Sign in",str(exc),parent=root)
            return
        try:
            chosen=character_dialog(root,ses,slot.get())
        except Exception as exc:
            ses.close()
            messagebox.showerror("Characters",str(exc),parent=root)
            return
        if chosen is None:
            ses.close()
            msg.set("Sign in when ready to choose a character.")
            return
        slot.set(chosen)
        try:
            prefs.remember(ses.name,pw.get(),rom.get(),slot.get(),remember.get())
        except (OSError,ValueError) as exc:
            # A settings failure cannot prevent a valid authenticated session.
            messagebox.showwarning("Settings","Could not save local preferences. "+str(exc),parent=root)
        result.update(rom=data,session=ses,slot=slot.get(),bindings=prefs.bindings)
        pw.set("")
        root.destroy()
    ttk.Button(buttons,text="Sign in",command=play).pack(side="right")
    ttk.Button(buttons,text="Create account",command=lambda:play(register=True)).pack(side="right",padx=8)
    root.bind("<Return>",play)
    if saved and rom.get():
        root.after(100,lambda: fields["Password"].focus_set())
    else:
        fields["Account" if not user.get() else "Password"].focus_set()
    root.mainloop()
    return result or None
