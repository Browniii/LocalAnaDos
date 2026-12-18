"""
Online-play tests: friend accounts, the host key, GM login and scoping, bans, friend pack.
Runs its own server on port 10041 with online mode on. config.json, data/save.json and data/host_key.txt
are backed up and restored; accounts live in a temporary folder, so real accounts are never touched.
  python tools/test_online.py
"""
import http.cookiejar
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import uvicorn  # noqa: E402
from server.config import CONFIG_PATH, SAVE_PATH, load_config, save_config  # noqa: E402

PORT = 10041
BASE = f"http://127.0.0.1:{PORT}"
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + ("" if cond else f"  -> {str(detail)[:300]}"))


class Client:
    def __init__(self, headers=None):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.jar),
                                              NoRedirect())
        self.headers = headers or {}

    def call(self, method, path, body=None, headers=None, raw=False):
        h = {"Content-Type": "application/json", **self.headers, **(headers or {})}
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
        try:
            with self.op.open(req, timeout=20) as r:
                b = r.read()
                return r.status, (b if raw else json.loads(b or b"{}"))
        except urllib.error.HTTPError as e:
            b = e.read()
            try:
                return e.code, json.loads(b or b"{}")
            except ValueError:
                return e.code, b


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def main():
    backups = {}
    key_path = os.path.join(os.path.dirname(SAVE_PATH), "host_key.txt")
    for p in (CONFIG_PATH, SAVE_PATH, key_path):
        if os.path.exists(p):
            backups[p] = p + ".online_test_bak"
            shutil.copy2(p, backups[p])
    tmp = tempfile.mkdtemp(prefix="lad_online_")
    server = None
    try:
        cfg = load_config()
        cfg["online"] = {**cfg.get("online", {}), "enabled": True, "allow_registration": True, "friends_gm": "own"}
        save_config(cfg)
        from server.app import create_app
        app = create_app(data_dir=tmp)
        store = app.state.accounts
        key = store.host_key
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
        threading.Thread(target=server.run, daemon=True).start()
        for _ in range(80):
            if server.started:
                break
            time.sleep(0.1)

        friend = Client()                                    # no host key = a friend's PC
        host = Client({"X-LocalAnaDos-Host-Key": key})       # the host's own proxy adds this
        host_uuid = store.host_save.data["player"]["uuid"]
        host_dvs0 = store.host_save.data["player"]["dvs"]

        st, d = friend.call("GET", "/healthz")
        check("healthz reports online", st == 200 and d.get("online") is True, d)

        # --- account web page: sign-up needs the invite code ---
        invite = store.invite_code()
        web = Client()
        st, page = web.call("GET", "/", raw=True)
        check("account page is public", st == 200 and b"Create account" in page, st)
        st, d = web.call("POST", "/account/api/register", {"email": "Alice@Example.com", "password": "pw123456", "invite": "WRONG-CODE"})
        check("wrong invite code refused", st == 400 and "invite" in d.get("error", "").lower(), d)
        st, d = web.call("POST", "/account/api/register", {"email": "bob", "password": "short", "invite": invite})
        check("too-short password refused", st == 400 and "8" in d.get("error", ""), d)
        st, d = web.call("POST", "/account/api/register", {"email": "Alice@Example.com", "password": "pw123456", "invite": invite.lower()})
        check("sign-up with invite creates account and signs in", st == 200 and any(c.name == "lad_gm" for c in web.jar), d)
        st, d = web.call("GET", "/account/api/status")
        check("account page shows the signed-in account", (d.get("me") or {}).get("email") == "alice@example.com", d)
        st, d = web.call("POST", "/account/api/login", {"email": "alice@example.com", "password": "pw123456"},
                         headers={"Origin": "http://evil.example"})
        check("cross-site account POST blocked", st == 403, d)

        # --- in-game login (launcher login shape: {token, error}) ---
        st, d = friend.call("POST", "/api/login", {"email": "dave@example.com", "password": "pw123456"})
        check("in-game login with unknown email does not create an account", d.get("token") == "" and "invite" in d.get("error", ""), d)
        st, d = friend.call("POST", "/api/login", {"email": "alice@example.com", "password": "pw123456"})
        tok = d.get("token", "")
        check("friend logs in in-game with the web account", st == 200 and tok and d.get("error") == "", d)
        st, d = friend.call("POST", "/api/login", {"email": "alice@example.com", "password": "wrong!!!"})
        check("wrong password is refused with an error", d.get("token") == "" and "password" in d.get("error", "").lower(), d)
        st, d = friend.call("POST", "/api/login", {"email": "alice@example.com", "password": "pw123456"})
        check("same login again returns same token", d.get("token") == tok, d)

        st, d = friend.call("POST", "/apiext/check_exist_user", {"habbit_token": tok})
        a_uuid = d["ret"]["uuid"]
        check("check_exist_user maps token to friend uuid", a_uuid.startswith("f-") and a_uuid != host_uuid, d["ret"])
        st, d = friend.call("POST", "/api/join", {"uuid": a_uuid, "lang": "en", "habbit_token": tok})
        check("join answers as the friend", d["ret"]["uuid"] == a_uuid and d["player"]["uuid"] == a_uuid, d.get("ret"))
        st, d = Client().call("GET", f"/api/player/{a_uuid}")
        check("player id without the account token is refused", d.get("status", {}).get("status") == 401 and d.get("player") is None, d)
        st, d = Client({"API-TOKEN": "guessed-token"}).call("GET", f"/api/player/{a_uuid}")
        check("player id with a wrong token is refused", d.get("status", {}).get("status") == 401, d)
        friend.headers["API-TOKEN"] = tok  # the game sends UserDataManager.GetToken() = player.token on every call
        st, d = friend.call("POST", f"/api/player/{a_uuid}/add_currency", {"dvs_qty": 77, "doller_qty": 0})
        st, d = friend.call("GET", f"/api/player/{a_uuid}")
        a_dvs = d["player"]["dvs"]
        check("friend requests touch the friend's save", d["player"]["uuid"] == a_uuid, d.get("player"))
        check("host save untouched by friend", store.host_save.data["player"]["dvs"] == host_dvs0)
        check("friend save written to its own folder", os.path.exists(os.path.join(tmp, "accounts", a_uuid, "save.json")))

        # --- host identity ---
        st, d = host.call("POST", "/api/login", {"email": "anything", "password": ""})
        check("host logs in with anything", d.get("token") == store.host_save.data["player"]["token"] and d.get("error") == "", d)
        st, d = host.call("GET", f"/api/player/{host_uuid}")
        check("host key reaches host save", d["player"]["uuid"] == host_uuid, d.get("player"))
        st, d = Client().call("GET", f"/api/player/{host_uuid}")
        check("host uuid without key gets guest, not host", d["player"]["uuid"] == "guest", d.get("player"))
        st, d = friend.call("POST", "/apiext/check_exist_user", {"habbit_token": store.host_save.data["player"]["token"]})
        check("host token without key gets guest", d["ret"]["uuid"] == "guest", d.get("ret"))
        st, d = friend.call("POST", "/api/login", {"email": "", "password": ""})
        check("friend blank login refused", d.get("token") == "" and d.get("error"), d)

        # --- payment page URLs use the address the client used ---
        st, d = friend.call("POST", f"/api/player/{a_uuid}/purchases/komoju/start", {"product_id": 0}, headers={"Host": "100.64.9.9:10035"})
        nu = d.get("ret", {}).get("next_url", "")
        check("payment page URL points at the server address", nu.startswith("http://100.64.9.9:10035/"), nu)

        # --- GM panel ---
        st, d = friend.call("GET", "/admin/api/gm/state")
        check("GM API needs login", st == 401, (st, d))
        st, _ = friend.call("GET", "/admin", raw=True)
        check("GM page redirects to login", st == 303)
        st, d = friend.call("POST", "/admin/api/auth/setup", {"email": "root", "password": "rootpw12", "key": "nope"})
        check("admin setup refused without host key", st == 403, d)
        st, d = host.call("GET", "/admin/api/gm/state")
        check("host key opens GM as host", st == 200 and d["player"]["uuid"] == host_uuid, st)

        admin = Client()
        st, _ = admin.call("GET", f"/admin?key={key}", raw=True)
        check("Open-AdminPanel ?key= signs the host in", st == 303 and any(c.name == "lad_gm" for c in admin.jar))
        st, d = admin.call("POST", "/admin/api/accounts/create", {"email": "root", "password": "rootpw12", "host": True})
        check("host creates its admin login", st == 200 and d.get("ok"), d)
        st, d = admin.call("GET", "/admin/api/gm/state", headers={"X-GM-Account": a_uuid})
        check("admin edits a friend's save via X-GM-Account", st == 200 and d["player"]["uuid"] == a_uuid, d.get("player"))
        st, d = admin.call("POST", "/admin/api/gm/player", {"dvs": 4242}, headers={"X-GM-Account": a_uuid})
        check("admin grant lands in friend's save", store.save_for(store.get("alice@example.com")).data["player"]["dvs"] == 4242
              and store.host_save.data["player"]["dvs"] == host_dvs0)
        st, d = admin.call("GET", "/admin/api/accounts")
        check("admin lists accounts", st == 200 and {a["email"] for a in d["accounts"]} >= {"alice@example.com", "root"}, d)

        alice = Client()
        st, d = alice.call("POST", "/admin/api/auth/login", {"email": "alice@example.com", "password": "bad"})
        check("GM login wrong password refused", st == 401, d)
        st, d = alice.call("POST", "/admin/api/auth/login", {"email": "alice@example.com", "password": "pw123456"})
        check("friend logs in to GM with game login", st == 200, d)
        st, d = alice.call("GET", "/admin/api/gm/state", headers={"X-GM-Account": ""})
        check("friend GM sees own save", st == 200 and d["player"]["uuid"] == a_uuid, d.get("player"))
        st, d = alice.call("GET", "/admin/api/gm/state", headers={"X-GM-Account": "bogus"})
        check("friend can't switch to another save", d["player"]["uuid"] == a_uuid)
        for path in ("/admin/api/accounts", "/admin/api/online", "/admin/api/traffic", "/admin/classic"):
            st, _ = alice.call("GET", path, raw=True)
            check(f"friend blocked from {path}", st == 403, st)
        st, d = alice.call("POST", "/admin/api/gm/sandbox", {"free_gacha": False})
        check("friend can't change server sandbox", st == 403, d)

        # --- friend pack ---
        st, z = admin.call("GET", "/admin/api/online/friend_pack?address=100.64.1.2:10035", raw=True)
        names, sj = [], {}
        if st == 200:
            zf = zipfile.ZipFile(io.BytesIO(z))
            names = zf.namelist()
            sj = json.loads(zf.read("LocalAnaDos-Friend/server.json"))
        check("friend pack has patcher + addon + address", st == 200 and sj.get("server") == "100.64.1.2:10035"
              and "LocalAnaDos-Friend/Join-LocalAnaDos.ps1" in names and "LocalAnaDos-Friend/proxy_redirect.py" in names, names)
        check("friend pack has no game files", all(n.endswith((".ps1", ".bat", ".txt", ".py", ".json")) for n in names), names)

        # --- connect download from the account page ---
        st, z = web.call("GET", "/downloads/connect", raw=True, headers={"Host": "100.64.7.7:10035"})
        cj = {}
        if st == 200:
            zf = zipfile.ZipFile(io.BytesIO(z))
            cj = json.loads(next(zf.read(n) for n in zf.namelist() if n.endswith("server.json")))
        check("connect download points at the address the page was opened with", cj.get("server") == "100.64.7.7:10035", cj)
        st, d = web.call("POST", "/account/api/password", {"current": "pw123456", "new": "newpass99"})
        check("password change works", st == 200, d)
        st, d = friend.call("POST", "/api/login", {"email": "alice@example.com", "password": "newpass99"})
        check("new password works in-game", d.get("token") == tok, d)
        st, d = web.call("POST", "/account/api/password", {"current": "newpass99", "new": "pw123456"})
        st, _ = alice.call("GET", "/admin/api/gm/state")
        check("password change signs out the account's other sessions", st == 401, st)
        alice.call("POST", "/admin/api/auth/login", {"email": "alice@example.com", "password": "pw123456"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(BASE + "/", timeout=10) as r:
            hd = r.headers
        check("account page sends anti-framing and no-cache headers",
              hd.get("X-Frame-Options") == "DENY" and hd.get("Cache-Control") == "no-store" and hd.get("X-Content-Type-Options") == "nosniff", dict(hd))

        # --- ban / registration / delete ---
        admin.call("POST", "/admin/api/accounts/update", {"email": "alice@example.com", "banned": True})
        st, d = friend.call("POST", "/api/login", {"email": "alice@example.com", "password": "pw123456"})
        check("disabled account can't log in", d.get("token") == "" and "disabled" in d.get("error", ""), d)
        st, d = friend.call("GET", f"/api/player/{a_uuid}")
        check("disabled account's uuid gets guest", d["player"]["uuid"] == "guest")
        st, d = alice.call("GET", "/admin/api/gm/state")
        check("disabled account signed out of GM", st == 401, st)
        admin.call("POST", "/admin/api/online", {"allow_registration": False})
        st, d = Client().call("POST", "/account/api/register", {"email": "carol", "password": "pw123456", "invite": invite})
        check("registration off refuses sign-up even with the invite", st == 400 and d.get("error"), d)
        st, d = admin.call("POST", "/admin/api/accounts/delete", {"email": "alice@example.com"})
        check("delete moves save to _deleted", st == 200 and "_deleted" in d.get("moved_to", "") and os.path.isdir(d["moved_to"]), d)
        st, d = admin.call("POST", "/admin/api/accounts/delete", {"email": "root"})
        check("host account can't be deleted", st == 400, d)

        # --- lockout: repeated wrong passwords lock the account ---
        admin.call("POST", "/admin/api/accounts/create", {"email": "erin", "password": "erinpass1"})
        for _ in range(8):
            friend.call("POST", "/api/login", {"email": "erin", "password": "guess-guess"})
        st, d = friend.call("POST", "/api/login", {"email": "erin", "password": "erinpass1"})
        check("8 wrong passwords lock the account for a while", d.get("token") == "" and "Too many" in d.get("error", ""), d)
        store.failures.clear()

        # --- offline mode: everything is the host again ---
        admin.call("POST", "/admin/api/online", {"enabled": False})
        st, d = friend.call("GET", f"/api/player/{host_uuid}")
        check("offline: requests without key are the host", d["player"]["uuid"] == host_uuid, d.get("player"))
    finally:
        if server:
            server.should_exit = True
            time.sleep(0.5)
        for p, b in backups.items():
            shutil.move(b, p)
        shutil.rmtree(tmp, ignore_errors=True)
    n_ok = sum(1 for _, ok in results if ok)
    print(f"\n{n_ok}/{len(results)} online checks passed")
    return 0 if n_ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
