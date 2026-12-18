"""
Accounts for friends who connect to this server over the network, GM-panel logins, and
per-request save selection.

How the game client identifies a player (decompiled, see CLAUDE_HANDOFF.md "Online"):
  ApiLauncherLogin  POST api/login               {email, password}         -> {token, error}
  ApiUserCheck      POST apiext/check_exist_user {habbit_token}            -> ret.uuid
  ApiLogin          POST api/join                {uuid, lang, habbit_token}
  ApiCreate         POST api/player/create       {name, habbit_token}
  everything else   /api/player/{uuid}/...
MainTitleScene.LauncherLoginComplete shows a dialog when "error" is non-empty, so a wrong
password can be refused in-game.

Who is the host?
  Offline mode (online.enabled false): every game request is the host, exactly like before.
  Online mode: the host's own mitmproxy adds X-LocalAnaDos-Host-Key (data/host_key.txt).
  Requests without it are friends. The address a request came from is never trusted, because a tunnel
  (playit, ngrok, cloudflared) running on the host makes remote traffic look like 127.0.0.1.
"""
import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .config import DATA_DIR, save_config
from .state import MasterDataCache, SaveManager

HOST_KEY_HEADER = "x-localanados-host-key"
GM_ACCOUNT_HEADER = "x-gm-account"
SESSION_COOKIE = "lad_gm"
SESSION_TTL = 7 * 24 * 3600
_EMAIL_RX = re.compile(r"^[^\s@]{1,64}@?[^\s@]{0,190}$")  # loose: the game UI accepts any string

DEFAULT_ONLINE = {
    "enabled": False,            # bind 0.0.0.0 and accept friends
    "bind": "0.0.0.0",
    "public_address": "",        # what friends type / what the friend pack points at, e.g. 100.64.1.2:10035
    "allow_registration": True,  # friends may create accounts (on the web page at http://<address>/)
    "invite_code": "",           # needed to create an account; made on first start, shown in the GM panel
    "ingame_registration": False,  # True: the first in-game login with a new email also creates an account
    "require_game_token": True,  # friends' game requests must carry their account's secret token (API-TOKEN)
    "github_repo": "",           # owner/name of the GitHub repo: the account page links its Releases for hosting
    "friends_gm": "own",         # "own": friends can use the GM panel on their own account; "none": admins only
    "min_password": 8,
}
GAME_TOKEN_HEADER = "api-token"  # ApiRequest.SetRequestHeader: UserDataManager.GetToken() = player.token
ACCOUNT_FAIL_WINDOW, ACCOUNT_FAIL_LIMIT = 900, 8   # per account: 8 wrong passwords in 15 min locks it 15 min
IP_FAIL_WINDOW, IP_FAIL_LIMIT = 300, 10            # per address: 10 failures in 5 min

current_save: contextvars.ContextVar[Optional[SaveManager]] = contextvars.ContextVar("current_save", default=None)
# Base URL the client used to reach us (friends: the host's address), for pages the game opens in a web view.
current_base: contextvars.ContextVar[str] = contextvars.ContextVar("current_base", default="")


def is_https(request: Any) -> bool:
    """Behind an HTTPS tunnel (cloudflared, Tailscale Funnel) session cookies must be Secure."""
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"


def online_cfg(cfg: Dict[str, Any]) -> Dict[str, Any]:
    o = dict(DEFAULT_ONLINE)
    o.update(cfg.get("online") or {})
    return o


def _hash_pw(password: str, salt: Optional[str] = None) -> Tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()
    return salt, h


class SaveProxy:
    """Stands in for the single SaveManager the routers were written against.
    Every attribute is looked up on the save selected for the current request."""

    def __init__(self, store: "AccountStore"):
        object.__setattr__(self, "_store", store)

    def _target(self) -> SaveManager:
        return current_save.get() or self._store.host_save

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._target(), name, value)


class AccountStore:
    def __init__(self, cfg: Dict[str, Any], master: MasterDataCache, host_save: SaveManager,
                 data_dir: Optional[str] = None):
        self.cfg = cfg
        self.master = master
        self.host_save = host_save
        self.data_dir = data_dir or DATA_DIR
        self.accounts_dir = os.path.join(self.data_dir, "accounts")
        self.path = os.path.join(self.data_dir, "accounts.json")
        self.lock = threading.RLock()
        self.saves: Dict[str, SaveManager] = {}
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.failures: Dict[str, List[float]] = {}
        os.makedirs(self.accounts_dir, exist_ok=True)
        self.host_key = self._load_host_key()
        self.db = self._load()
        self.guest_save = SaveManager(cfg, master, save_path=os.path.join(self.accounts_dir, "_guest", "save.json"),
                                      identity={"uuid": "guest", "token": "guest", "name": "Guest"})

    # ------------------------------------------------------------------ storage
    def _load_host_key(self) -> str:
        p = os.path.join(self.data_dir, "host_key.txt")
        if os.path.exists(p):
            k = open(p, encoding="utf-8").read().strip()
            if k:
                return k
        k = secrets.token_urlsafe(24)
        with open(p, "w", encoding="utf-8") as f:
            f.write(k)
        return k

    def _load(self) -> Dict[str, Any]:
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    d = json.load(f)
                d.setdefault("accounts", {})
                return d
            except Exception:
                shutil.copy2(self.path, self.path + f".corrupt-{int(time.time())}")
        return {"accounts": {}}

    def _write(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.db, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    @staticmethod
    def key(email: str) -> str:
        return (email or "").strip().lower()

    # ------------------------------------------------------------------ lookups
    def all(self) -> List[Dict[str, Any]]:
        return list(self.db["accounts"].values())

    def get(self, email: str) -> Optional[Dict[str, Any]]:
        return self.db["accounts"].get(self.key(email))

    def by_uuid(self, uuid: str) -> Optional[Dict[str, Any]]:
        if not uuid:
            return None
        for a in self.db["accounts"].values():
            if a["uuid"] == uuid:
                return a
        return None

    def by_token(self, token: str) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        for a in self.db["accounts"].values():
            if hmac.compare_digest(a["token"], token):
                return a
        return None

    def has_admin(self) -> bool:
        return any(a.get("role") == "admin" for a in self.db["accounts"].values())

    def save_for(self, acc: Optional[Dict[str, Any]]) -> SaveManager:
        if not acc:
            return self.guest_save
        if acc.get("host"):
            return self.host_save
        with self.lock:
            sm = self.saves.get(acc["uuid"])
            if sm is None:
                sm = SaveManager(self.cfg, self.master,
                                 save_path=os.path.join(self.accounts_dir, acc["uuid"], "save.json"),
                                 identity={"uuid": acc["uuid"], "token": acc["token"], "name": acc.get("display") or "Player"})
                self.saves[acc["uuid"]] = sm
            return sm

    # ------------------------------------------------------------------ mutation
    def create(self, email: str, password: str, role: str = "player", host: bool = False,
               display: str = "") -> Dict[str, Any]:
        k = self.key(email)
        o = online_cfg(self.cfg)
        if not k or not _EMAIL_RX.match(k):
            raise ValueError("Enter an email or user name.")
        if len(password or "") < int(o["min_password"]):
            raise ValueError(f"Password must be at least {o['min_password']} characters.")
        with self.lock:
            if k in self.db["accounts"]:
                raise ValueError("That account already exists.")
            if host and any(a.get("host") for a in self.db["accounts"].values()):
                raise ValueError("The host account already exists.")
            salt, h = _hash_pw(password)
            if host:
                p = self.host_save.data["player"]
                uuid, token = p["uuid"], p["token"]
            else:
                uuid, token = "f-" + secrets.token_hex(12), secrets.token_urlsafe(24)
            acc = {
                "email": k, "display": (display or k.split("@")[0])[:24], "salt": salt, "pw": h,
                "uuid": uuid, "token": token, "role": role if role in ("admin", "player") else "player",
                "host": bool(host), "banned": False, "created": int(time.time()), "last_login": 0, "last_ip": "",
            }
            self.db["accounts"][k] = acc
            self._write()
        self.save_for(acc)  # create the save now, so check_exist_user can answer with a uuid
        return acc

    def check_password(self, acc: Dict[str, Any], password: str) -> bool:
        _, h = _hash_pw(password or "", acc["salt"])
        return hmac.compare_digest(h, acc["pw"])

    def set_password(self, email: str, password: str) -> None:
        o = online_cfg(self.cfg)
        if len(password or "") < int(o["min_password"]):
            raise ValueError(f"Password must be at least {o['min_password']} characters.")
        with self.lock:
            acc = self.get(email)
            if not acc:
                raise ValueError("No such account.")
            acc["salt"], acc["pw"] = _hash_pw(password)
            self._write()
        self.drop_sessions(email)

    def update(self, email: str, **fields: Any) -> Dict[str, Any]:
        with self.lock:
            acc = self.get(email)
            if not acc:
                raise ValueError("No such account.")
            if "role" in fields:
                if fields["role"] not in ("admin", "player"):
                    raise ValueError("Role is admin or player.")
                if acc.get("host") and fields["role"] != "admin":
                    raise ValueError("The host account is always an admin.")
                acc["role"] = fields["role"]
            if "banned" in fields:
                if acc.get("host"):
                    raise ValueError("The host account can't be banned.")
                acc["banned"] = bool(fields["banned"])
            if "display" in fields:
                acc["display"] = str(fields["display"])[:24]
            self._write()
        if acc.get("banned") or acc.get("role") != "admin":
            self.drop_sessions(email)
        return acc

    def delete(self, email: str) -> str:
        """Moves the account's save folder to data/accounts/_deleted (recoverable)."""
        with self.lock:
            acc = self.get(email)
            if not acc:
                raise ValueError("No such account.")
            if acc.get("host"):
                raise ValueError("The host account can't be deleted.")
            del self.db["accounts"][self.key(email)]
            self._write()
            self.saves.pop(acc["uuid"], None)
            src = os.path.join(self.accounts_dir, acc["uuid"])
            trash = os.path.join(self.accounts_dir, "_deleted")
            os.makedirs(trash, exist_ok=True)
            dst = os.path.join(trash, f"{acc['uuid']}-{int(time.time())}")
            if os.path.isdir(src):
                shutil.move(src, dst)
            with open(os.path.join(trash, f"{acc['uuid']}-{int(time.time())}.account.json"), "w", encoding="utf-8") as f:
                json.dump(acc, f, indent=2)
        self.drop_sessions(email)
        return dst

    def touch(self, acc: Dict[str, Any], ip: str) -> None:
        with self.lock:
            acc["last_login"] = int(time.time())
            acc["last_ip"] = ip
            self._write()

    # ------------------------------------------------------------------ rate limit
    def throttled(self, ip: str, email: str = "") -> bool:
        """Locked out if this address, or this account (tunnels make every friend look like one address,
        so guessing one account's password is limited on its own), failed too often recently."""
        now = time.time()
        with self.lock:
            recent = [t for t in self.failures.get(ip, []) if now - t < IP_FAIL_WINDOW]
            self.failures[ip] = recent
            if len(recent) >= IP_FAIL_LIMIT:
                return True
            if email:
                k = "acct:" + self.key(email)
                ar = [t for t in self.failures.get(k, []) if now - t < ACCOUNT_FAIL_WINDOW]
                self.failures[k] = ar
                if len(ar) >= ACCOUNT_FAIL_LIMIT:
                    return True
            return False

    def fail(self, ip: str, email: str = "") -> None:
        with self.lock:
            self.failures.setdefault(ip, []).append(time.time())
            if email:
                self.failures.setdefault("acct:" + self.key(email), []).append(time.time())

    # ------------------------------------------------------------------ invites / web sign-up
    def invite_code(self) -> str:
        o = online_cfg(self.cfg)
        if not o.get("invite_code"):
            code = "-".join(secrets.token_hex(2).upper() for _ in range(3))  # e.g. 3F9A-C21B-77D0
            self.set_online(invite_code=code)
            return code
        return str(o["invite_code"])

    def register(self, email: str, password: str, invite: str, ip: str) -> Tuple[Optional[Dict[str, Any]], str]:
        o = online_cfg(self.cfg)
        if self.throttled(ip):
            return (None, "Too many attempts. Wait five minutes and try again.")
        if not o["allow_registration"]:
            return (None, "This server is not taking new accounts. Ask the host to create one for you.")
        code = self.invite_code()
        if not hmac.compare_digest((invite or "").strip().upper().encode(), code.upper().encode()):
            self.fail(ip)
            return (None, "Wrong invite code. Ask the host for it.")
        try:
            acc = self.create(email, password)
        except ValueError as e:
            return (None, str(e))
        self.touch(acc, ip)
        return (acc, "")

    def game_token_ok(self, acc: Dict[str, Any], token: str) -> bool:
        if not online_cfg(self.cfg)["require_game_token"]:
            return True
        return bool(token) and hmac.compare_digest(token.encode(), str(acc.get("token", "")).encode())

    # ------------------------------------------------------------------ game login
    def game_login(self, email: str, password: str, ip: str, is_host: bool) -> Tuple[Optional[Dict[str, Any]], str]:
        """Returns (account or None for the host's anonymous login, error message)."""
        o = online_cfg(self.cfg)
        acc = self.get(email) if email else None
        if is_host and (acc is None or acc.get("host")):
            return (acc, "")  # the host can always log in with anything, as in offline mode
        if self.throttled(ip, email):
            return (None, "Too many failed logins. Wait 15 minutes and try again.")
        if acc is None:
            if not email:
                return (None, "Enter your email (or user name) and password.")
            if not o["allow_registration"]:
                return (None, "This server is not taking new accounts. Ask the host to create one for you.")
            if not o["ingame_registration"]:
                where = f"http://{o['public_address']}/" if o.get("public_address") else "the server's web page"
                return (None, f"No account with that name. Create your account first at {where} "
                              "(ask the host for the invite code), then log in here.")
            try:
                acc = self.create(email, password)
            except ValueError as e:
                return (None, str(e))
            self.touch(acc, ip)
            return (acc, "")
        if acc.get("host") and not is_host:
            self.fail(ip, email)
            return (None, "This account can only be used on the host's PC.")
        if not self.check_password(acc, password):
            self.fail(ip, email)
            return (None, "Wrong password for this account.")
        if acc.get("banned"):
            return (None, "This account has been disabled by the host.")
        self.touch(acc, ip)
        return (acc, "")

    # ------------------------------------------------------------------ GM sessions
    def gm_login(self, email: str, password: str, ip: str, portal: bool = False) -> Tuple[Optional[str], str]:
        """portal=True: the account web page (any friend). The session then only opens the GM panel when
        friends_gm allows it (checked again in app.py for every /admin request)."""
        if self.throttled(ip, email):
            return (None, "Too many failed logins. Wait 15 minutes and try again.")
        acc = self.get(email)
        if not acc or not self.check_password(acc, password):
            self.fail(ip, email)
            return (None, "Wrong email or password.")
        if acc.get("banned"):
            return (None, "This account has been disabled.")
        if not portal and acc.get("role") != "admin" and online_cfg(self.cfg)["friends_gm"] != "own":
            return (None, "The GM panel is for admins on this server.")
        self.touch(acc, ip)
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = {"email": acc["email"], "exp": time.time() + SESSION_TTL}
        return (sid, "")

    HOST_PSEUDO = {"role": "admin", "host": True, "email": "", "display": "Host"}

    def host_session(self) -> str:
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = {"email": "", "host_key": True, "exp": time.time() + SESSION_TTL}
        return sid

    def session(self, sid: Optional[str], portal: bool = False) -> Optional[Dict[str, Any]]:
        if not sid:
            return None
        s = self.sessions.get(sid)
        if not s or s["exp"] < time.time():
            self.sessions.pop(sid, None)
            return None
        if s.get("host_key"):
            host = next((a for a in self.db["accounts"].values() if a.get("host")), None)
            return host or dict(self.HOST_PSEUDO)
        acc = self.get(s["email"])
        if not acc or acc.get("banned"):
            return None
        if not portal and acc.get("role") != "admin" and online_cfg(self.cfg)["friends_gm"] != "own":
            return None
        return acc

    def logout(self, sid: Optional[str]) -> None:
        if sid:
            self.sessions.pop(sid, None)

    def drop_sessions(self, email: str) -> None:
        k = self.key(email)
        for sid in [s for s, v in self.sessions.items() if v["email"] == k]:
            self.sessions.pop(sid, None)

    def key_matches(self, k: str) -> bool:
        return bool(k) and hmac.compare_digest(str(k), self.host_key)

    def target_of(self, request: Any) -> Dict[str, Any]:
        sm = current_save.get() or self.host_save
        p = sm.data.get("player", {})
        acc = getattr(request.state, "target_acc", None)
        return {"uuid": p.get("uuid"), "name": p.get("name"), "host": sm is self.host_save,
                "email": (acc or {}).get("email", "")}

    # ------------------------------------------------------------------ config
    bound_public = False  # set by app.main() when uvicorn listens on a non-loopback address

    def set_online(self, **fields: Any) -> Dict[str, Any]:
        o = self.cfg.setdefault("online", {})
        for k in DEFAULT_ONLINE:
            if k in fields:
                o[k] = fields[k]
        save_config(self.cfg)
        return online_cfg(self.cfg)

    @staticmethod
    def public(acc: Dict[str, Any], save: Optional[SaveManager] = None) -> Dict[str, Any]:
        out = {k: acc.get(k) for k in ("email", "display", "uuid", "role", "host", "banned", "created", "last_login", "last_ip")}
        if save is not None:
            p = save.data.get("player", {})
            out.update(level=p.get("level"), name=p.get("name"), units=len(save.data.get("units", {})))
        return out
