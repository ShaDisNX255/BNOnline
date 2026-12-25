"""Screen-space SDL chat: no Tk window, no ROM or server changes."""
import http.client
import queue
import secrets
import threading
import time
import textwrap
import unicodedata

from chat_font import Canvas, W, H, INK, DIM, TEAL, GOLD, RED
from chat_skin import get_skin

TABS=("global","pm","system")
TAB_RECTS=((0,2,76,25),(76,2,76,25),(152,2,76,25))
SETTINGS=(434,0,24,27)
CLOSE=(458,0,22,27)
ICON=(8,282,32,32)
BADGE=(32,276,23,16)
HISTORY=(6,38,474,230)
ROWS=20
ROW_H=11
LINE_WIDTH=74
MODE=(6,284,112,30)
SEND=(411,280,69,40)
ART_MODE=(0,280,117,40)
ART_COMPOSE=(117,284,294,32)
DARK_INK=(20,47,64,255)
BLOCK_FIELD=(6,284,304,30)
BLOCK=(314,284,72,30)
UNBLOCK=(390,284,84,30)
BORDER=(82,117,133,255)
BG=(19,38,50,255)
PANEL=(41,70,84,255)
BOX=(12,25,36,255)
SELECTED=(50,120,139,255)
PM_COLOR=(128,232,155,255)
GLOBAL_COLOR=(145,217,237,255)
PM_BUTTON=(36,83,59,255)
BADGE_COLOR=(195,52,65,255)

def inside(rect,x,y):
    a,b,w,h=rect
    return a<=x<a+w and b<=y<b+h

def wrap(text,width=LINE_WIDTH):
    return textwrap.wrap(unicodedata.normalize("NFC",str(text)),width=width,
                         break_long_words=True,break_on_hyphens=False) or [""]

class ChatTransport:
    """Reuse Phase 5's authenticated chat routes on a separate HTTP worker."""
    def __init__(self,session):
        self.session=session
        self.stop=threading.Event()
        self.outgoing=queue.Queue(maxsize=16)
        self.events=queue.Queue()
        self.worker=threading.Thread(target=self.watch,daemon=True)
        self.worker.start()

    def submit(self,endpoint,**body):
        try:
            self.outgoing.put_nowait((endpoint,body))
            return True
        except queue.Full:
            return False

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

    def close(self):
        self.stop.set()
        self.worker.join(2.5)


class ChatOverlay:
    """All drawing and interaction stay on the emulation/frontend thread."""
    def __init__(self,session):
        self.session=session
        self.transport=ChatTransport(session)
        self.skin=get_skin()
        self.available=False
        self.opened=False
        self.tab="global"
        self.history={key:[] for key in ("global","pm","system")}
        self.unread={key:0 for key in self.history}
        self.drafts={"message":"","recipient":"","report":"","block_name":""}
        self.saved_drafts={}
        self.destination=""
        self.picking_recipient=False
        self.context=None
        self.system_serial=0
        self.focus=None
        self.cursor=0
        self.select_all=False
        self.composition=""
        self.report_id=None
        self.selected=None
        self.scroll=0
        self.scroll_max=0
        self.visible_rows=[]
        self.blocked=[]
        self.muted=None
        self.status="Connecting to chat..."
        self.first_poll=True
        self.feed=[]
        self.feed_keys=()
        self.dirty=True

    @property
    def editing(self):
        return self.available and self.opened and self.focus is not None

    def set_available(self,allowed):
        allowed=bool(allowed)
        if allowed!=self.available:
            self.available=allowed
            if not allowed:
                self.close_panel()
            self.dirty=True

    def focus_field(self,field):
        self.focus=field
        self.cursor=len(self.drafts[field]) if field else 0
        self.select_all=False
        self.composition=""
        self.dirty=True

    def mark_read(self):
        if self.tab=="global":
            for key in self.unread:
                self.unread[key]=0
        elif self.tab in self.unread:
            self.unread[self.tab]=0

    def toggle(self):
        if not self.available:
            return
        if self.opened:
            self.close_panel()
            return
        self.opened=True
        self.mark_read()
        self.scroll=0
        self.selected=None
        self.visible_rows=[]
        self.focus_for_tab()
        self.dirty=True

    def close_panel(self):
        if self.opened:
            self.opened=False
            self.report_id=None
            self.drafts["report"]=""
            self.picking_recipient=False
            self.context=None
            self.visible_rows=[]
            self.focus_field(None)
            self.dirty=True

    def focus_for_tab(self):
        if self.report_id is not None:
            self.focus_field("report")
        elif self.tab=="blocks":
            self.focus_field("block_name")
        elif self.tab=="system":
            self.focus_field(None)
        elif self.picking_recipient:
            self.focus_field("recipient")
        else:
            self.focus_field("message")

    def choose_tab(self,tab):
        self.tab=tab
        self.selected=None
        self.context=None
        self.visible_rows=[]
        self.scroll=0
        self.report_id=None
        self.drafts["report"]=""
        self.picking_recipient=False
        self.mark_read()
        self.focus_for_tab()
        self.dirty=True

    def set_destination(self,name):
        name=name.strip()
        if name.casefold()!=self.destination.casefold():
            self.saved_drafts[self.destination.casefold()]=self.drafts["message"]
            self.drafts["message"]=self.saved_drafts.get(name.casefold(),"")
        self.destination=name
        self.picking_recipient=False
        self.report_id=None
        self.context=None
        self.focus_for_tab()
        self.dirty=True

    def open_pm(self,name):
        if not self.available or not name or name.casefold()==self.session.character_name.casefold():
            return
        self.opened=True
        if self.tab not in ("global","pm"):
            self.choose_tab("global")
        self.set_destination(name)
        self.mark_read()

    def mode_rect(self):
        if self.skin:
            return ART_MODE
        label="PM: "+self.destination if self.destination else "Global"
        return (MODE[0],MODE[1],max(MODE[2],len(label)*6+10),MODE[3])

    def compose_rect(self):
        if self.skin:
            return ART_COMPOSE
        mode=self.mode_rect()
        left=mode[0]+mode[2]+6
        return (left,MODE[1],SEND[0]-left-6,MODE[3])

    def tell(self,text):
        self.status=str(text)
        self.dirty=True

    def submit(self,endpoint,**body):
        if self.transport.submit(endpoint,**body):
            self.tell("Sending...")
            return True
        self.tell("Chat requests are queued. Wait a moment.")
        return False

    def send(self):
        if self.report_id is not None:
            reason=self.drafts["report"].strip()
            if len(reason)<3:
                self.tell("Enter a report reason (at least 3 characters).")
                return
            if self.submit("report",message=self.report_id,reason=reason):
                self.report_id=None
                self.drafts["report"]=""
                self.focus_for_tab()
            return
        if self.tab not in ("global","pm"):
            return
        if self.picking_recipient:
            name=self.drafts["recipient"].strip()
            if len(name)<3 or name.casefold()==self.session.character_name.casefold():
                self.tell("Enter another player's character name.")
                return
            self.set_destination(name)
            return
        text=self.drafts["message"].strip()
        if not text:
            return
        if self.submit("send",recipient=self.destination,text=text,request_id=secrets.token_hex(16)):
            self.drafts["message"]=""
            self.focus_field("message")

    def peer(self,row):
        if row["channel"]=="system":
            return None
        if row["channel"]=="blocks":
            return row["sender"]
        sender=row["sender"]
        if sender==self.session.character_name:
            return row.get("recipient")
        return sender

    def context_actions(self):
        if not self.context:
            return []
        row,x,y=self.context
        target=self.peer(row)
        actions=[("Private message","pm")]
        if row.get("id") is not None and row["sender"]!=self.session.character_name:
            actions.append(("Report message","report"))
        blocked=any(n.casefold()==target.casefold() for n in self.blocked)
        actions.append(("Unblock player","unblock") if blocked else ("Block player","block"))
        return [((x+4,y+22+i*21,172,19),label,action)
                for i,(label,action) in enumerate(actions)]

    def context_action(self,row,action):
        target=self.peer(row)
        self.context=None
        self.dirty=True
        if action=="pm":
            self.open_pm(target)
        elif action=="report":
            self.report_id=row["id"]
            self.picking_recipient=False
            self.drafts["report"]=""
            self.focus_field("report")
            self.tell("Enter a report reason, then press Enter.")
        elif action in ("block","unblock"):
            self.submit("block",character=target,enabled=action=="block")
            self.focus_for_tab()

    def name_label(self,row):
        channel=row["channel"]
        if channel=="global":
            return "[Global] ","["+row["sender"]+"]"
        if channel=="pm":
            if row["sender"]==self.session.character_name:
                return "[PM] ","[To "+str(row["recipient"])+"]"
            return "[PM] ","[From "+row["sender"]+"]"
        return "",""

    def format_row(self,row):
        channel=row["channel"]
        if channel=="system":
            return "[System] "+row["body"],GOLD
        if channel=="blocks":
            return row["sender"],DIM
        prefix,name=self.name_label(row)
        return prefix+name+": "+row["body"],PM_COLOR if channel=="pm" else GLOBAL_COLOR

    def add_record(self,tab,row,key):
        records=self.history["global"]
        if any(r["key"]==key for r in records):
            return
        row=dict(row,key=key)
        records.append(row)
        del records[:-300]
        if tab!="global":
            self.history[tab].append(row)
            del self.history[tab][:-300]
        if not self.first_poll and (tab=="system" or row.get("sender")!=self.session.character_name):
            shown=self.opened and self.tab in ("global",tab)
            if not shown:
                self.unread[tab]=min(999,self.unread[tab]+1)
            if shown and self.scroll:
                self.scroll+=len(wrap(self.format_row(row)[0]))
            self.feed.append((time.monotonic()+6,row))
            self.feed=self.feed[-12:]
        self.dirty=True

    def add_system(self,text):
        self.system_serial+=1
        self.add_record("system",dict(channel="system",body=text,sender="System"),
                        "local"+str(self.system_serial))

    def pump(self):
        while True:
            try:
                kind,value=self.transport.events.get_nowait()
            except queue.Empty:
                break
            if kind=="status":
                self.tell(value)
                if value.startswith(("Chat connected", "Chat disconnected", "Chat session ended")):
                    self.add_system(value)
                continue
            if self.first_poll:
                self.tell("Chat connected.")
                self.add_system("Chat connected.")
            for row in value["messages"]:
                self.add_record(row["channel"],row,"m"+str(row["id"]))
            for row in value["notices"]:
                notice=dict(channel="system",body=row["actor"]+" "+row["action"].upper()+": "+row["reason"],
                            sender=row["actor"])
                self.add_record("system",notice,"n"+str(row["id"]))
            if self.blocked!=value["blocked"] or self.muted!=value["muted"]:
                self.blocked=value["blocked"]
                self.muted=value["muted"]
                self.dirty=True
            self.first_poll=False

    def scroll_by(self,amount):
        if self.opened:
            self.scroll=max(0,self.scroll+amount)
            self.dirty=True

    def click(self,x,y,button=1):
        if not self.available:
            return
        if not self.opened:
            if button==1 and (inside(ICON,x,y) or sum(self.unread.values()) and inside(BADGE,x,y)):
                self.toggle()
            return
        if button==1 and self.context:
            row,_,_=self.context
            for rect,_,action in self.context_actions():
                if inside(rect,x,y):
                    self.context_action(row,action)
                    return
            self.context=None
            self.focus_for_tab()
            return
        if button==1:
            if inside(CLOSE,x,y):
                self.close_panel()
                return
            if inside(SETTINGS,x,y):
                self.choose_tab("global" if self.tab=="blocks" else "blocks")
                return
            for tab,rect in zip(TABS,TAB_RECTS):
                if inside(rect,x,y):
                    self.choose_tab(tab)
                    return
        if inside(HISTORY,x,y):
            if button==1 and x>=461 and self.scroll_max:
                fraction=min(1,max(0,(y-HISTORY[1])/(HISTORY[3]-1)))
                self.scroll=round(self.scroll_max*(1-fraction))
                self.dirty=True
                return
            i=(y-HISTORY[1]-3)//ROW_H
            if 0<=i<len(self.visible_rows):
                row,hit=self.visible_rows[i]
                if self.tab=="blocks" and button==1:
                    self.drafts["block_name"]=row["sender"]
                    self.selected=row
                    self.focus_field("block_name")
                    return
                target=self.peer(row)
                if target and target!=self.session.character_name:
                    if button==3:
                        self.context=(row,min(max(4,x),W-184),min(max(4,y),H-94))
                        self.selected=row
                        self.focus_field(None)
                    elif button==1 and hit and inside(hit,x,y):
                        self.open_pm(target)
            return
        if button!=1:
            return
        if self.tab=="blocks":
            if inside(BLOCK_FIELD,x,y):
                self.focus_field("block_name")
            elif inside(BLOCK,x,y) or inside(UNBLOCK,x,y):
                name=self.drafts["block_name"].strip()
                if name and name.casefold()!=self.session.character_name.casefold():
                    self.submit("block",character=name,enabled=inside(BLOCK,x,y))
                else:
                    self.tell("Enter another player's character name.")
            return
        if self.tab not in ("global","pm"):
            return
        if inside(self.mode_rect(),x,y):
            if self.report_id is not None or self.picking_recipient:
                self.report_id=None
                self.picking_recipient=False
                self.focus_for_tab()
            elif self.destination:
                self.set_destination("")
            else:
                self.picking_recipient=True
                self.drafts["recipient"]=""
                self.focus_for_tab()
            return
        if inside(self.compose_rect(),x,y):
            self.focus_for_tab()
            return
        if inside(SEND,x,y):
            self.send()

    def insert(self,text):
        if not self.editing:
            return
        text="".join(c for c in text if c.isprintable())
        if self.focus in ("recipient","block_name"):
            text="".join(c for c in text if c.isascii() and (c.isalnum() or c=="_"))
        if not text:
            return
        field=self.focus
        old=self.drafts[field]
        if self.select_all:
            old=""
            self.cursor=0
        maximum={"message":240,"recipient":24,"report":180,"block_name":24}[field]
        text=text[:max(0,maximum-len(old))]
        self.drafts[field]=old[:self.cursor]+text+old[self.cursor:]
        self.cursor+=len(text)
        self.select_all=False
        self.composition=""
        self.dirty=True

    def compose(self,text):
        if self.editing:
            self.composition="".join(c for c in text if c.isprintable())[:32]
            self.dirty=True

    def key(self,scan,ctrl=False):
        if not self.opened or self.context:
            return
        if scan in (75,78):
            self.scroll_by(ROWS if scan==75 else -ROWS)
            return
        if scan in (82,81):
            self.scroll_by(1 if scan==82 else -1)
            return
        if scan in (40,88):
            if self.focus in ("recipient","message","report"):
                self.send()
            else:
                self.focus_for_tab()
            return
        if scan==43:
            self.focus_for_tab()
            return
        if not self.editing:
            return
        field=self.focus
        value=self.drafts[field]
        if ctrl and scan==4:
            self.select_all=True
        elif scan in (42,76):
            if self.select_all:
                value=""
                self.cursor=0
            elif scan==42 and self.cursor:
                value=value[:self.cursor-1]+value[self.cursor:]
                self.cursor-=1
            elif scan==76:
                value=value[:self.cursor]+value[self.cursor+1:]
            self.drafts[field]=value
            self.select_all=False
        elif scan in (79,80,74,77):
            if scan==79:
                self.cursor=min(len(value),self.cursor+1)
            elif scan==80:
                self.cursor=max(0,self.cursor-1)
            elif scan==74:
                self.cursor=0
            else:
                self.cursor=len(value)
            self.select_all=False
        else:
            return
        self.composition=""
        self.dirty=True

    def pad_action(self,pressed):
        if not self.opened:
            return
        if 0 in pressed:  # GBA B
            self.close_panel()
        elif 10 in pressed:
            self.choose_tab(TABS[(TABS.index(self.tab)-1)%len(TABS)] if self.tab in TABS else "global")
        elif 11 in pressed:
            self.choose_tab(TABS[(TABS.index(self.tab)+1)%len(TABS)] if self.tab in TABS else "global")
        elif 4 in pressed:
            self.scroll_by(2)
        elif 5 in pressed:
            self.scroll_by(-2)
        elif 8 in pressed and self.focus is None:
            self.focus_for_tab()

    def button(self,c,rect,label,active=False,fill=None):
        x,y,w,h=rect
        c.rect(x,y,w,h,BORDER)
        c.rect(x+1,y+1,w-2,h-2,fill or (SELECTED if active else PANEL))
        c.rect(x+2,y+2,w-4,1,(101,150,163,255))
        n=(w-6)//6
        c.text(x+max(3,(w-min(len(label),n)*6)//2),y+(h-9)//2,
               label,INK,n)

    def field(self,c,rect,field,placeholder,paint=True):
        x,y,w,h=rect
        active=self.focus==field
        if paint:
            c.rect(x,y,w,h,TEAL if active else BORDER)
            c.rect(x+1,y+1,w-2,h-2,BOX)
        value=self.drafts[field]
        n=(w-8)//6
        pos=self.cursor if active else len(value)
        composition=self.composition if active else ""
        content=value[:pos]+composition+value[pos:]
        start=max(0,pos+len(composition)-n+1,len(content)-n if not active else 0)
        if active and self.select_all:
            c.rect(x+3,y+3,w-6,h-6,SELECTED)
        c.text(x+4,y+(h-9)//2,(content[start:] if content else placeholder),
               INK if content else DIM,n)
        if active:
            cursor_x=x+4+max(0,min(n-1,pos+len(composition)-start))*6
            c.rect(cursor_x,y+h-4,5,1,TEAL)

    def draw_history(self,c):
        if not self.skin:
            c.rect(*HISTORY,BORDER)
            c.rect(7,39,466,228,BOX)
        if self.tab=="blocks":
            records=[dict(channel="blocks",key="b"+n,sender=n) for n in self.blocked]
        else:
            records=self.history[self.tab]
        lines=[]
        for record in records:
            text,color=self.format_row(record)
            for i,line in enumerate(wrap(text)):
                lines.append((line,color,record,i==0))
        self.scroll_max=max(0,len(lines)-ROWS)
        self.scroll=min(self.scroll,self.scroll_max)
        end=len(lines)-self.scroll
        shown=lines[max(0,end-ROWS):end]
        self.visible_rows=[]
        for i,(line,color,record,first) in enumerate(shown):
            y=HISTORY[1]+3+i*ROW_H
            if self.selected and self.selected["key"]==record["key"]:
                c.rect(8,y,451,ROW_H,SELECTED)
            c.text(12,y,line,color,LINE_WIDTH)
            hit=None
            if first:
                prefix,name=self.name_label(record)
                if name:
                    x=12+len(prefix)*6
                    c.text(x,y,name,INK)
                    hit=(x,y,len(name)*6,ROW_H)
            self.visible_rows.append((record,hit))
        if not shown:
            c.text(12,HISTORY[1]+6,"No blocked players." if self.tab=="blocks" else "No messages.",DIM)
        if self.skin:
            top=30
            if self.scroll_max:
                top+=224*(self.scroll_max-self.scroll)//self.scroll_max
            self.skin.draw(c,"scroll",471,top)
        else:
            c.rect(463,42,6,HISTORY[3]-8,PANEL)
            if self.scroll_max:
                amount=HISTORY[3]-8
                bar=max(12,amount*ROWS//len(lines))
                top=(amount-bar)*(self.scroll_max-self.scroll)//self.scroll_max
                c.rect(463,42+top,6,bar,TEAL)

    def draw_chat_icon(self,c,count):
        x,y,w,h=ICON
        c.rect(x,y,w,h,BORDER)
        c.rect(x+1,y+1,w-2,h-2,SELECTED if count else PANEL)
        c.rect(x+2,y+2,w-4,1,TEAL)
        c.rect(x+6,y+8,20,13,INK)
        c.rect(x+9,y+11,14,7,BOX)
        c.rect(x+9,y+21,6,3,INK)
        c.rect(x+9,y+24,3,2,INK)
        for dx in (11,15,19):
            c.rect(x+dx,y+14,2,2,TEAL)
        if count:
            bx,by,bw,bh=BADGE
            c.rect(bx,by,bw,bh,INK)
            c.rect(bx+1,by+1,bw-2,bh-2,BADGE_COLOR)
            label=str(count) if count<100 else "99+"
            c.text(bx+(bw-len(label)*6)//2,by+3,label,INK)

    def draw_gear(self,c):
        self.button(c,SETTINGS,"",self.tab=="blocks")
        x,y,_,_=SETTINGS
        c.rect(x+7,y+7,12,12,INK)
        c.rect(x+11,y+4,4,18,INK)
        c.rect(x+4,y+11,18,4,INK)
        c.rect(x+11,y+11,4,4,BOX)

    def draw_context(self,c):
        if not self.context:
            return
        row,x,y=self.context
        actions=self.context_actions()
        height=24+len(actions)*21
        c.rect(x,y,180,height,BORDER)
        c.rect(x+1,y+1,178,height-2,BG)
        c.text(x+6,y+7,self.peer(row),TEAL,26)
        for rect,label,_ in actions:
            self.button(c,rect,label)

    def frame(self):
        if not self.available:
            return None
        t=time.monotonic()
        self.feed=[(until,row) for until,row in self.feed if t<until]
        keys=tuple(row["key"] for _,row in self.feed[-2:])
        if keys!=self.feed_keys:
            self.feed_keys=keys
            self.dirty=True
        if not self.dirty:
            return None
        self.dirty=False
        c=Canvas()
        total=sum(self.unread.values())
        if not self.opened:
            self.draw_chat_icon(c,total)
            for i,(_,row) in enumerate(self.feed[-2:]):
                text,color=self.format_row(row)
                y=ICON[1]-30+i*12
                text=text[:73]
                c.rect(6,y,12+6*len(text),11,(13,29,46,218))
                c.text(11,y+1,text,color,73)
            return bytes(c.pixels)
        if self.skin:
            c.pixels[:]=self.skin.frames[self.tab]
        else:
            c.rect(0,0,W,H,BORDER)
            c.rect(2,2,W-4,H-4,BG)
        for tab,rect in zip(TABS,TAB_RECTS):
            count=total if tab=="global" else self.unread[tab]
            label=tab.upper()+(" "+(str(count) if count<100 else "99+") if count else "")
            if self.skin:
                x,y,w,h=rect
                c.text(x+max(3,(w-len(label)*6)//2),y+7,label,
                       DARK_INK if self.tab==tab else INK,12)
            else:
                self.button(c,rect,label,self.tab==tab)
        if self.tab=="blocks":
            header="Blocked players"
        elif self.destination and self.tab in ("global","pm"):
            header="To: "+self.destination
        else:
            header="CHAT LOGGED"
        c.text(236,8,header,TEAL if self.destination else INK,32)
        if not self.skin:
            self.draw_gear(c)
            self.button(c,CLOSE,"X")
        self.draw_history(c)
        status=self.status
        if self.muted:
            expiry=self.muted["expires"]
            when=time.strftime("%H:%M",time.localtime(expiry)) if expiry else "permanent"
            status="Muted: "+when+" | "+status
        c.text(8,267,status,RED if self.muted else INK,76)
        if self.tab=="blocks":
            self.field(c,BLOCK_FIELD,"block_name","Blocked player / character name")
            self.button(c,BLOCK,"BLOCK")
            self.button(c,UNBLOCK,"UNBLOCK")
        elif self.tab=="system":
            c.text(124 if self.skin else 10,295,"System log - read only",DIM)
        else:
            mode=self.mode_rect()
            compose=self.compose_rect()
            if self.report_id is not None:
                self.button(c,mode,"CANCEL REPORT")
                self.field(c,compose,"report","Report reason...")
                self.button(c,SEND,"REPORT",True)
            elif self.picking_recipient:
                self.button(c,mode,"CANCEL")
                self.field(c,compose,"recipient","Character name...")
                self.button(c,SEND,"PM",True)
            else:
                if self.skin:
                    if self.destination:
                        self.skin.draw(c,"pm",5,290)
                        short=self.destination if len(self.destination)<=9 else self.destination[:8]+"~"
                        c.text(56,295,short,INK,9)
                    else:
                        self.skin.draw(c,"global",20,290)
                    self.field(c,compose,"message","Type a message...",paint=False)
                    self.skin.draw(c,"send",434,289)
                else:
                    label="PM: "+self.destination if self.destination else "Global"
                    self.button(c,mode,label,fill=PM_BUTTON if self.destination else None)
                    self.field(c,compose,"message","Type a message...")
                    self.button(c,SEND,"SEND",True)
        self.draw_context(c)
        return bytes(c.pixels)

    def close(self):
        self.transport.close()
