"""Cartridge checkpoint and character store. Server is the revision authority.

Snapshots are opaque client-supplied SRAM, not proof of legitimate gameplay.
All metadata and content are committed together in SQLite.
"""
import base64
import binascii
import hashlib
import re
import secrets
import sqlite3
from contextlib import closing

from store import GAME, SLOTS, Store, Problem, require, check_slot, fingerprint, stamp

ROM_SHA1 = "89fe0bac4fd3d2ab1d2ca35e87ef8b1294a84cd6"
FORMAT = "gba-sram-32k-v1"
SIZE = 32768
PROTOCOL = 3
SCHEMA = """
CREATE TABLE IF NOT EXISTS cartridge_journal (
    account INTEGER NOT NULL REFERENCES accounts(id),
    game TEXT NOT NULL,
    slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 3),
    rev INTEGER NOT NULL CHECK(rev > 0),
    at TEXT NOT NULL,
    request_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('save','import','restore')),
    source_rev INTEGER, reason TEXT,
    format TEXT NOT NULL, sha256 TEXT NOT NULL,
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32768),
    PRIMARY KEY(account,game,slot,rev),
    UNIQUE(account,request_id)
);
CREATE TABLE IF NOT EXISTS characters (
    id INTEGER PRIMARY KEY,
    account INTEGER NOT NULL REFERENCES accounts(id),
    game TEXT NOT NULL,
    slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 3),
    name TEXT UNIQUE COLLATE NOCASE NOT NULL,
    UNIQUE(account,game,slot)
);
CREATE TABLE IF NOT EXISTS cartridge_leases (
    account INTEGER PRIMARY KEY REFERENCES accounts(id),
    session BLOB NOT NULL,
    lease TEXT NOT NULL,
    game TEXT NOT NULL,
    slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 3)
);
"""


def check_base(base):
    require(type(base) is int and 0 <= base < 2**53, "Invalid revision.")


def check_id(value, label):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value),
            f"Invalid {label}.")


def validate_image(image):
    require(isinstance(image, bytes) and len(image) == SIZE,
            f"Expected {SIZE} bytes of SRAM.")
    require(image not in (b"\xff"*SIZE, b"\0"*SIZE), "Erased SRAM cannot be a checkpoint.")
    return hashlib.sha256(image).hexdigest()


def decode_image(encoded):
    require(isinstance(encoded, str) and len(encoded) == 4*((SIZE+2)//3),
            "Invalid SRAM encoding length.")
    try:
        image = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise Problem(400, "Invalid SRAM encoding.") from None
    validate_image(image)
    return image


def meta(row):
    if row is None:
        return dict(revision=0, sha256=None, at=None, action=None)
    return dict(revision=row["rev"], sha256=row["sha256"], at=row["at"], action=row["action"],
                trade_completed=bool(row["reason"] and row["reason"].startswith("trade:")))


def identity():
    return dict(protocol=PROTOCOL, game=GAME, format=FORMAT, rom_sha1=ROM_SHA1, size=SIZE)


class CartridgeStore(Store):
    def __init__(self, path):
        super().__init__(path)
        with closing(self.open()) as db:
            db.executescript(SCHEMA)

    @staticmethod
    def head(db, uid, slot):
        return db.execute("SELECT rev,sha256,at,action,reason FROM cartridge_journal "
                          "WHERE account=? AND game=? AND slot=? ORDER BY rev DESC LIMIT 1",
                          (uid,GAME,slot)).fetchone()

    @staticmethod
    def row(db, uid, slot, revision):
        return db.execute("SELECT * FROM cartridge_journal WHERE account=? AND game=? "
                          "AND slot=? AND rev=?", (uid,GAME,slot,revision)).fetchone()

    @staticmethod
    def checked_bytes(row):
        require(row["format"] == FORMAT, "Unknown save format.", 409)
        require(len(row["snapshot"]) == SIZE and
                hashlib.sha256(row["snapshot"]).hexdigest() == row["sha256"],
                "Stored checkpoint failed integrity validation. Contact support.", 409)
        return row["snapshot"]

    @staticmethod
    def character(db, uid, slot):
        row = db.execute("SELECT name FROM characters WHERE account=? AND game=? AND slot=?",
                         (uid,GAME,slot)).fetchone()
        return row["name"] if row else None

    def name_character(self, token, slot, name):
        check_slot(slot)
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_]{3,24}", name),
                "Use 3–24 letters, digits or underscores for your character.")
        with self.transaction(True) as db:
            uid = self.session(db, token)["id"]
            existing = self.character(db,uid,slot)
            if existing is not None:
                require(existing.casefold()==name.casefold(),
                        "This slot already has a character name.",409)
                return dict(slot=slot,character_name=existing)
            try:
                db.execute("INSERT INTO characters(account,game,slot,name) VALUES(?,?,?,?)",
                           (uid,GAME,slot,name))
            except sqlite3.IntegrityError:
                raise Problem(409,"That character name is taken.") from None
            return dict(slot=slot,character_name=name)

    def cartridge_slots(self, token):
        with self.transaction() as db:
            account = self.session(db, token)
            return dict(identity(), name=account["name"],
                        slots=[dict(meta(self.head(db,account["id"],slot)),slot=slot,
                                    character_name=self.character(db,account["id"],slot))
                               for slot in SLOTS])

    def open_slot(self, token, slot):
        check_slot(slot)
        with self.transaction(True) as db:
            uid = self.session(db, token)["id"]
            name = self.character(db,uid,slot)
            require(name is not None,"Choose a character name first.",409)
            head = self.head(db, uid, slot)
            image = self.checked_bytes(self.row(db,uid,slot,head["rev"])) if head else None
            lease = secrets.token_hex(16)
            db.execute("INSERT OR REPLACE INTO cartridge_leases VALUES(?,?,?,?,?)",
                       (uid,fingerprint(token),lease,GAME,slot))
            result = dict(identity(), slot=slot, lease=lease, character_name=name, **meta(head),
                          image=base64.b64encode(image).decode("ascii") if image is not None else None)
        return result

    def authorize(self, db, token, slot, lease):
        check_slot(slot)
        check_id(lease,"slot lease")
        uid = self.session(db,token)["id"]
        active = db.execute("SELECT * FROM cartridge_leases WHERE account=?",(uid,)).fetchone()
        require(active and (active["session"],active["game"],active["slot"],active["lease"]) ==
                (fingerprint(token),GAME,slot,lease),
                "Slot session changed. Close the client and sign in again.",409)
        return uid

    def cartridge_status(self, token, slot, lease):
        with self.transaction() as db:
            uid = self.authorize(db,token,slot,lease)
            head = self.head(db,uid,slot)
            result = dict(slot=slot, **meta(head))
            if result.get("trade_completed"):
                row = self.row(db,uid,slot,head["rev"])
                result["source_revision"] = row["source_rev"]
                result["image"] = base64.b64encode(self.checked_bytes(row)).decode("ascii")
            return result

    @staticmethod
    def insert(db,uid,slot,revision,rid,action,image,source=None,reason=None):
        digest = validate_image(image)
        db.execute("""INSERT INTO cartridge_journal
                    (account,game,slot,rev,at,request_id,action,source_rev,reason,format,sha256,snapshot)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (uid,GAME,slot,revision,stamp(),rid,action,source,reason,FORMAT,digest,image))

    def checkpoint(self, token, slot, lease, base, request_id, game, format, sha256, image):
        check_base(base)
        check_id(request_id,"request ID")
        require(game==GAME and format==FORMAT,"Wrong game or save format.")
        payload = decode_image(image)
        require(sha256==hashlib.sha256(payload).hexdigest(),"SRAM checksum mismatch.")
        # Authentication, optimistic concurrency, idempotency and commit share one lock.
        with self.transaction(True) as db:
            uid = self.authorize(db,token,slot,lease)
            prior = db.execute("SELECT * FROM cartridge_journal WHERE account=? AND request_id=?",
                               (uid,request_id)).fetchone()
            if prior:
                require((prior["game"],prior["slot"],prior["rev"],prior["action"],prior["sha256"],
                         prior["snapshot"])==(GAME,slot,base+1,"save",sha256,payload),
                        "Request ID already used for different data.",409)
                result = dict(slot=slot, request_id=request_id, replay=True, **meta(prior))
            else:
                head = self.head(db,uid,slot)
                require(base==(head["rev"] if head else 0),
                        "Save revision changed. Close and reload the server slot.",409)
                require(not head or head["sha256"]!=sha256,"Checkpoint is unchanged.",409)
                self.insert(db,uid,slot,base+1,request_id,"save",payload)
                result = dict(slot=slot,request_id=request_id,replay=False,**meta(self.head(db,uid,slot)))
        return result

    def cartridge_history(self,name,slot):
        check_slot(slot)
        with self.transaction() as db:
            uid = self.user_id(db,name)
            rows = db.execute("SELECT rev,at,action,sha256,request_id,source_rev,reason "
                              "FROM cartridge_journal WHERE account=? AND game=? AND slot=? ORDER BY rev",
                              (uid,GAME,slot)).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def revoke(db,uid):
        db.execute("DELETE FROM cartridge_leases WHERE account=?",(uid,))
        db.execute("DELETE FROM sessions WHERE account=?",(uid,))

    def import_cartridge(self,name,slot,image,reason):
        check_slot(slot)
        self.check_reason(reason)
        validate_image(image)
        with self.transaction(True) as db:
            uid = self.user_id(db,name)
            require(self.head(db,uid,slot) is None,"Import is only allowed into an empty slot.",409)
            self.insert(db,uid,slot,1,secrets.token_hex(16),"import",image,reason=reason)
            self.revoke(db,uid)
            result = meta(self.head(db,uid,slot))
        return result

    @staticmethod
    def check_reason(reason):
        require(isinstance(reason,str) and reason.isprintable() and 3<=len(reason.strip())<=180,
                "Give a brief support reason.")

    def restore_cartridge(self,name,slot,source,expected,reason):
        check_slot(slot)
        check_base(expected)
        require(type(source) is int and 1<=source<expected,"Select an earlier revision.")
        self.check_reason(reason)
        with self.transaction(True) as db:
            uid = self.user_id(db,name)
            head = self.head(db,uid,slot)
            require(head and expected==head["rev"],"Check the latest revision first.",409)
            earlier = self.row(db,uid,slot,source)
            require(earlier,"Revision not found.",404)
            self.insert(db,uid,slot,expected+1,secrets.token_hex(16),"restore",
                        self.checked_bytes(earlier),source,reason)
            self.revoke(db,uid)
            result = meta(self.head(db,uid,slot))
        return result
