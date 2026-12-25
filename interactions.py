"""Authenticated player invitations and revision-checked chip exchange."""
import os
from urllib.parse import urlsplit
import secrets
import threading
import time

from presence import TTL, NEAR
from store import GAME, Problem, fingerprint, require
from chat import restriction
from chip_inventory import Catalog
from saves import load_rom
from trade_save import saved_head

PROTOCOL = 6
INVITE_TTL = 30
PREVIEW_TTL = 120
READY_TTL = 2.5
COOLDOWN = 3
BATTLE_PREPARE_TTL = 90
BATTLE_TTL = 1200
BATTLE_HEARTBEAT = 8


class Interactions:
    def __init__(self, store, presence):
        self.store = store
        self.presence = presence
        self.lock = threading.Lock()
        self.ready = {}
        self.pending = {}
        self.notices = {}
        self.last_offer = {}
        self.local_pvp = os.environ.get("BNONLINE_LOCAL_PVP") == "1"
        self.matchmaking = os.environ.get("BNONLINE_MATCHMAKING_URL", "").strip()
        if self.matchmaking:
            endpoint = urlsplit(self.matchmaking)
            if (not endpoint.hostname or endpoint.username is not None or
                    endpoint.password is not None or endpoint.fragment or
                    (endpoint.scheme != "wss" and not
                     (endpoint.scheme == "ws" and endpoint.hostname in ("127.0.0.1", "localhost", "::1")))):
                raise ValueError("Matchmaking requires WSS (or loopback WS for testing).")
            if endpoint.port is not None and not 1 <= endpoint.port <= 65535:
                raise ValueError("Invalid matchmaking port.")
        if self.local_pvp and self.matchmaking:
            raise ValueError("Choose either local PvP or matchmaking, not both.")
        path = os.environ.get("BNONLINE_TRADE_ROM")
        self.catalog = Catalog(load_rom(path)) if path else None
        print("Chip settlement:", "enabled (Standard chips)" if self.catalog else
              "disabled; set BNONLINE_TRADE_ROM to the verified US Gregar ROM", flush=True)

    @staticmethod
    def blocked(db, a, b):
        return db.execute(
            "SELECT 1 FROM chat_blocks WHERE (account=? AND blocked=?) "
            "OR (account=? AND blocked=?)", (a, b, b, a)).fetchone() is not None

    def finish(self, invite, reason, now):
        self.pending.pop(invite["id"], None)
        for side in ("sender", "recipient"):
            uid, key, name = invite[side]
            self.notices[uid] = (key, now + 8, reason)

    def available(self, uid, live, poses, now):
        entry = poses.get(uid)
        return (uid in live and entry is not None and entry[1] == live[uid]
                and now - entry[0] < TTL
                and self.ready.get(uid, (None, 0))[0] == live[uid]
                and now - self.ready[uid][1] < READY_TTL)

    def eligible(self, db, a, b, live, poses, now):
        if not (self.available(a, live, poses, now)
                and self.available(b, live, poses, now)):
            return False
        pa, pb = poses[a][2], poses[b][2]
        return ((pa["group"], pa["number"]) == (pb["group"], pb["number"])
                and max(abs(pa["x"] - pb["x"]), abs(pa["y"] - pb["y"])) <= NEAR
                and not self.blocked(db, a, b)
                and not restriction(db, a, "mute")
                and not restriction(db, b, "mute"))

    def active(self, uid):
        return next((v for v in self.pending.values()
                     if uid in (v["sender"][0], v["recipient"][0])), None)

    def confirm(self, db, uid, slot, invite, action):
        require(self.catalog is not None, "Trading disabled on this server.", 409)
        require(set(action) == {"action", "id", "generation", "revision", "sha256"},
                "Invalid confirmation fields.")
        require(type(action["generation"]) is int and action["generation"] == invite["generation"],
                "Offer changed. Review both offers again.", 409)
        require(type(action["revision"]) is int and action["revision"] > 0
                and isinstance(action["sha256"], str) and len(action["sha256"]) == 64,
                "Save in game before trading.", 409)
        a, b = invite["sender"][0], invite["recipient"][0]
        other = b if uid == a else a
        offers = invite["offers"]
        require(a in offers and b in offers, "Both players must offer a chip.", 409)
        confirmed = invite["confirmed"]
        reference = (action["revision"], action["sha256"])
        try:
            # Confirm only against the caller's current acknowledged checkpoint.
            pack = saved_head(self.store, db, uid, slot, reference, self.catalog)
            incoming = pack.exchange(offers[uid], offers[other])
            if other not in confirmed:
                confirmed[uid] = reference
                return False
            # BEGIN IMMEDIATE, both current leases, exact same offer generation
            # and checkpoint revisions: no save can interleave the two writes.
            other_slot = db.execute("SELECT slot FROM cartridge_leases WHERE account=?",
                                    (other,)).fetchone()["slot"]
            other_reference = confirmed[other]
            other_pack = saved_head(self.store, db, other, other_slot, other_reference, self.catalog)
            other_image = other_pack.exchange(offers[other], offers[uid])
            reason = "trade:" + invite["id"]
            self.store.insert(db, uid, slot, reference[0]+1, secrets.token_hex(16),
                              "save", incoming, reference[0], reason)
            self.store.insert(db, other, other_slot, other_reference[0]+1, secrets.token_hex(16),
                              "save", other_image, other_reference[0], reason)
            return True
        except (ValueError, Problem) as exc:
            confirmed.clear()
            if isinstance(exc, Problem):
                raise
            raise Problem(409, str(exc)) from None

    def call(self, token, slot, lease, ready, action):
        require(type(ready) is bool, "Invalid interaction availability.")
        require(action is None or isinstance(action, dict), "Invalid interaction action.")
        settling = action is not None and action.get("action") == "preview_confirm"
        completed = None
        with self.lock:
            with self.store.transaction(settling) as db:
                uid = self.store.authorize(db, token, slot, lease)
                key = (fingerprint(token), lease)
                now = time.monotonic()
                live = {r["account"]: (r["session"], r["lease"]) for r in db.execute(
                    "SELECT l.account,l.session,l.lease FROM cartridge_leases l "
                    "JOIN sessions s ON s.account=l.account AND s.fingerprint=l.session "
                    "WHERE l.game=? AND s.expires>? AND NOT EXISTS ("
                    "SELECT 1 FROM chat_restrictions c WHERE c.account=l.account "
                    "AND c.kind='ban' AND (c.expires IS NULL OR c.expires>?))",
                    (GAME, int(time.time()), int(time.time())))}
                with self.presence.lock:
                    poses = dict(self.presence.entries)
                self.ready = {u: e for u, e in self.ready.items()
                              if live.get(u) == e[0] and now - e[1] < READY_TTL}
                self.notices = {u: e for u, e in self.notices.items()
                                if live.get(u) == e[0] and now < e[1]}
                self.last_offer = {u: e for u, e in self.last_offer.items()
                                   if live.get(u) == e[0] and now - e[1] < COOLDOWN}
                if ready:
                    self.ready[uid] = (key, now)
                else:
                    self.ready.pop(uid, None)
                for invite in list(self.pending.values()):
                    a, ak, _ = invite["sender"]
                    b, bk, _ = invite["recipient"]
                    if invite.get("battle"):
                        if uid in (a, b):
                            invite["seen"][uid] = now
                        if (now >= invite["expires"] or live.get(a) != ak or live.get(b) != bk
                                or any(now - invite["seen"][u] > BATTLE_HEARTBEAT for u in (a, b))
                                or self.blocked(db, a, b)):
                            self.finish(invite, "Battle session closed.", now)
                        continue
                    if now >= invite["expires"]:
                        self.finish(invite, "Trade preview expired." if invite.get("preview") else "Invitation expired.", now)
                    elif live.get(a) != ak or live.get(b) != bk or not self.eligible(
                            db, a, b, live, poses, now) or (
                            poses[a][2]["group"], poses[a][2]["number"]) != invite["room"]:
                        self.finish(invite, "Trade preview closed: player unavailable." if invite.get("preview")
                                    else "Invitation cancelled: player unavailable.", now)

                if action is not None:
                    kind = action.get("action")
                    if kind == "invite":
                        require(set(action) == {"action", "kind", "target"}, "Invalid invitation.")
                        offer, target = action["kind"], action["target"]
                        require(offer in ("trade", "battle") and isinstance(target, str)
                                and 3 <= len(target) <= 24, "Invalid invitation.")
                        require(offer != "battle" or self.local_pvp or self.matchmaking,
                                "PvP is disabled on this server.", 409)
                        require(uid not in self.last_offer, "Wait before inviting again.", 409)
                        self.last_offer[uid] = (key, now)
                        require(self.active(uid) is None, "You already have an invitation.", 409)
                        other = next((u for u, e in poses.items()
                                      if u != uid and e[2]["name"].casefold() == target.casefold()
                                      and self.available(u, live, poses, now)), None)
                        require(other is not None and self.eligible(db, uid, other, live, poses, now),
                                "Player unavailable for invitations.", 409)
                        require(self.active(other) is None, "Player already has an invitation.", 409)
                        invite = dict(id=secrets.token_hex(16), kind=offer,
                                      sender=(uid, key, poses[uid][2]["name"]),
                                      recipient=(other, live[other], poses[other][2]["name"]),
                                      room=(poses[uid][2]["group"], poses[uid][2]["number"]),
                                      expires=now + INVITE_TTL, preview=False)
                        self.pending[invite["id"]] = invite
                        self.notices.pop(uid, None)
                        self.notices.pop(other, None)
                    elif kind in ("accept", "decline", "cancel"):
                        require(set(action) == {"action", "id"}, "Invalid invitation response.")
                        invite = self.active(uid)
                        require(invite is not None and not invite.get("preview") and not invite.get("battle")
                                and invite["id"] == action["id"],
                                "Invitation no longer active.", 409)
                        sender = invite["sender"][0] == uid
                        require(sender == (kind == "cancel"), "This is not your action.", 403)
                        if kind == "accept" and invite["kind"] == "trade":
                            invite["preview"] = True
                            invite["expires"] = now + PREVIEW_TTL
                            invite["offers"] = {}
                            invite["confirmed"] = {}
                            invite["generation"] = 0
                        elif kind == "accept" and invite["kind"] == "battle":
                            a, b = invite["sender"][0], invite["recipient"][0]
                            if self.matchmaking:
                                invite["link"] = "bno-" + secrets.token_hex(16)
                            else:
                                used = {v.get("port") for v in self.pending.values()}
                                port = next((p for p in range(24680, 24780) if p not in used), None)
                                require(port is not None, "All local battle ports are busy.", 409)
                                invite["port"] = port
                            invite.update(battle="prepare", refs={}, seen={a: now, b: now},
                                          expires=now + BATTLE_PREPARE_TTL)
                            print("PvP accepted:", invite["id"], flush=True)
                        else:
                            label = {"decline": "Invitation declined.",
                                     "cancel": "Invitation cancelled."}[kind]
                            self.finish(invite, label, now)
                    elif kind in ("battle_ready", "battle_close"):
                        fields = ({"action", "id", "revision", "sha256"}
                                  if kind == "battle_ready" else {"action", "id"})
                        require(set(action) == fields, "Invalid battle fields.")
                        invite = self.active(uid)
                        matches = (invite is not None and invite.get("battle") and
                                   invite["id"] == action["id"])
                        if kind == "battle_close":
                            # Either peer may close first. A duplicate close is
                            # successful without touching a newer interaction.
                            if matches:
                                self.finish(invite, "Battle session ended. Story save unchanged.", now)
                        else:
                            require(matches, "Battle no longer active.", 409)
                            require(type(action["revision"]) is int and action["revision"] > 0
                                    and isinstance(action["sha256"], str) and len(action["sha256"]) == 64,
                                    "A current server checkpoint is required.", 409)
                            head = self.store.head(db, uid, slot)
                            reference = (action["revision"], action["sha256"])
                            require(head is not None and (head["rev"], head["sha256"]) == reference,
                                    "Battle checkpoint is no longer current.", 409)
                            previous = invite["refs"].get(uid)
                            require(previous is None or previous == reference,
                                    "Battle checkpoint changed.", 409)
                            invite["refs"][uid] = reference
                            if len(invite["refs"]) == 2 and invite["battle"] == "prepare":
                                for u, ref in invite["refs"].items():
                                    other_slot = db.execute("SELECT slot FROM cartridge_leases WHERE account=?",
                                                            (u,)).fetchone()["slot"]
                                    other_head = self.store.head(db, u, other_slot)
                                    require(other_head is not None and
                                            (other_head["rev"], other_head["sha256"]) == ref,
                                            "A battle checkpoint changed.", 409)
                                invite["battle"] = "running"
                                invite["expires"] = now + BATTLE_TTL
                                print("Local PvP checkpoints verified:", invite["id"], flush=True)
                    elif kind in ("preview_offer", "preview_confirm", "preview_close"):
                        if kind != "preview_confirm":
                            fields = {"action", "id", "chip", "code"} if kind == "preview_offer" else {"action", "id"}
                            require(set(action) == fields, "Invalid preview fields.")
                        invite = self.active(uid)
                        require(invite is not None and invite.get("preview") and invite["id"] == action.get("id"),
                                "Trade no longer active.", 409)
                        if kind == "preview_close":
                            self.finish(invite, "Trade closed. No chips exchanged.", now)
                        elif kind == "preview_confirm":
                            if self.confirm(db, uid, slot, invite, action):
                                completed = invite
                        else:
                            chip, code = action["chip"], action["code"]
                            require(type(chip) is int and 1 <= chip < 320 and
                                    type(code) is int and 0 <= code <= 26, "Invalid preview chip.")
                            if self.catalog:
                                require(self.catalog.valid(chip, code) and
                                        self.catalog.records[chip]["category"] == "Standard",
                                        "Only valid Standard chips can be traded in this test.", 409)
                            choice = dict(chip=chip, code=code)
                            if choice != invite["offers"].get(uid):
                                invite["offers"][uid] = choice
                                invite["confirmed"].clear()
                                invite["generation"] += 1
                    else:
                        require(False, "Unknown interaction action.")

                invite = self.active(uid)
                public = preview = battle = None
                if invite:
                    outgoing = invite["sender"][0] == uid
                    other, _, player = invite["recipient" if outgoing else "sender"]
                    seconds = max(0, int(invite["expires"] - now + .99))
                    if invite.get("battle"):
                        battle = dict(id=invite["id"], player=player, seconds=seconds,
                                      phase=invite["battle"], reference=invite["refs"].get(uid),
                                      command=(invite["link"] if "link" in invite else
                                               f"/host {invite['port']}" if outgoing else
                                               f"/connect 127.0.0.1:{invite['port']}"),
                                      matchmaking=self.matchmaking if "link" in invite else "")
                    elif invite.get("preview"):
                        preview = dict(id=invite["id"], player=player, seconds=seconds,
                                       mine=invite["offers"].get(uid), theirs=invite["offers"].get(other),
                                       generation=invite["generation"],
                                       mine_confirmed=uid in invite["confirmed"],
                                       theirs_confirmed=other in invite["confirmed"],
                                       enabled=self.catalog is not None)
                    else:
                        public = dict(id=invite["id"], kind=invite["kind"], outgoing=outgoing,
                                      player=player, seconds=seconds)
                notice = self.notices.get(uid)
                result = dict(invite=public, preview=preview, battle=battle,
                              notice=notice[2] if notice and notice[0] == key else None)
            if completed:
                # Publish success only after SQLite has committed both checkpoints.
                message = "Trade complete. Synchronizing inventories."
                self.finish(completed, message, now)
                print("Chip trade committed:", completed["id"], flush=True)
                result = dict(invite=None, preview=None, battle=None, notice=message)
            return result
