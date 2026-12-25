"""Account-wide chat and moderation for the Phase 5 loopback server."""
import re
import threading
import time
import unicodedata
from contextlib import closing

from store import GAME, require, fingerprint
from cartridge import check_id

PROTOCOL=1
NOTICE="Global and private chat are logged and may be reviewed by authorized moderators."
RETENTION_DAYS=30
ONLINE_TTL=6
PAGE=100
SCHEMA="""
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    account INTEGER NOT NULL REFERENCES accounts(id),
    sender TEXT NOT NULL,
    recipient_account INTEGER REFERENCES accounts(id),
    recipient TEXT,
    channel TEXT NOT NULL CHECK(channel IN ('global','pm')),
    request_id TEXT NOT NULL,
    raw TEXT NOT NULL,
    body TEXT NOT NULL,
    UNIQUE(account,request_id)
);
CREATE INDEX IF NOT EXISTS chat_account_time ON chat_messages(account,at);
CREATE INDEX IF NOT EXISTS chat_recipient ON chat_messages(recipient_account,id);
CREATE INDEX IF NOT EXISTS chat_time ON chat_messages(at);
CREATE TABLE IF NOT EXISTS chat_blocks (
    account INTEGER NOT NULL REFERENCES accounts(id),
    blocked INTEGER NOT NULL REFERENCES accounts(id),
    label TEXT NOT NULL,
    PRIMARY KEY(account,blocked)
);
CREATE TABLE IF NOT EXISTS chat_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    reporter INTEGER NOT NULL REFERENCES accounts(id),
    message INTEGER NOT NULL REFERENCES chat_messages(id),
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    resolution TEXT,
    resolved_at INTEGER,
    UNIQUE(reporter,message)
);
CREATE TABLE IF NOT EXISTS chat_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    account INTEGER NOT NULL REFERENCES accounts(id),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    expires INTEGER
);
CREATE INDEX IF NOT EXISTS chat_actions_account ON chat_actions(account,id);
CREATE TABLE IF NOT EXISTS chat_terms (term TEXT PRIMARY KEY COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS chat_settings (key TEXT PRIMARY KEY, enabled INTEGER NOT NULL);
INSERT OR IGNORE INTO chat_settings VALUES('block_links',1);
INSERT OR IGNORE INTO chat_settings VALUES('spam',1);
CREATE TABLE IF NOT EXISTS chat_strikes (
    account INTEGER NOT NULL REFERENCES accounts(id), at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_strike_account ON chat_strikes(account,at);
CREATE TABLE IF NOT EXISTS chat_admin_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, action TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""

def clean(value,limit,minimum=1):
    require(isinstance(value,str) and len(value)<=limit*4,"Invalid text.")
    value=unicodedata.normalize("NFKC",value)
    value="".join(c for c in value if unicodedata.category(c)!="Cf").strip()
    require(minimum<=len(value)<=limit and value.isprintable(),
            f"Use {minimum}–{limit} printable characters.")
    return value

def name(value):
    require(isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9_]{3,24}",value),
            "Use a valid character or account name.")
    return value

def cursor(value):
    require(value is None or (type(value) is int and 0<=value<2**63),
            "Invalid history cursor.")
    return value

def now():
    return int(time.time())

def setting(db,key):
    return bool(db.execute("SELECT enabled FROM chat_settings WHERE key=?",(key,)).fetchone()[0])

def action(db,uid,actor,kind,reason,expires=None):
    db.execute("INSERT INTO chat_actions(at,account,actor,action,reason,expires) VALUES(?,?,?,?,?,?)",
               (now(),uid,actor,kind,reason,expires))

def restriction(db,uid,kind):
    return db.execute("SELECT * FROM chat_restrictions WHERE account=? AND kind=? "
                      "AND (expires IS NULL OR expires>?)",(uid,kind,now())).fetchone()

def restrict(db,uid,kind,reason,expires):
    db.execute("INSERT INTO chat_restrictions(account,kind,reason,expires) VALUES(?,?,?,?) "
               "ON CONFLICT(account,kind) DO UPDATE SET reason=excluded.reason,expires=excluded.expires",
               (uid,kind,reason,expires))

def public_message(row):
    return dict(id=row["id"],at=row["at"],channel=row["channel"],sender=row["sender"],
                recipient=row["recipient"],body=row["body"])

def audit(db,kind,detail):
    db.execute("INSERT INTO chat_admin_audit(at,action,detail) VALUES(?,?,?)",(now(),kind,detail))

class Chat:
    def __init__(self,store):
        self.store=store
        self.live={}
        self.lock=threading.Lock()
        self.cleanup_lock=threading.Lock()
        self.next_cleanup=0
        with closing(store.open()) as db:
            db.executescript(SCHEMA)
        self.cleanup()

    def cleanup(self):
        with self.cleanup_lock:
            if time.monotonic()<self.next_cleanup:
                return
            with self.store.transaction(True) as db:
                db.execute("DELETE FROM chat_messages WHERE at<? AND id NOT IN "
                           "(SELECT message FROM chat_reports)",(now()-RETENTION_DAYS*86400,))
                db.execute("DELETE FROM chat_strikes WHERE at<?",(now()-86400,))
            self.next_cleanup=time.monotonic()+3600

    def online(self,db):
        live={r["account"]:(r["session"],r["lease"],r["slot"]) for r in db.execute(
            "SELECT l.account,l.session,l.lease,l.slot FROM cartridge_leases l JOIN sessions s "
            "ON s.account=l.account AND s.fingerprint=l.session WHERE l.game=? AND s.expires>?",
            (GAME,now()))}
        with self.lock:
            t=time.monotonic()
            self.live={uid:item for uid,item in self.live.items()
                       if t-item[0]<ONLINE_TTL and live.get(uid)==item[1]}
            return {uid:item[2] for uid,item in self.live.items()}

    def authorize(self,db,token,slot,lease):
        uid=self.store.authorize(db,token,slot,lease)
        character=self.store.character(db,uid,slot)
        require(character,"Choose a character first.",409)
        return uid,character

    @staticmethod
    def visible_sql():
        return """((channel='global') OR
            (account=? AND sender=?) OR (recipient_account=? AND recipient=?))
            AND account NOT IN (SELECT blocked FROM chat_blocks WHERE account=?)"""

    def poll(self,token,slot,lease,after=None,after_notice=None):
        cursor(after)
        cursor(after_notice)
        self.cleanup()
        with self.store.transaction() as db:
            uid,character=self.authorize(db,token,slot,lease)
            with self.lock:
                self.live[uid]=(time.monotonic(),(fingerprint(token),lease,slot),character)
            online=self.online(db)
            args=(uid,character,uid,character,uid)
            where=self.visible_sql()
            if after is None:
                # First poll establishes this chat session's starting cursor.
                # Existing records remain available to the moderation dashboard.
                rows=[]
            else:
                rows=db.execute("SELECT * FROM chat_messages WHERE "+where+
                                " AND id>? ORDER BY id LIMIT ?",(*args,after,PAGE+1)).fetchall()
            high=db.execute("SELECT COALESCE(MAX(id),0) FROM chat_messages").fetchone()[0]
            next_id=rows[PAGE-1]["id"] if len(rows)>PAGE else max(high,after or 0)
            if after_notice is None:
                notices=[]
                notice_id=db.execute("SELECT COALESCE(MAX(id),0) FROM chat_actions WHERE account=?",
                                     (uid,)).fetchone()[0]
            else:
                notices=db.execute("SELECT * FROM chat_actions WHERE account=? AND id>? ORDER BY id LIMIT 100",
                                   (uid,after_notice)).fetchall()
                notice_id=notices[-1]["id"] if notices else after_notice
            muted=restriction(db,uid,"mute")
            return dict(messages=[public_message(r) for r in rows[:PAGE]],cursor=next_id,
                        notices=[dict(r) for r in notices],notice_cursor=notice_id,
                        online=sorted(online.values(),key=str.casefold)[:256],
                        blocked=[r["label"] for r in db.execute(
                            "SELECT label FROM chat_blocks WHERE account=? ORDER BY label",(uid,))],
                        muted=dict(reason=muted["reason"],expires=muted["expires"]) if muted else None)

    @staticmethod
    def target(db,character):
        row=db.execute("SELECT account,name FROM characters WHERE game=? AND name=?",
                       (GAME,name(character))).fetchone()
        require(row,"Character not found.",404)
        return row

    @staticmethod
    def auto_violation(db,uid,reason):
        t=now()
        last=db.execute("SELECT MAX(at) FROM chat_strikes WHERE account=?",(uid,)).fetchone()[0]
        if last is not None and t-last<1:
            return dict(ok=False,error=reason)
        db.execute("INSERT INTO chat_strikes VALUES(?,?)",(uid,t))
        n=db.execute("SELECT COUNT(*) FROM chat_strikes WHERE account=? AND at>=?",(uid,t-60)).fetchone()[0]
        if n>=3:
            expiry=t+300
            restrict(db,uid,"mute","Repeated automatic chat violations.",expiry)
            action(db,uid,"Automatic","mute","Repeated automatic chat violations.",expiry)
            db.execute("DELETE FROM chat_strikes WHERE account=?",(uid,))
            return dict(ok=False,error="Automatic mute: 5 minutes.")
        action(db,uid,"Automatic","warn",reason)
        return dict(ok=False,error=reason+" Warning "+str(n)+"/3.")

    def send(self,token,slot,lease,recipient,text,request_id):
        raw=clean(text,240)
        require(recipient=="" or isinstance(recipient,str),"Invalid recipient.")
        if recipient:
            name(recipient)
        check_id(request_id,"message request ID")
        with self.store.transaction(True) as db:
            uid,character=self.authorize(db,token,slot,lease)
            prior=db.execute("SELECT * FROM chat_messages WHERE account=? AND request_id=?",
                             (uid,request_id)).fetchone()
            if prior:
                require(prior["sender"]==character and prior["raw"]==raw and
                        (prior["recipient"] or "").casefold()==recipient.casefold(),
                        "Message ID already used.",409)
                return dict(ok=True,id=prior["id"],replay=True)
            muted=restriction(db,uid,"mute")
            if muted:
                return dict(ok=False,error="You are muted: "+muted["reason"])
            target=None
            if recipient:
                target=self.target(db,recipient)
                require(target["account"]!=uid,"Choose another player.")
                require(self.online(db).get(target["account"])==target["name"],
                        "That character is not currently online.",409)
                blocked=db.execute("SELECT 1 FROM chat_blocks WHERE "
                                   "(account=? AND blocked=?) OR (account=? AND blocked=?)",
                                   (uid,target["account"],target["account"],uid)).fetchone()
                require(not blocked,"Private message unavailable.",409)
            t=now()
            if setting(db,"spam"):
                recent=db.execute("SELECT raw FROM chat_messages WHERE account=? AND at>=? "
                                  "ORDER BY id DESC LIMIT 5",(uid,t-8)).fetchall()
                if len(recent)>=4:
                    return self.auto_violation(db,uid,"Slow down; too many messages.")
                folded=" ".join(raw.casefold().split())
                if any(" ".join(r["raw"].casefold().split())==folded for r in recent):
                    return self.auto_violation(db,uid,"Do not repeat the same message.")
            if setting(db,"block_links") and re.search(r"(?i)(?:https?://|www\.|discord\.gg/|t\.me/)",raw):
                return self.auto_violation(db,uid,"Links are disabled in chat.")
            body=raw
            terms=db.execute("SELECT term FROM chat_terms ORDER BY LENGTH(term) DESC").fetchall()
            for term in terms:
                body=re.sub(r"(?<!\w)"+re.escape(term["term"])+r"(?!\w)",
                            lambda m:"*"*len(m.group()),body,flags=re.IGNORECASE)
            mid=db.execute("INSERT INTO chat_messages(at,account,sender,recipient_account,recipient,"
                           "channel,request_id,raw,body) VALUES(?,?,?,?,?,?,?,?,?)",
                           (t,uid,character,target["account"] if target else None,
                            target["name"] if target else None,"pm" if target else "global",
                            request_id,raw,body)).lastrowid
            return dict(ok=True,id=mid,replay=False,censored=body!=raw)

    def block(self,token,slot,lease,character,enabled):
        require(type(enabled) is bool,"Choose block or unblock.")
        with self.store.transaction(True) as db:
            uid,_=self.authorize(db,token,slot,lease)
            target=self.target(db,character)
            require(target["account"]!=uid,"Cannot block yourself.")
            if enabled:
                db.execute("INSERT OR REPLACE INTO chat_blocks VALUES(?,?,?)",
                           (uid,target["account"],target["name"]))
            else:
                db.execute("DELETE FROM chat_blocks WHERE account=? AND blocked=?",
                           (uid,target["account"]))
        return dict(ok=True)

    def report(self,token,slot,lease,message,reason):
        require(type(message) is int and 0<message<2**63,"Choose a message.")
        reason=clean(reason,180,3)
        with self.store.transaction(True) as db:
            uid,char=self.authorize(db,token,slot,lease)
            row=db.execute("SELECT * FROM chat_messages WHERE id=? AND "
                           "(channel='global' OR (account=? AND sender=?) OR "
                           "(recipient_account=? AND recipient=?))",
                           (message,uid,char,uid,char)).fetchone()
            require(row and row["account"]!=uid,"Message is unavailable for reporting.",404)
            db.execute("INSERT OR IGNORE INTO chat_reports(at,reporter,message,reason) VALUES(?,?,?,?)",
                       (now(),uid,message,reason))
        return dict(ok=True)

    def player_call(self,token,endpoint,body):
        methods={"poll":(self.poll,{"after","after_notice"}),
                 "send":(self.send,{"recipient","text","request_id"}),
                 "block":(self.block,{"character","enabled"}),
                 "report":(self.report,{"message","reason"})}
        require(endpoint in methods,"Unknown chat route.",404)
        func,fields=methods[endpoint]
        require(set(body)==fields|{"slot","lease"},"Invalid chat fields.")
        return func(token,**body)

    def admin_view(self,scope,query,account,before,message_id):
        require(scope in ("global","pm","all"),"Invalid chat scope.")
        query=clean(query,120,0) if query else ""
        account=clean(account,24,0) if account else ""
        cursor(before)
        cursor(message_id)
        self.cleanup()
        # PM history queries are explicitly audited, including empty results.
        with self.store.transaction(scope!="global") as db:
            clauses=["1=1"]
            args=[]
            if scope!="all":
                clauses.append("m.channel=?")
                args.append(scope)
            if query:
                clauses.append("(instr(lower(m.raw),lower(?))>0 OR instr(lower(m.sender),lower(?))>0 "
                               "OR instr(lower(COALESCE(m.recipient,'')),lower(?))>0)")
                args.extend((query,query,query))
            if account:
                clauses.append("(a.name=? COLLATE NOCASE OR r.name=? COLLATE NOCASE)")
                args.extend((account,account))
            if before:
                clauses.append("m.id<?")
                args.append(before)
            if message_id:
                clauses.append("m.id=?")
                args.append(message_id)
            messages=[dict(r) for r in db.execute(
                "SELECT m.id,m.at,m.channel,m.sender,m.recipient,m.body,m.raw,a.name AS account,"
                "r.name AS recipient_account FROM chat_messages m JOIN accounts a ON a.id=m.account "
                "LEFT JOIN accounts r ON r.id=m.recipient_account WHERE "+" AND ".join(clauses)+
                " ORDER BY m.id DESC LIMIT 100",args)]
            if scope!="global":
                audit(db,"read_private",f"scope={scope}; account={account or '*'}; "
                      f"message={message_id or '-'}; rows={len(messages)}")
            accounts=[dict(r) for r in db.execute(
                "SELECT a.id,a.name,(SELECT group_concat(c.name,', ') FROM characters c "
                "WHERE c.account=a.id) AS characters FROM accounts a "
                "WHERE instr(lower(a.name),lower(?))>0 OR EXISTS "
                "(SELECT 1 FROM characters c WHERE c.account=a.id AND instr(lower(c.name),lower(?))>0) "
                "ORDER BY a.name LIMIT 100",(account,account))]
            online=self.online(db)
            online_players=[]
            for uid,char in sorted(online.items(),key=lambda item:item[1].casefold())[:256]:
                account_name=db.execute("SELECT name FROM accounts WHERE id=?",(uid,)).fetchone()["name"]
                online_players.append(dict(account=account_name,character=char))
            for a in accounts:
                a["online"]=online.get(a["id"])
                for kind in ("mute","ban"):
                    row=restriction(db,a["id"],kind)
                    a[kind]=dict(expires=row["expires"],reason=row["reason"]) if row else None
            reports=[dict(r) for r in db.execute(
                "SELECT p.id,p.at,p.message,p.reason,p.status,p.resolution,a.name AS reporter,"
                "m.sender,m.channel FROM chat_reports p JOIN accounts a ON a.id=p.reporter "
                "JOIN chat_messages m ON m.id=p.message ORDER BY (p.status='open') DESC,p.id DESC LIMIT 100")]
            actions=[dict(r) for r in db.execute(
                "SELECT l.*,a.name AS account_name FROM chat_actions l JOIN accounts a ON a.id=l.account "
                "WHERE (?='' OR a.name=? COLLATE NOCASE) ORDER BY l.id DESC LIMIT 100",(account,account))]
            logs=[dict(r) for r in db.execute("SELECT * FROM chat_admin_audit ORDER BY id DESC LIMIT 50")]
            terms=[r["term"] for r in db.execute("SELECT term FROM chat_terms ORDER BY term")]
            settings={r["key"]:bool(r["enabled"]) for r in db.execute("SELECT * FROM chat_settings")}
            return dict(messages=messages,accounts=accounts,reports=reports,actions=actions,
                        audit=logs,terms=terms,settings=settings,online_count=len(online),online_players=online_players)

    def admin_action(self,account,kind,minutes,reason):
        name(account)
        require(kind in ("warn","mute","unmute","kick","ban","unban"),"Invalid moderation action.")
        require(type(minutes) is int and 0<=minutes<=525600,"Invalid duration.")
        reason=clean(reason,180,3)
        with self.store.transaction(True) as db:
            uid=self.store.user_id(db,account)
            expires=(now()+60*minutes if minutes else None) if kind in ("mute","ban") else None
            if kind in ("mute","ban"):
                restrict(db,uid,kind,reason,expires)
            elif kind in ("unmute","unban"):
                db.execute("DELETE FROM chat_restrictions WHERE account=? AND kind=?",(uid,kind[2:]))
                if kind=="unmute":
                    db.execute("DELETE FROM chat_strikes WHERE account=?",(uid,))
            if kind in ("kick","ban"):
                self.store.revoke(db,uid)
            action(db,uid,"Owner",kind,reason,expires)
            audit(db,"moderation",f"{kind} account={account}")
        return dict(ok=True)

    def admin_term(self,term,enabled):
        term=clean(term,64).casefold()
        require(type(enabled) is bool,"Choose add or remove.")
        with self.store.transaction(True) as db:
            if enabled:
                require(db.execute("SELECT COUNT(*) FROM chat_terms").fetchone()[0]<500,
                        "Blacklist is full.")
                db.execute("INSERT OR IGNORE INTO chat_terms VALUES(?)",(term,))
            else:
                db.execute("DELETE FROM chat_terms WHERE term=?",(term,))
            audit(db,"filter","term added" if enabled else "term removed")
        return dict(ok=True)

    def admin_setting(self,key,enabled):
        require(key in ("spam","block_links") and type(enabled) is bool,"Invalid chat setting.")
        with self.store.transaction(True) as db:
            db.execute("UPDATE chat_settings SET enabled=? WHERE key=?",(int(enabled),key))
            audit(db,"setting",f"{key}={enabled}")
        return dict(ok=True)

    def admin_report(self,id,status,reason):
        require(type(id) is int and 1<=id<2**63 and status in ("resolved","dismissed"),
                "Invalid report resolution.")
        reason=clean(reason,180,3)
        with self.store.transaction(True) as db:
            changed=db.execute("UPDATE chat_reports SET status=?,resolution=?,resolved_at=? "
                               "WHERE id=? AND status='open'",(status,reason,now(),id))
            require(changed.rowcount==1,"Report already closed or not found.",409)
            audit(db,"report",f"{id} {status}")
        return dict(ok=True)

    def admin_call(self,endpoint,body):
        methods={"view":(self.admin_view,{"scope","query","account","before","message_id"}),
                 "action":(self.admin_action,{"account","kind","minutes","reason"}),
                 "term":(self.admin_term,{"term","enabled"}),
                 "setting":(self.admin_setting,{"key","enabled"}),
                 "report":(self.admin_report,{"id","status","reason"})}
        require(endpoint in methods,"Unknown administration route.",404)
        func,fields=methods[endpoint]
        require(set(body)==fields,"Invalid administration fields.")
        return func(**body)
