"""Local account service and append-only save journal. Python 3.11+."""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

GAME = "bn6-gregar-us"
FORMAT = "fixture-1"
SLOTS = (1, 2, 3)
LOCATIONS = ("Home terminal", "Relay station", "Market plaza", "North gate")
COST = 100
ROUNDS = 600_000
SESSION_HOURS = 8
DEFAULT_DB = (Path.home()/".bnonline"/"data"/"local.sqlite3"
              if getattr(sys,"frozen",False)
              else Path(__file__).resolve().parent/"data"/"local.sqlite3")
SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE NOT NULL,
    salt BLOB NOT NULL, rounds INTEGER NOT NULL, verifier BLOB NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    account INTEGER PRIMARY KEY REFERENCES accounts(id),
    fingerprint BLOB UNIQUE NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_restrictions (
    account INTEGER NOT NULL REFERENCES accounts(id),
    kind TEXT NOT NULL CHECK(kind IN ('mute','ban')),
    reason TEXT NOT NULL,
    expires INTEGER,
    PRIMARY KEY(account,kind)
);
CREATE TABLE IF NOT EXISTS access_log (
    id INTEGER PRIMARY KEY, account INTEGER NOT NULL REFERENCES accounts(id),
    at TEXT NOT NULL, action TEXT NOT NULL
);
-- The newest revision is the save. No second file needs to be kept in sync.
CREATE TABLE IF NOT EXISTS journal (
    account INTEGER NOT NULL REFERENCES accounts(id), game TEXT NOT NULL,
    slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 3),
    rev INTEGER NOT NULL CHECK(rev>0),
    at TEXT NOT NULL, request_id TEXT NOT NULL,
    action TEXT NOT NULL, actor TEXT NOT NULL, source_rev INTEGER, reason TEXT,
    format TEXT NOT NULL, snapshot BLOB NOT NULL,
    PRIMARY KEY(account,game,slot,rev), UNIQUE(account,request_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_refund
    ON journal(account,game,slot,source_rev) WHERE action='refund';
"""


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def require(condition, message, status=400):
    if not condition:
        raise Problem(status, message)


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(state):
    return json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")


def decode(row):
    require(row["format"] == FORMAT, "This slot needs a different save reader.", 409)
    return json.loads(row["snapshot"])


def fingerprint(token):
    require(isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", token),
            "Sign in to continue.", 401)
    return hashlib.sha256(token.encode("ascii")).digest()


def check_slot(slot):
    require(type(slot) is int and slot in SLOTS, "Choose save 1, 2 or 3.")


def next_state(old, command):
    """The closed test world. No balance, position or item count comes from the client."""
    if old is None:
        require(command == "create", "Start this save first.", 409)
        return dict(location=LOCATIONS[0], zenny=1000, supplies=0, story=1, earned=0)
    require(command != "create", "That slot is already in use.", 409)
    state = dict(old)
    if command == "travel":
        state["location"] = LOCATIONS[(LOCATIONS.index(old["location"]) + 1) % len(LOCATIONS)]
    elif command == "buy":
        require(state["zenny"] >= COST, "Insufficient test funds.", 409)
        state["zenny"] -= COST
        state["supplies"] += 1
    elif command == "drop":
        # A fixture only. A real server must verify the origin of each reward.
        state["earned"] += 1
    else:
        raise Problem(400, "Unknown action.")
    return state


def public_event(row):
    state = decode(row)
    return dict(revision=row["rev"], at=row["at"], action=row["action"],
                actor=row["actor"], source=row["source_rev"],
                location=state["location"], zenny=state["zenny"])


class Store:
    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(self.open()) as db:
            db.executescript(SCHEMA)

    def open(self):
        con = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA synchronous=FULL")
        return con

    @contextmanager
    def transaction(self, write=False):
        with closing(self.open()) as db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def authenticate(self, name, password, register=False):
        require(isinstance(name, str) and re.fullmatch("[a-zA-Z0-9_]{3,24}", name),
                "Use 3–24 letters, digits or underscores for your account.")
        require(isinstance(password, str) and 12 <= len(password) <= 128,
                "Use a test password of 12–128 characters.")
        # Do slow password verification outside the write transaction.
        with self.transaction() as db:
            account = db.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
        salt = secrets.token_bytes(16) if register or not account else account["salt"]
        rounds = ROUNDS if register or not account else account["rounds"]
        verifier = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
        if not register:
            require(account and hmac.compare_digest(account["verifier"], verifier),
                    "Check your account name and password.", 401)
        token = secrets.token_urlsafe(32)
        with self.transaction(True) as db:
            if register:
                try:
                    uid = db.execute("INSERT INTO accounts(name,salt,rounds,verifier,created) "
                                     "VALUES(?,?,?,?,?)", (name, salt, rounds, verifier, stamp())).lastrowid
                except sqlite3.IntegrityError:
                    raise Problem(409, "That account name is taken.") from None
            else:
                uid = account["id"]
            banned = db.execute("SELECT reason FROM chat_restrictions WHERE account=? AND kind='ban' "
                                "AND (expires IS NULL OR expires>?)",(uid,int(time.time()))).fetchone()
            if banned:
                raise Problem(403,"Account banned: "+banned["reason"])
            # A successful sign-in takes over the account. Recheck on every write.
            db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?)",
                       (uid, fingerprint(token), int(time.time()) + SESSION_HOURS * 3600))
            db.execute("INSERT INTO access_log(account,at,action) VALUES(?,?,?)",
                       (uid, stamp(), "register" if register else "login"))
        return token

    @staticmethod
    def session(db, token):
        row = db.execute("SELECT a.id, a.name FROM accounts a JOIN sessions s ON a.id=s.account "
                         "WHERE s.fingerprint=? AND s.expires>?", (fingerprint(token), int(time.time()))).fetchone()
        require(row, "Session ended. Sign in again. A newer sign-in closes the old session.", 401)
        banned = db.execute("SELECT 1 FROM chat_restrictions WHERE account=? AND kind='ban' "
                            "AND (expires IS NULL OR expires>?)",(row["id"],int(time.time()))).fetchone()
        require(not banned,"Account banned.",401)
        return row

    def logout(self, token):
        with self.transaction(True) as db:
            uid = self.session(db, token)["id"]
            db.execute("DELETE FROM sessions WHERE account=?", (uid,))
            db.execute("INSERT INTO access_log(account,at,action) VALUES(?,?,'logout')", (uid, stamp()))

    @staticmethod
    def rows(db, uid, slot, n=10):
        return db.execute("SELECT * FROM journal WHERE account=? AND game=? AND slot=? "
                          "ORDER BY rev DESC LIMIT ?", (uid, GAME, slot, n)).fetchall()

    def summary(self, token):
        with self.transaction() as db:
            account = self.session(db, token)
            slots = []
            for slot in SLOTS:
                rows = self.rows(db, account["id"], slot)
                slots.append(dict(slot=slot, revision=rows[0]["rev"] if rows else 0,
                                  state=decode(rows[0]) if rows else None,
                                  history=[public_event(row) for row in rows]))
            return dict(name=account["name"], game=GAME, slots=slots)

    @staticmethod
    def append(db, uid, slot, rev, request_id, action, payload, *,
               fmt=FORMAT, actor="player", source=None, reason=None):
        # The journal stores bytes. Only the fixture reader interprets them as JSON.
        db.execute("""INSERT INTO journal(account,game,slot,rev,at,request_id,action,
                      actor,source_rev,reason,format,snapshot)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (uid, GAME, slot, rev, stamp(), request_id, action,
                    actor, source, reason, fmt, payload))

    def apply(self, token, slot, base, request_id, action):
        check_slot(slot)
        require(type(base) is int and 0 <= base < 2**53, "Invalid revision.")
        require(isinstance(request_id, str) and re.fullmatch("[0-9a-f]{32}", request_id),
                "Use a 32-character lowercase hex request ID.")
        require(action in ("create", "travel", "buy", "drop"), "Unknown player action.")
        with self.transaction(True) as db:
            uid = self.session(db, token)["id"]
            prior = db.execute("SELECT * FROM journal WHERE account=? AND request_id=?",
                               (uid, request_id)).fetchone()
            if prior:
                require((prior["game"], prior["slot"], prior["rev"], prior["action"]) ==
                        (GAME, slot, base + 1, action),
                        "That request ID belongs to a different operation.", 409)
                return dict(receipt=public_event(prior), replay=True)
            rows = self.rows(db, uid, slot, 1)
            head = rows[0] if rows else None
            require(base == (head["rev"] if head else 0),
                    "The save changed. Review its latest revision before trying again.", 409)
            state = next_state(decode(head) if head else None, action)
            self.append(db, uid, slot, base + 1, request_id, action, encode(state))
            return dict(receipt=public_event(self.rows(db, uid, slot, 1)[0]), replay=False)

    @staticmethod
    def user_id(db, name):
        user = db.execute("SELECT id FROM accounts WHERE name=?", (name,)).fetchone()
        require(user, "Account not found.", 404)
        return user["id"]

    def history(self, name, slot):
        check_slot(slot)
        with self.transaction() as db:
            rows = self.rows(db, self.user_id(db, name), slot, -1)
            return [dict(public_event(r), reason=r["reason"], state=decode(r)) for r in reversed(rows)]

    def correct(self, name, slot, action, source, expected, reason):
        """Operator-only correction. The HTTP handler cannot invoke this method."""
        check_slot(slot)
        require(action in ("refund", "relocate"), "Unknown correction.")
        require(1 <= source <= expected < 2**53, "Invalid revision.")
        require(reason.isprintable() and 3 <= len(reason.strip()) <= 180, "Give a brief reason.")
        with self.transaction(True) as db:
            uid = self.user_id(db, name)
            rows = self.rows(db, uid, slot, 1)
            require(rows and rows[0]["rev"] == expected, "Check the latest revision first.", 409)
            target = db.execute("SELECT * FROM journal WHERE account=? AND game=? AND slot=? AND rev=?",
                                (uid, GAME, slot, source)).fetchone()
            require(target, "Source revision not found.", 404)
            state = decode(rows[0])
            if action == "refund":
                require(target["action"] == "buy", "Only purchases can be refunded.")
                done = db.execute("SELECT 1 FROM journal WHERE account=? AND game=? AND slot=? "
                                  "AND action='refund' AND source_rev=?", (uid, GAME, slot, source)).fetchone()
                require(not done, "Already refunded.", 409)
                require(state["supplies"] > 0, "The supply is missing.", 409)
                before = db.execute("SELECT * FROM journal WHERE account=? AND game=? AND slot=? AND rev=?",
                                    (uid, GAME, slot, source-1)).fetchone()
                price = decode(before)["zenny"] - decode(target)["zenny"]
                state["zenny"] += price
                state["supplies"] -= 1
            else:
                state["location"] = decode(target)["location"]
            self.append(db, uid, slot, expected + 1, secrets.token_hex(16), action,
                        encode(state), actor="operator", source=source, reason=reason)
            return public_event(self.rows(db, uid, slot, 1)[0])

    def backup(self, path):
        dest = Path(path)
        with dest.open("xb"):
            pass  # Reserve a new file. Never overwrite an earlier backup.
        with closing(self.open()) as source, closing(sqlite3.connect(dest)) as copy:
            source.backup(copy)
            copy.execute("DELETE FROM sessions")
            if copy.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cartridge_leases'").fetchone():
                copy.execute("DELETE FROM cartridge_leases")
            copy.commit()
            require(copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                    "Backup failed its integrity check.", 500)

