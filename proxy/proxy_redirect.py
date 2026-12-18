"""
LocalAnaDos Transparent Traffic Redirector for mitmproxy.

Redirects Another Eidos of Dragon Vein R (anados.exe) API & Habbit Auth requests
to the local LocalAnaDos server at http://127.0.0.1:10035 while leaving the official
Addressables asset CDN (api-cf.anothereidos-r.net) untouched.
Logs all observed hosts/paths to logs/proxy_traffic.log for easy debugging.
"""

import os
from datetime import datetime, timezone
from mitmproxy import ctx, http

# Where game API traffic goes. The host's launcher leaves these at the defaults (its own server) and sets
# LOCALANADOS_HOST_KEY so the server knows the request is the host's. The friend patcher sets
# LOCALANADOS_UPSTREAM=<host address:port> and no key, so the friend gets their own account.
_UP = os.environ.get("LOCALANADOS_UPSTREAM", "127.0.0.1:10035").strip()
LOCAL_HOST, _, _port = _UP.rpartition(":") if ":" in _UP else (_UP, "", "10035")
LOCAL_HOST = LOCAL_HOST.strip("[]") or "127.0.0.1"
LOCAL_PORT = int(_port or 10035)
HOST_KEY = os.environ.get("LOCALANADOS_HOST_KEY", "").strip()

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_PATH = os.environ.get("LOCALANADOS_PROXY_LOG") or os.path.join(ROOT_DIR, "logs", "proxy_traffic.log")
os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)

# Official Addressables CDN & static hosts that must NOT be redirected
BYPASS_HOSTS = {
    "api-cf.anothereidos-r.net",
    "anothereidos-r.com",
    "www.anothereidos-r.com",
}

# AnaDosR API & Habbit Launcher Auth domains to redirect to LocalAnaDos
REDIRECT_EXACT_HOSTS = {
    "habxbit.com",
    "www.habxbit.com",
    "api.habxbit.com",
    "api.anothereidos-r.net",
    "stg.anothereidos-r.net",
    "anothereidos-319014.an.r.appspot.com",
    "prod-dot-anothereidos-319014.an.r.appspot.com",
    "35.213.52.135",
}


def _log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    ctx.log.info(line)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def should_redirect(host: str) -> bool:
    h = host.lower().strip()
    if not h or h in ("127.0.0.1", "localhost", LOCAL_HOST.lower()):
        return False
    if h in BYPASS_HOSTS:
        return False
    if h in REDIRECT_EXACT_HOSTS:
        return True
    if h.endswith(".habxbit.com") or h.endswith(".anothereidos-319014.an.r.appspot.com"):
        return True
    return False


class LocalAnaDosRedirector:
    def request(self, flow: http.HTTPFlow) -> None:
        orig_host = flow.request.pretty_host
        orig_url = flow.request.pretty_url
        if not should_redirect(orig_host):
            _log(f"BYPASS   {flow.request.method} {orig_url}")
            return

        flow.request.headers["X-Original-Host"] = orig_host
        flow.request.scheme = "http"
        flow.request.host = LOCAL_HOST
        flow.request.port = LOCAL_PORT
        flow.request.headers["Host"] = f"{LOCAL_HOST}:{LOCAL_PORT}"
        if HOST_KEY:
            flow.request.headers["X-LocalAnaDos-Host-Key"] = HOST_KEY
        else:
            flow.request.headers.pop("X-LocalAnaDos-Host-Key", None)
        _log(f"REDIRECT {flow.request.method} {orig_url} -> http://{LOCAL_HOST}:{LOCAL_PORT}{flow.request.path}")
        # Record game API request bodies (not auth/login) so client payload shapes can be checked.
        if HOST_KEY and flow.request.method == "POST" and "/api/player/" in flow.request.path and flow.request.content:
            body = flow.request.get_text(strict=False) or ""
            _log(f"BODY     {flow.request.path} {body[:1500]}")

    def response(self, flow: http.HTTPFlow) -> None:
        if flow.response is not None and flow.request.host == LOCAL_HOST:
            _log(f"RESP     {flow.response.status_code} {flow.request.path} ({len(flow.response.content or b'')}B)")


addons = [LocalAnaDosRedirector()]
