"""Run with python -m unittest -v. Only temporary databases and loopback sockets."""
import http.client
import json
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from store import GAME, Store, Problem
from save_probe import verify

HERE = Path(__file__).resolve().parent
# Deliberately crash a CHILD process in the interval after INSERT and before COMMIT.
CRASH_CHILD = """
import os, sys
from store import Store
from server import LocalServer
original = Store.append
def interrupted(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(37)
Store.append = staticmethod(interrupted)
s = LocalServer(sys.argv[1], 0)
print('Open',s.url,flush=True)
s.serve_forever()
"""


def cmd(action="create", slot=1, base=0, request_id=None):
    return dict(action=action, slot=slot, base=base, request_id=request_id or secrets.token_hex(16))


class Probe(unittest.TestCase):
    def test_binary_api_and_restart(self):
        verify(secrets.token_bytes(65536))

    def test_binary_api_at_size_limit(self):
        verify(secrets.token_bytes(131072))


class Lab(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.sqlite3"
        self.pw = secrets.token_urlsafe(24)
        self.account = {"name": "FieldTester", "password": self.pw}
        self.proc = None
        self.addCleanup(self.stop)
        self.boot()
        self.token = self.api("register", self.account)["token"]

    def boot(self, crash=False):
        args = (["-c", CRASH_CHILD, str(self.db)] if crash else
                ["server.py", "--no-browser", "--port", "0", "--db", str(self.db)])
        self.proc = subprocess.Popen([sys.executable, "-u", *args], cwd=HERE,
                                     stdout=subprocess.PIPE, text=True)
        for _ in range(4):
            line = self.proc.stdout.readline()
            if line.startswith("Open http://127.0.0.1:"):
                self.port = int(line.strip().rsplit(":", 1)[1])
                return
        self.fail("Local server failed to start.")

    def stop(self):
        if self.proc:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=8)
            self.proc.stdout.close()
            self.proc = None

    def api(self, path, data=None, status=200, token=None, **headers):
        headers["Content-Type"] = "application/json"
        if token is None:
            token = getattr(self, "token", "")
        if token:
            headers["Authorization"] = "Bearer " + token
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)) as conn:
            conn.request("GET" if data is None else "POST", "/api/" + path,
                         None if data is None else json.dumps(data), headers=headers)
            response = conn.getresponse()
            body = json.loads(response.read())
            self.assertEqual(status, response.status, body.get("error"))
            return body

    def snapshot(self, slot=1):
        return self.api("saves")["slots"][slot-1]

    def test_slots_are_independent_and_numbered_1_to_3(self):
        report = self.api("saves")
        self.assertEqual(report["game"], GAME)
        self.assertEqual([s["slot"] for s in report["slots"]], [1, 2, 3])
        for n in (1, 2, 3):
            self.api("action", cmd(slot=n))
        for n in (0, 4, -1, True, 1.0, "1"):
            self.api("action", cmd(slot=n), 400)
        self.api("action", cmd("buy", 2, 1))
        self.api("action", cmd("travel", 3, 1))
        self.assertEqual([s["state"]["zenny"] for s in self.api("saves")["slots"]], [1000, 900, 1000])
        self.assertNotEqual(self.snapshot()["state"]["location"], self.snapshot(3)["state"]["location"])
        self.api("action", cmd("create", 1, 1), 409)

    def test_user_isolation_and_session_takeover(self):
        self.api("action", cmd())
        second = self.api("register", dict(self.account, name="Other"))["token"]
        self.assertIsNone(self.api("saves", token=second)["slots"][0]["state"])
        self.api("register", dict(self.account, name="fieldtester"), 409)
        self.api("login", dict(self.account, password="AnIncorrectTestPW"), 401)
        self.api("saves", token="", status=401)
        later = self.api("login", dict(self.account, name="fieldtester"))["token"]
        self.api("action", cmd("buy", base=1), 401)
        self.assertEqual(self.api("saves", token=later)["slots"][0]["revision"], 1)
        self.api("logout", {}, token=later)
        self.api("saves", token=later, status=401)
        self.api("saves", token=second)
        self.assertNotIn(self.pw.encode(), self.db.read_bytes())
        self.assertNotIn(second.encode(), self.db.read_bytes())

    def test_expiry_and_invalid_input(self):
        self.api("register", {"name":"OK_name", "password":"short"}, 400)
        self.api("action", cmd("buy"), 409)
        self.api("action", cmd(request_id="invalid"), 400)
        self.api("action", cmd(base=True), 400)
        self.api("action", cmd() | {"zenny":9000}, 400)
        self.api("action", cmd() | {"account":1}, 400)
        self.api("action", cmd("refund"), 400)
        self.api("refund", {}, 404)
        self.api("checkpoint/1", {}, 404)
        self.api("saves", status=403, Origin="https://example.invalid")
        self.api("saves", status=403, Host="example.invalid")
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE sessions SET expires=0")
            db.commit()
        self.api("saves", status=401)

    def test_crash_mid_save_rolls_back(self):
        self.api("action", cmd())
        self.stop()
        self.boot(crash=True)
        order = cmd("buy", base=1)
        with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
            self.api("action", order)
        self.assertEqual(self.proc.wait(timeout=8), 37)
        self.stop()
        self.boot()
        self.assertEqual(self.snapshot()["revision"], 1)
        self.assertEqual(self.snapshot()["state"]["zenny"], 1000)
        self.assertFalse(self.api("action", order)["replay"])
        self.assertEqual(self.snapshot()["state"]["zenny"], 900)

    def test_disconnect_after_commit_and_process_restart(self):
        self.api("action", cmd())
        order = cmd("buy", base=1)
        with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
            self.api("action", order, **{"X-Test-Lose-Reply":"1"})
        self.stop()
        self.boot()
        self.assertEqual(self.snapshot()["state"]["zenny"], 900)
        recovered = self.api("action", order)
        self.assertTrue(recovered["replay"])
        self.assertEqual(recovered["receipt"]["revision"], 2)
        self.assertEqual(self.snapshot()["state"]["supplies"], 1)
        self.assertEqual(len(self.snapshot()["history"]), 2)

    def test_racing_duplicate_requests(self):
        self.api("action", cmd())
        order = cmd("buy", base=1)
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda _: self.api("action", order), range(8)))
        self.assertEqual(sum(not r["replay"] for r in replies), 1)
        self.assertEqual(self.snapshot()["state"]["zenny"], 900)
        self.api("action", dict(order, action="travel"), 409)
        self.api("action", dict(order, slot=2), 409)
        self.api("action", dict(order, base=2), 409)
        self.api("action", cmd("buy", base=1), 409)
        self.assertEqual(self.snapshot()["revision"], 2)

    def test_racing_different_requests(self):
        self.api("action", cmd())
        def try_buy(i):
            try:
                return Store(self.db).apply(self.token, **cmd("buy", base=1))["receipt"]["revision"]
            except Problem as e:
                return e.status
        with ThreadPoolExecutor(max_workers=4) as pool:
            answers = sorted(pool.map(try_buy, range(4)))
        self.assertEqual(answers, [2, 409, 409, 409])
        self.assertEqual(self.snapshot()["state"]["supplies"], 1)

    def test_no_overspending_and_full_history(self):
        self.api("action", cmd())
        for i in range(1, 11):
            self.api("action", cmd("buy", base=i))
        self.api("action", cmd("buy", base=11), 409)
        self.assertEqual(self.snapshot()["state"]["zenny"], 0)
        self.assertEqual(len(self.snapshot()["history"]), 10)
        self.assertEqual(len(Store(self.db).history("FieldTester", 1)), 11)

    def test_operator_corrections_preserve_other_progress_and_old_receipts(self):
        self.api("action", cmd())
        order = cmd("buy", base=1)
        first = self.api("action", order)
        self.api("action", cmd("drop", base=2))
        self.api("action", cmd("travel", base=3))
        s = Store(self.db)
        author = "FieldTester"
        for kind, source, head in [("refund", 1, 4), ("refund", 2, 3), ("relocate", 8, 4)]:
            with self.assertRaises(Problem):
                s.correct(author, 1, kind, source, head, "Wrong revision")
        s.correct(author, 1, "refund", 2, 4, "Test charge reversed")
        with self.assertRaises(Problem):
            s.correct(author, 1, "refund", 2, 5, "Second attempt")
        after = self.snapshot()["state"]
        self.assertEqual(after, {"zenny":1000,"location":"Relay station","story":1,"earned":1,"supplies":0})
        self.assertEqual(self.api("action", order)["receipt"], first["receipt"])
        s.correct(author, 1, "relocate", 1, 5, "Move to earlier location")
        self.assertEqual(self.snapshot()["state"], dict(after, location="Home terminal"))
        self.assertEqual(s.history(author, 1)[4]["reason"], "Test charge reversed")
        self.assertNotIn("reason", self.snapshot()["history"][1])

    def test_live_backup_omits_sessions(self):
        self.api("action", cmd())
        s = Store(self.db)
        target = self.db.parent / "copy.sqlite3"
        s.backup(target)
        with self.assertRaises(FileExistsError):
            s.backup(target)
        b = Store(target)
        with self.assertRaises(Problem):
            b.summary(self.token)
        self.api("action", cmd("travel", base=1))
        fresh = b.authenticate("fieldtester", self.pw)
        self.assertEqual(b.summary(fresh)["slots"][0]["revision"], 1)
        self.assertEqual(self.snapshot()["revision"], 2)

    def test_binary_checkpoint_storage_roundtrip(self):
        # Generated bytes only. The web reader must not parse a different format.
        s = Store(self.db)
        data = secrets.token_bytes(65536)
        with s.transaction(True) as db:
            uid = s.user_id(db, "FieldTester")
            s.append(db, uid, 1, 1, secrets.token_hex(16), "fixture", data, fmt="binary-probe")
        with s.transaction() as db:
            self.assertEqual(s.rows(db, uid, 1)[0]["snapshot"], data)
        self.api("saves", status=409)

    def test_interface_assets_and_controls(self):
        html = (HERE / "ui/index.html").read_text(encoding="utf-8")
        js = (HERE / "ui/lab.js").read_text(encoding="utf-8")
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertFalse(set(re.findall(r'\$\("([^"]+)"\)', js)) - set(ids))
        for path, status in [("/", 200), ("/style.css", 200), ("/lab.js", 200),
                             ("/data/local.sqlite3", 404), ("/support.py", 404)]:
            with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
                conn.request("GET", path)
                resp = conn.getresponse()
                self.assertEqual(resp.status, status)
                self.assertEqual(resp.getheader("Cache-Control"), "no-store")
                self.assertGreater(len(resp.read()), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
