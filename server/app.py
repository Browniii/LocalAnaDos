"""
LocalAnaDos FastAPI application entrypoint.
Run via: python -m server.app
"""
from collections import deque
import os
import re
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .accounts import (GAME_TOKEN_HEADER, GM_ACCOUNT_HEADER, HOST_KEY_HEADER, SESSION_COOKIE, SESSION_TTL,
                       AccountStore, SaveProxy, current_base, current_save, is_https, online_cfg)
from .config import LOG_DIR, load_config
from .envelope import make_response, now_iso
from .routes_admin import build_admin_router
from .gm import build_gm_router
from .online import build_online_router
from .routes_game import build_game_router
from .state import MasterDataCache, SaveManager


LOCAL_ACCOUNT_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>LocalAnaDos</title>
<style>body{margin:0;font-family:system-ui,sans-serif;background:#10141c;color:#e6e9ef;display:flex;
min-height:100vh;align-items:center;justify-content:center}main{max-width:520px;padding:32px;
border:1px solid #2a3242;background:#161c27}h1{font-size:20px;margin:0 0 12px}p{line-height:1.6;color:#b8c0cc}</style>
</head><body><main><h1>No account page here</h1>
<p>This game is running on a LocalAnaDos private server. Close this window and press <b>Login</b>.</p>
<p>On the host's PC any email and password work. Friends: your first login with a new email and password
creates your account. Use the same login every time after that, and for the GM panel at /admin on the server.</p>
<p>Purchases are free. Only the in-game birthday must be 18+.</p></main></body></html>"""

# GM panel paths anyone may load (the login page and what it needs).
PUBLIC_ADMIN = ("/admin/login", "/admin/logout", "/admin/api/auth/status", "/admin/api/auth/setup",
                "/admin/api/auth/login")
# GM paths only admins may use. Players (friends) get the GM panel for their own save only.
ADMIN_ONLY = ("/admin/classic", "/admin/api/accounts", "/admin/api/online", "/admin/api/gm/sandbox",
              "/admin/api/traffic", "/admin/api/status", "/admin/api/catalog", "/admin/api/export_save",
              "/admin/api/unlock", "/admin/api/max_owned", "/admin/api/currency", "/admin/api/profile",
              "/admin/api/grant", "/admin/api/config", "/admin/api/backup", "/admin/api/reset")
_PLAYER_PATH = re.compile(r"^/api/player/([^/]+)")



def create_app(data_dir: str = None) -> FastAPI:
    cfg = load_config()
    master = MasterDataCache(cfg)
    host_save = SaveManager(cfg, master)
    store = AccountStore(cfg, master, host_save, data_dir=data_dir)
    save = SaveProxy(store)  # routers see one "save"; it is the save chosen for each request
    recent_logs = deque(maxlen=150)

    app = FastAPI(title="LocalAnaDos Private Server", version="1.1.0")
    app.state.accounts = store

    @app.middleware("http")
    async def log_game_requests(request: Request, call_next):
        path = request.url.path
        response = await call_next(request)
        if not path.startswith("/admin"):
            recent_logs.appendleft({
                "time": now_iso(),
                "method": request.method,
                "path": path,
                "status": response.status_code,
                "who": getattr(request.state, "who", ""),
            })
        return response

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "no-referrer")
        p = request.url.path
        if p == "/" or p.startswith(("/account", "/admin")):
            h.setdefault("X-Frame-Options", "DENY")
            h.setdefault("Cache-Control", "no-store")
        return response

    def gm_login_required() -> bool:
        return bool(online_cfg(cfg)["enabled"]) or store.has_admin()

    # Added last = runs first (outermost), so the account is chosen before anything else sees the request.
    @app.middleware("http")
    async def select_account(request: Request, call_next):
        """Chooses whose save this request touches, and guards the GM panel."""
        path = request.url.path
        o = online_cfg(cfg)
        key_ok = store.key_matches(request.headers.get(HOST_KEY_HEADER, ""))
        is_host = key_ok or not o["enabled"]
        request.state.is_host = is_host
        target = None

        if path == "/" or path.startswith(("/account", "/downloads")):
            return await call_next(request)  # account web page: public, it checks its own session
        if path.startswith("/admin"):
            if path.startswith(PUBLIC_ADMIN) or path.startswith("/admin/static/"):
                return await call_next(request)
            qkey = request.query_params.get("key", "")
            if qkey and request.method == "GET" and store.key_matches(qkey):
                # Open-AdminPanel.bat on the host passes ?key=<data/host_key.txt>: sign the host in as admin.
                resp = RedirectResponse(path, status_code=303)
                resp.set_cookie(SESSION_COOKIE, store.host_session(), max_age=SESSION_TTL, httponly=True, samesite="strict",
                                secure=is_https(request))
                return resp
            acc = store.session(request.cookies.get(SESSION_COOKIE))
            if acc is None and (key_ok or not gm_login_required()):
                acc = {"role": "admin", "host": True, "email": "", "display": "Host"}
            if acc is None:
                if path.startswith("/admin/api/"):
                    return JSONResponse({"ok": False, "error": "Log in to the GM panel.", "login": True}, status_code=401)
                return RedirectResponse("/admin/login", status_code=303)
            admin = acc.get("role") == "admin"
            if not admin and o["friends_gm"] != "own":
                if path.startswith("/admin/api/"):
                    return JSONResponse({"ok": False, "error": "The GM panel is for admins on this server."}, status_code=403)
                return RedirectResponse("/", status_code=303)
            if not admin and path.startswith(ADMIN_ONLY):
                return JSONResponse({"ok": False, "error": "Only the server's admins can do that."}, status_code=403)
            request.state.gm = acc
            if admin:
                want = request.headers.get(GM_ACCOUNT_HEADER) or request.query_params.get("account") or ""
                tacc = store.by_uuid(want) if want else None
                target = store.save_for(tacc) if tacc else host_save
                request.state.target_acc = tacc
            else:
                target = store.save_for(acc)
                request.state.target_acc = acc
        elif not o["enabled"]:
            target = host_save  # offline: one player, as before
        else:
            m = _PLAYER_PATH.match(path)
            acc = store.by_uuid(m.group(1)) if m else None
            token = request.headers.get(GAME_TOKEN_HEADER, "")
            if acc and not key_ok and not acc.get("host") and not store.game_token_ok(acc, token):
                # Knowing someone's player id is not enough: the request must carry that account's secret token.
                request.state.who = f"rejected ({'no' if not token else 'wrong'} token for {acc['email']})"
                return JSONResponse(make_response(cfg, ret={}, player=None, error="Please log in again.",
                                                  apierr="1", code=401))
            if acc and not acc.get("banned") and (not acc.get("host") or key_ok):
                target = store.save_for(acc)
                request.state.who = acc["email"]
            elif key_ok:
                target = host_save
                request.state.who = "host"
            else:
                # Unknown or no uuid from a friend's PC: a throwaway guest save, never the host's.
                # api/login, check_exist_user, join and player/create rebind by habbit_token in the route.
                target = store.guest_save
                request.state.who = "guest"
        current_save.set(target)
        current_base.set(str(request.base_url).rstrip("/"))
        return await call_next(request)

    app.include_router(build_online_router(cfg, store))
    app.include_router(build_gm_router(cfg, master, save))
    app.include_router(build_admin_router(cfg, master, save, recent_logs))
    app.include_router(build_game_router(cfg, master, save, store))

    unhandled_log = os.path.join(LOG_DIR, "unhandled_requests.log")

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    async def catch_all(full_path: str, request: Request):
        body = (await request.body()).decode("utf-8", "ignore")[:500]
        line = f"[{now_iso()}] UNHANDLED {request.method} /{full_path} qs={request.url.query} body={body}\n"
        print(line.strip(), flush=True)
        recent_logs.appendleft({
            "time": now_iso(),
            "method": f"UNHANDLED {request.method}",
            "path": "/" + full_path,
            "status": 200,
        })
        try:
            with open(unhandled_log, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass
        from fastapi.responses import HTMLResponse
        # In-game web views (Habbit NewUser / UserMenu pages) are browser page loads: show a page, not JSON.
        if request.method == "GET" and "text/html" in (request.headers.get("accept") or ""):
            return HTMLResponse(LOCAL_ACCOUNT_PAGE, headers={"X-LocalAnaDos-Unhandled": "1"})
        return JSONResponse(
            make_response(cfg, ret={}, player=save.get_player()),
            headers={"X-LocalAnaDos-Unhandled": "1"},
        )

    return app


def main():
    cfg = load_config()
    o = online_cfg(cfg)
    host = o["bind"] if o["enabled"] else cfg.get("host", "127.0.0.1")
    port = int(cfg.get("port", 10035))
    app = create_app()
    app.state.accounts.bound_public = host not in ("127.0.0.1", "localhost", "::1")
    print("==============================================================", flush=True)
    print(f"  LocalAnaDos Private Server ({'ONLINE: friends can connect' if o['enabled'] else 'offline: this PC only'})", flush=True)
    print(f"  Game API:    http://{host}:{port}", flush=True)
    print(f"  GM Panel:    http://127.0.0.1:{port}/admin", flush=True)
    if o["enabled"] and o["public_address"]:
        print(f"  Friends use: {o['public_address']}", flush=True)
    print("==============================================================", flush=True)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
