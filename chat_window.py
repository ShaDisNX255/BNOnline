"""Player chat companion window; Tk on the game thread, HTTP on a worker."""
import http.client
import queue
import secrets
import threading
import time
import tkinter as tk
from tkinter import ttk, simpledialog

def clock(value):
    return time.strftime("%H:%M:%S",time.localtime(value))

class ChatWindow:
    def __init__(self,session):
        self.session=session
        self.stop=threading.Event()
        self.outgoing=queue.Queue(maxsize=16)
        self.events=queue.Queue()
        self.last_pump=0.0
        self.records={}
        self.root=tk.Tk()
        self.root.title("BN Online Chat — "+session.character_name)
        self.root.geometry("760x390")
        self.root.minsize(570,300)
        self.root.protocol("WM_DELETE_WINDOW",self.root.iconify)
        panel=ttk.Frame(self.root,padding=10)
        panel.pack(fill="both",expand=True)
        ttk.Label(panel,text="Global / Private chat",font=("Segoe UI",12,"bold")).pack(anchor="w")
        ttk.Label(panel,text="Global and private messages are logged and may be reviewed by moderators.",
                  wraplength=700).pack(anchor="w",pady=(2,6))
        box=ttk.Frame(panel)
        box.pack(fill="both",expand=True)
        columns=("time","channel","sender","recipient","text")
        self.tree=ttk.Treeview(box,columns=columns,show="headings",selectmode="browse")
        scrollbar=ttk.Scrollbar(box,orient="vertical",command=self.tree.yview)
        horizontal=ttk.Scrollbar(box,orient="horizontal",command=self.tree.xview)
        self.tree.configure(yscrollcommand=scrollbar.set,xscrollcommand=horizontal.set)
        self.tree.grid(row=0,column=0,sticky="nsew")
        scrollbar.grid(row=0,column=1,sticky="ns")
        horizontal.grid(row=1,column=0,sticky="ew")
        box.rowconfigure(0,weight=1)
        box.columnconfigure(0,weight=1)
        for col,title,width in zip(columns,("Time","Channel","From","To","Message"),(75,72,105,105,360)):
            self.tree.heading(col,text=title)
            self.tree.column(col,width=width,minwidth=width,stretch=col=="text")
        compose=ttk.Frame(panel)
        compose.pack(fill="x",pady=(8,0))
        ttk.Label(compose,text="To (blank = global)").pack(side="left")
        self.recipient=tk.StringVar()
        self.to=ttk.Combobox(compose,textvariable=self.recipient,width=19)
        self.to.pack(side="left",padx=5)
        ttk.Button(compose,text="Global",command=lambda:self.recipient.set("")).pack(side="left")
        ttk.Button(compose,text="Report selected",command=self.report).pack(side="right")
        row=ttk.Frame(panel)
        row.pack(fill="x",pady=(5,0))
        self.message=tk.StringVar()
        entry=ttk.Entry(row,textvariable=self.message)
        entry.pack(side="left",fill="x",expand=True)
        entry.bind("<Return>",self.send)
        ttk.Button(row,text="Send",command=self.send).pack(side="left",padx=(5,0))
        blocks=ttk.Frame(panel)
        blocks.pack(fill="x",pady=(5,0))
        ttk.Label(blocks,text="Block / unblock character").pack(side="left")
        self.block_name=tk.StringVar()
        self.block_picker=ttk.Combobox(blocks,textvariable=self.block_name,width=18)
        self.block_picker.pack(side="left",padx=5)
        ttk.Button(blocks,text="Block",command=lambda:self.block(True)).pack(side="left")
        ttk.Button(blocks,text="Unblock",command=lambda:self.block(False)).pack(side="left",padx=4)
        ttk.Button(blocks,text="Use selected player",command=self.pick_player).pack(side="left")
        self.status=tk.StringVar(value="Connecting to chat…")
        self.mute=tk.StringVar(value="")
        ttk.Label(panel,textvariable=self.mute,foreground="#ad322a",wraplength=690).pack(anchor="w")
        ttk.Label(panel,textvariable=self.status,wraplength=690).pack(anchor="w")
        self.worker=threading.Thread(target=self.watch,daemon=True)
        self.worker.start()

    def submit(self,endpoint,**body):
        try:
            self.outgoing.put_nowait((endpoint,body))
            self.status.set("Sending…")
            return True
        except queue.Full:
            self.status.set("Please wait; chat requests are queued.")
            return False

    def send(self,event=None):
        text=self.message.get().strip()
        if text and self.submit("send",recipient=self.recipient.get().strip(),text=text,
                                request_id=secrets.token_hex(16)):
            self.message.set("")
        return "break"

    def selected(self):
        selection=self.tree.selection()
        return self.records.get(selection[0]) if selection else None

    def pick_player(self):
        row=self.selected()
        if row:
            self.block_name.set(row["recipient"] if row["sender"]==self.session.character_name
                                and row["recipient"] else row["sender"])

    def block(self,enabled):
        value=self.block_name.get().strip()
        if value:
            self.submit("block",character=value,enabled=enabled)

    def report(self):
        row=self.selected()
        if not row or row["sender"]==self.session.character_name:
            self.status.set("Select another player's message.")
            return
        reason=simpledialog.askstring("Report message","Why are you reporting this message?",
                                      parent=self.root)
        if reason and reason.strip():
            self.submit("report",message=row["id"],reason=reason.strip())

    def request(self,endpoint,body):
        return self.session.request("chat/"+endpoint,dict(slot=self.session.slot,
                                    lease=self.session.lease,**body))

    def watch(self):
        after=after_notice=None
        next_poll=0.0
        was_error=False
        while not self.stop.is_set():
            if self.session.status().startswith("Session ended"):
                self.events.put(("status","Chat session ended. Close and sign in again."))
                return
            try:
                if time.monotonic()>=next_poll:
                    result=self.request("poll",dict(after=after,after_notice=after_notice))
                    after=result["cursor"]
                    after_notice=result["notice_cursor"]
                    self.events.put(("poll",result))
                    if was_error:
                        self.events.put(("status","Chat connected."))
                        was_error=False
                    next_poll=time.monotonic()+1
                try:
                    endpoint,body=self.outgoing.get(timeout=.1)
                except queue.Empty:
                    continue
                try:
                    result=self.request(endpoint,body)
                    if result.get("ok"):
                        label={"send":"Message sent.","block":"Block list updated.",
                               "report":"Report submitted."}[endpoint]
                        if result.get("censored"):
                            label="Message sent with censorship."
                    else:
                        label=result.get("error","Chat request rejected.")
                    self.events.put(("status",label))
                    next_poll=0.0
                except PermissionError:
                    raise
                except (OSError,ValueError,RuntimeError,http.client.HTTPException) as exc:
                    self.events.put(("status",str(exc)+" (check chat history before retrying)."))
            except PermissionError as exc:
                self.events.put(("status","Chat session ended: "+str(exc)))
                return
            except (OSError,ValueError,KeyError,RuntimeError,http.client.HTTPException):
                if not was_error:
                    self.events.put(("status","Chat disconnected; retrying."))
                    was_error=True
                self.stop.wait(1)
                next_poll=0.0

    def add_row(self,key,values,record=None):
        if self.tree.exists(key):
            return
        self.tree.insert("","end",iid=key,values=values)
        if record:
            self.records[key]=record
        children=self.tree.get_children()
        if len(children)>300:
            for old in children[:len(children)-300]:
                self.records.pop(old,None)
                self.tree.delete(old)
        self.tree.see(key)

    def pump(self):
        if time.monotonic()-self.last_pump<.05:
            return
        self.last_pump=time.monotonic()
        try:
            while True:
                kind,value=self.events.get_nowait()
                if kind=="status":
                    self.status.set(value)
                    continue
                if self.status.get()=="Connecting to chat…":
                    self.status.set("Chat connected.")
                self.to.configure(values=[n for n in value["online"] if n!=self.session.character_name])
                self.block_picker.configure(values=value["blocked"])
                muted=value["muted"]
                if muted:
                    expires=muted["expires"]
                    until=time.strftime("%Y-%m-%d %H:%M",time.localtime(expires)) if expires else "permanent"
                    self.mute.set("Muted until "+until+": "+muted["reason"])
                else:
                    self.mute.set("")
                for row in value["messages"]:
                    self.add_row("m"+str(row["id"]),(clock(row["at"]),row["channel"].upper(),
                                 row["sender"],row["recipient"] or "",row["body"]),row)
                for row in value["notices"]:
                    self.add_row("n"+str(row["id"]),(clock(row["at"]),"NOTICE",row["actor"],"",
                                 row["action"].upper()+": "+row["reason"]))
        except queue.Empty:
            pass
        self.root.update()

    def close(self):
        self.stop.set()
        self.worker.join(2.5)
        self.root.destroy()
