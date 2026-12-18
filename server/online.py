"""
Online play: GM login, account management, online settings and the friend patcher download.
The access rules themselves live in app.py (middleware) so every route is covered.
"""
import io
import os
import re
import socket
import zipfile
from typing import Any, Dict, List

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from .accounts import SESSION_COOKIE, SESSION_TTL, AccountStore, is_https, online_cfg
from .config import ROOT_DIR

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
FRIEND_DIR = os.path.join(ROOT_DIR, "friend")
_ADDR_RX = re.compile(r"^[A-Za-z0-9.\-\[\]:]{3,120}$")


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def local_addresses() -> List[str]:
    """IPv4 addresses of this PC (LAN, Tailscale 100.x, ZeroTier, Radmin 26.x ...), loopback excluded."""
    out = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in out:
                out.append(ip)
    except OSError:
        pass
    return out


def build_friend_pack(address: str, server_name: str = "LocalAnaDos") -> bytes:
    """Zip of the friend patcher with the server address filled in. No game files are included:
    each friend runs their own installed copy of the game."""
    if not _ADDR_RX.match(address or ""):
        raise ValueError("Address looks wrong. Use host:port, e.g. 100.64.12.3:10035.")
    if ":" not in address.strip("[]"):
        address = f"{address}:10035"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for fn in ("Join-LocalAnaDos.bat", "Join-LocalAnaDos.ps1", "README.txt"):
            z.write(os.path.join(FRIEND_DIR, fn), f"LocalAnaDos-Friend/{fn}")
        z.write(os.path.join(ROOT_DIR, "proxy", "proxy_redirect.py"), "LocalAnaDos-Friend/proxy_redirect.py")
        import json
        z.writestr("LocalAnaDos-Friend/server.json",
                   json.dumps({"server": address, "name": server_name}, indent=2))
    return buf.getvalue()


LAUNCHER_EXE = os.path.join(ROOT_DIR, "dist", "LocalAnaDos.exe")


def build_connect_pack(address: str, server_name: str = "LocalAnaDos") -> bytes:
    """What a friend downloads from the account page: the launcher exe plus server.json with this server's
    address. Without a built exe (dist/LocalAnaDos.exe) it falls back to the script patcher."""
    if not os.path.exists(LAUNCHER_EXE):
        return build_friend_pack(address, server_name)
    if not _ADDR_RX.match(address or ""):
        raise ValueError("Address looks wrong. Use host:port, e.g. 100.64.12.3:10035.")
    if ":" not in address.strip("[]"):
        address = f"{address}:10035"
    import json
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(LAUNCHER_EXE, "LocalAnaDos/LocalAnaDos.exe")
        z.writestr("LocalAnaDos/server.json", json.dumps({"server": address, "name": server_name}, indent=2))
        z.writestr("LocalAnaDos/READ ME.txt",
                   "1. Double-click LocalAnaDos.exe.\r\n2. Press Play. The first time it downloads a helper (about 85 MB)\r\n"
                   "   and Windows asks you to trust its certificate: click Yes.\r\n"
                   "3. In the game, press Login and use the email and password from the account page.\r\n")
    return buf.getvalue()


def build_online_router(cfg: Dict[str, Any], store: AccountStore) -> APIRouter:
    r = APIRouter()

    def ok(**kw):
        return {"ok": True, **kw}

    def fail(msg: str, code: int = 400):
        return JSONResponse({"ok": False, "error": msg}, status_code=code)

    def gm(request: Request) -> Dict[str, Any]:
        return getattr(request.state, "gm", None) or {}

    @r.get("/healthz")
    async def healthz():
        o = online_cfg(cfg)
        return {"ok": True, "server": "LocalAnaDos", "online": bool(o["enabled"]),
                "registration": bool(o["allow_registration"])}

    # ---------------- login page + auth ----------------
    @r.get("/admin/login")
    async def login_page():
        return FileResponse(os.path.join(STATIC_DIR, "login.html"), headers={"Cache-Control": "no-store"})

    @r.get("/admin/api/auth/status")
    async def auth_status(request: Request):
        # needs_setup: no admin yet. Setup is allowed only with the host key, which the host opens
        # through Open-AdminPanel.bat (it passes ?key=...). Remote visitors can't claim the server.
        return ok(needs_setup=not store.has_admin(), online=bool(online_cfg(cfg)["enabled"]),
                  friends_gm=online_cfg(cfg)["friends_gm"])

    @r.post("/admin/api/auth/setup")
    async def auth_setup(payload: Dict[str, Any], request: Request):
        if store.has_admin():
            return fail("An admin account already exists. Log in instead.")
        if not store.key_matches(str(payload.get("key", ""))):
            return fail("Open the panel with Open-AdminPanel.bat on the host PC to create the admin account.", 403)
        try:
            acc = store.create(str(payload.get("email", "")), str(payload.get("password", "")), role="admin", host=True,
                               display=str(payload.get("display", "")))
        except ValueError as e:
            return fail(str(e))
        sid, _ = store.gm_login(acc["email"], str(payload.get("password", "")), client_ip(request))
        resp = JSONResponse(ok(email=acc["email"]))
        resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL, httponly=True, samesite="strict", secure=is_https(request))
        return resp

    @r.post("/admin/api/auth/login")
    async def auth_login(payload: Dict[str, Any], request: Request):
        sid, err = store.gm_login(str(payload.get("email", "")), str(payload.get("password", "")), client_ip(request))
        if err:
            return fail(err, 401)
        resp = JSONResponse(ok())
        resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL, httponly=True, samesite="strict", secure=is_https(request))
        return resp

    @r.api_route("/admin/logout", methods=["GET", "POST"])
    async def auth_logout(request: Request):
        store.logout(request.cookies.get(SESSION_COOKIE))
        resp = RedirectResponse("/admin/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    @r.get("/admin/api/auth/me")
    async def auth_me(request: Request):
        a = gm(request)
        target = store.target_of(request)
        return ok(email=a.get("email", ""), display=a.get("display", ""), role=a.get("role", "admin"),
                  host=bool(a.get("host")), session=bool(a.get("email")),
                  target=target, online=online_cfg(cfg))

    @r.post("/admin/api/auth/password")
    async def auth_password(payload: Dict[str, Any], request: Request):
        a = gm(request)
        if not a.get("email"):
            return fail("Log in with an account to change its password.")
        if not store.check_password(a, str(payload.get("current", ""))):
            return fail("Current password is wrong.")
        try:
            store.set_password(a["email"], str(payload.get("new", "")))
        except ValueError as e:
            return fail(str(e))
        return ok()

    # ---------------- account web page (/) for friends ----------------
    def me(request: Request):
        return store.session(request.cookies.get(SESSION_COOKIE), portal=True)

    def portal_cookie(resp: Response, sid: str, request: Request) -> Response:
        resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL, httponly=True, samesite="strict", secure=is_https(request))
        return resp

    def same_origin(request: Request) -> bool:
        """Account actions only from this site's own page (blocks cross-site form posts)."""
        org = request.headers.get("origin") or ""
        return not org or org.split("://", 1)[-1] == request.headers.get("host", "")

    def pack_address(request: Request) -> str:
        o = online_cfg(cfg)
        return o["public_address"] or request.headers.get("host", "")

    @r.get("/")
    async def portal_page():
        return FileResponse(os.path.join(STATIC_DIR, "portal.html"), headers={"Cache-Control": "no-store"})

    @r.get("/account/api/status")
    async def portal_status(request: Request):
        o = online_cfg(cfg)
        a = me(request)
        info = None
        if a:
            sv = store.save_for(a) if a.get("email") else store.host_save
            p = sv.data.get("player", {})
            info = {"email": a.get("email", ""), "display": a.get("display", "Host"), "role": a.get("role", "player"),
                    "host": bool(a.get("host")), "name": p.get("name"), "level": p.get("level"),
                    "heroes": len(sv.data.get("units", {})),
                    "gm": a.get("role") == "admin" or o["friends_gm"] == "own"}
        repo = str(o.get("github_repo") or "").strip()
        return ok(online=bool(o["enabled"]), registration=bool(o["allow_registration"]),
                  min_password=int(o["min_password"]), address=pack_address(request), me=info,
                  launcher=os.path.exists(LAUNCHER_EXE),
                  github=f"https://github.com/{repo}" if repo else "",
                  releases=f"https://github.com/{repo}/releases/latest" if repo else "")

    @r.post("/account/api/register")
    async def portal_register(payload: Dict[str, Any], request: Request):
        if not same_origin(request):
            return fail("Blocked.", 403)
        if str(payload.get("password", "")) != str(payload.get("password2", payload.get("password", ""))):
            return fail("The two passwords are different.")
        acc, err = store.register(str(payload.get("email", "")), str(payload.get("password", "")),
                                  str(payload.get("invite", "")), client_ip(request))
        if err:
            return fail(err)
        sid, err = store.gm_login(acc["email"], str(payload.get("password", "")), client_ip(request), portal=True)
        return portal_cookie(JSONResponse(ok(email=acc["email"])), sid, request)

    @r.post("/account/api/login")
    async def portal_login(payload: Dict[str, Any], request: Request):
        if not same_origin(request):
            return fail("Blocked.", 403)
        sid, err = store.gm_login(str(payload.get("email", "")), str(payload.get("password", "")),
                                  client_ip(request), portal=True)
        if err:
            return fail(err, 401)
        return portal_cookie(JSONResponse(ok()), sid, request)

    @r.post("/account/api/logout")
    async def portal_logout(request: Request):
        store.logout(request.cookies.get(SESSION_COOKIE))
        resp = JSONResponse(ok())
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    @r.post("/account/api/password")
    async def portal_password(payload: Dict[str, Any], request: Request):
        if not same_origin(request):
            return fail("Blocked.", 403)
        a = me(request)
        if not a or not a.get("email"):
            return fail("Sign in first.", 401)
        ip = client_ip(request)
        if store.throttled(ip, a["email"]):
            return fail("Too many attempts. Wait 15 minutes.")
        if not store.check_password(a, str(payload.get("current", ""))):
            store.fail(ip, a["email"])
            return fail("Current password is wrong.")
        try:
            store.set_password(a["email"], str(payload.get("new", "")))  # signs out every other session too
        except ValueError as e:
            return fail(str(e))
        sid, _ = store.gm_login(a["email"], str(payload.get("new", "")), ip, portal=True)
        return portal_cookie(JSONResponse(ok()), sid, request)

    @r.get("/downloads/connect")
    async def download_connect(request: Request):
        addr = pack_address(request)
        try:
            data = build_connect_pack(addr)
        except ValueError as e:
            return fail(str(e))
        safe = re.sub(r"[^A-Za-z0-9.\-]", "_", addr)
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="LocalAnaDos-Connect-{safe}.zip"'})

    # ---------------- accounts (admin) ----------------
    @r.get("/admin/api/accounts")
    async def accounts_list():
        out = []
        for a in store.all():
            out.append(store.public(a, store.save_for(a)))
        out.sort(key=lambda x: (not x["host"], -(x["last_login"] or 0)))
        return ok(accounts=out, host_save={"uuid": store.host_save.data["player"]["uuid"],
                                           "name": store.host_save.data["player"].get("name")})

    @r.post("/admin/api/accounts/{action}")
    async def accounts_action(action: str, payload: Dict[str, Any], request: Request):
        email = str(payload.get("email", ""))
        try:
            if action == "create":
                host = bool(payload.get("host"))
                if host and not gm(request).get("host"):
                    return fail("Only the host, on the host PC (Open-AdminPanel.bat), can create the host login.", 403)
                a = store.create(email, str(payload.get("password", "")),
                                 role="admin" if host else str(payload.get("role", "player")),
                                 host=host, display=str(payload.get("display", "")))
                return ok(account=store.public(a))
            if action == "password":
                store.set_password(email, str(payload.get("password", "")))
                return ok()
            if action == "update":
                fields = {k: payload[k] for k in ("role", "banned", "display") if k in payload}
                return ok(account=store.public(store.update(email, **fields)))
            if action == "delete":
                return ok(moved_to=store.delete(email))
        except ValueError as e:
            return fail(str(e))
        return fail("Unknown action.")

    # ---------------- online settings + friend pack (admin) ----------------
    @r.get("/admin/api/online")
    async def online_get():
        store.invite_code()  # make one if there is none yet
        o = online_cfg(cfg)
        return ok(online=o, port=int(cfg.get("port", 10035)), addresses=local_addresses(),
                  restart_needed=bool(o["enabled"]) != store.bound_public)

    @r.post("/admin/api/online")
    async def online_set(payload: Dict[str, Any]):
        fields: Dict[str, Any] = {}
        if payload.get("new_invite"):
            fields["invite_code"] = ""  # invite_code() below makes a fresh one; the old code stops working
        if "github_repo" in payload:
            repo = str(payload["github_repo"]).strip().strip("/")
            if repo and not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
                return fail("GitHub repo is owner/name.")
            fields["github_repo"] = repo
        for k in ("enabled", "allow_registration", "ingame_registration", "require_game_token"):
            if k in payload:
                fields[k] = bool(payload[k])
        if "friends_gm" in payload:
            if payload["friends_gm"] not in ("own", "none"):
                return fail("friends_gm is own or none.")
            fields["friends_gm"] = payload["friends_gm"]
        if "public_address" in payload:
            addr = str(payload["public_address"]).strip()
            if addr and not _ADDR_RX.match(addr):
                return fail("Address looks wrong. Use host:port.")
            fields["public_address"] = addr
        store.set_online(**fields)
        store.invite_code()
        o = online_cfg(cfg)
        return ok(online=o, restart_needed=bool(o["enabled"]) != store.bound_public)

    @r.get("/admin/api/online/friend_pack")
    async def friend_pack(address: str = ""):
        addr = address.strip() or online_cfg(cfg)["public_address"]
        try:
            data = build_friend_pack(addr)
        except ValueError as e:
            return fail(str(e))
        safe = re.sub(r"[^A-Za-z0-9.\-]", "_", addr)
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="LocalAnaDos-Friend-{safe}.zip"'})

    return r
