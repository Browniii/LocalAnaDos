"""
LocalAnaDos launcher (built into LocalAnaDos.exe by tools/build_launcher.py).

Two modes in one window:
  Play on a server  - for friends. Reads server.json next to the exe (or the address typed in), sets up the
                      official mitmproxy build once, trusts its certificate for this Windows user (Windows asks),
                      runs the proxy on 127.0.0.1 and starts the game through it.
  Host my server    - shown when the exe sits in (or under) the LocalAnaDos server folder. Starts the server,
                      the proxy (with the host key) and the game; opens the admin panel.

The window stays open: Launch game and Open admin panel work any number of times. Closing it stops the
proxy and the server it started. Nothing in the game folder is changed.
"""
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
import zipfile
import tkinter as tk
from tkinter import filedialog, messagebox

APP_NAME = "LocalAnaDos"
MITM_VER = "12.3.1"
MITM_URL = f"https://downloads.mitmproxy.org/{MITM_VER}/mitmproxy-{MITM_VER}-windows-x86_64.zip"
APP_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "LocalAnaDos")
MITM_DIR = os.path.join(APP_DIR, f"mitmproxy-{MITM_VER}")
SETTINGS = os.path.join(APP_DIR, "settings.json")
LOG_DIR = os.path.join(APP_DIR, "logs")
CA_CER = os.path.join(os.path.expanduser("~"), ".mitmproxy", "mitmproxy-ca-cert.cer")
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
GAME_SITE = "https://anothereidos-r.com/en/"
GAME_GUESSES = [r"D:\Games\AnaDos\anados.exe", r"C:\Games\AnaDos\anados.exe", r"E:\Games\AnaDos\anados.exe",
                os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "AnaDos", "anados.exe"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "AnaDos", "anados.exe")]

# ---------------------------------------------------------------- look (square, dark, one accent)
BG, PANEL, PANEL2, LINE = "#07080a", "#0f1115", "#14171c", "#262a31"
INK, INK2, INK3 = "#ffffff", "#a3a7ad", "#6b6f76"
OK, BAD, WAIT = "#7fd3a0", "#ff8f8f", "#e8c46a"
F_DISPLAY = ("Bahnschrift SemiBold Condensed", 26)
F_LABEL = ("Segoe UI Semibold", 8)
F_BODY = ("Segoe UI", 10)
F_BTN = ("Segoe UI Semibold", 9)
F_MONO = ("Consolas", 9)


def base_dir() -> str:
    return os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))


def find_project() -> str:
    """The LocalAnaDos server folder: the exe's folder or one of its parents (the exe may live in dist/)."""
    d = base_dir()
    for _ in range(3):
        if os.path.exists(os.path.join(d, "server", "app.py")):
            return d
        d = os.path.dirname(d)
    return ""


def bundled(name: str) -> str:
    root = getattr(sys, "_MEIPASS", None)
    if root and os.path.exists(os.path.join(root, name)):
        return os.path.join(root, name)
    proj = find_project() or os.path.dirname(base_dir())
    return os.path.join(proj, "proxy", name)


def load_settings() -> dict:
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def store_settings(s: dict) -> None:
    os.makedirs(APP_DIR, exist_ok=True)
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)


def free_port(start: int) -> int:
    for p in range(start, start + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError(f"No free port near {start}.")


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def http_json(url: str, timeout: float = 3.0):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with op.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def ps(cmd: str) -> str:
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    return (r.stdout or "").strip()


def ca_trusted() -> bool:
    if not os.path.exists(CA_CER):
        return False
    out = ps("$t=(New-Object System.Security.Cryptography.X509Certificates.X509Certificate2('%s')).Thumbprint;"
             "[bool](Get-ChildItem Cert:\\CurrentUser\\Root,Cert:\\LocalMachine\\Root -EA SilentlyContinue|"
             "Where-Object {$_.Thumbprint -eq $t})" % CA_CER.replace("'", "''"))
    return out.lower() == "true"


def game_running() -> bool:
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq anados.exe", "/NH"], capture_output=True, text=True,
                       creationflags=NO_WINDOW)
    return "anados.exe" in (r.stdout or "").lower()


def find_python() -> str:
    for c in ("python", "py"):
        p = shutil.which(c)
        if p and "WindowsApps" not in p:
            return p
    return ""


class Launcher:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.q: "queue.Queue" = queue.Queue()
        self.settings = load_settings()
        self.project = find_project()
        self.proxy = None
        self.proxy_port = 0
        self.proxy_for = ""
        self.server_proc = None
        self.busy = False
        self.server_addr = self._server_json() or self.settings.get("server", "")
        self.mode = "host" if self.project and not self._server_json() else "connect"
        os.makedirs(LOG_DIR, exist_ok=True)
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(150, self.pump)
        self.root.after(400, self.refresh)

    # ------------------------------------------------------------ helpers
    def _server_json(self) -> str:
        p = os.path.join(base_dir(), "server.json")
        try:
            with open(p, encoding="utf-8") as f:
                return str(json.load(f).get("server", "")).strip()
        except (OSError, ValueError):
            return ""

    def log(self, text: str, color: str = INK2):
        self.q.put(("log", text, color))

    def ui(self, fn, *a):
        self.q.put(("call", fn, a))

    def pump(self):
        try:
            while True:
                item = self.q.get_nowait()
                if item[0] == "log":
                    self.status.config(text=item[1], fg=item[2])
                else:
                    item[1](*item[2])
        except queue.Empty:
            pass
        self.root.after(120, self.pump)

    def run_bg(self, fn):
        if self.busy:
            return
        self.busy = True

        def wrap():
            try:
                fn()
            except Exception as e:  # shown to the user, never silently dropped
                self.log(str(e), BAD)
                self.ui(messagebox.showerror, APP_NAME, str(e))
            finally:
                self.busy = False
        threading.Thread(target=wrap, daemon=True).start()

    # ------------------------------------------------------------ widgets
    def _btn(self, parent, text, cmd, primary=False):
        b = tk.Button(parent, text=text.upper(), command=cmd, font=F_BTN, relief="flat", bd=0, cursor="hand2",
                      height=2, bg=INK if primary else PANEL2, fg="#000000" if primary else INK,
                      activebackground="#d9d9d9" if primary else LINE, activeforeground="#000000" if primary else INK,
                      highlightthickness=0 if primary else 1, highlightbackground=LINE)
        return b

    def _label(self, parent, text):
        return tk.Label(parent, text=text.upper(), font=F_LABEL, fg=INK3, bg=PANEL, anchor="w")

    def _build(self):
        r = self.root
        r.title(APP_NAME)
        r.configure(bg=BG)
        r.geometry("480x660")
        r.resizable(False, False)
        head = tk.Frame(r, bg=BG)
        head.pack(fill="x", padx=24, pady=(22, 12))
        tk.Label(head, text="LOCALANADOS", font=F_DISPLAY, fg=INK, bg=BG).pack(anchor="w")
        tabs = tk.Frame(r, bg=BG)
        tabs.pack(fill="x", padx=24)
        self.tab_btns = {}
        for key, text in (("connect", "Play on a server"), ("host", "Host my server")):
            if key == "host" and not self.project:
                continue
            f = tk.Frame(tabs, bg=BG)
            f.pack(side="left", padx=(0, 18))
            b = tk.Label(f, text=text.upper(), font=F_BTN, bg=BG, cursor="hand2", pady=6)
            b.pack()
            bar = tk.Frame(f, height=2, bg=BG)
            bar.pack(fill="x")
            b.bind("<Button-1>", lambda e, k=key: self.show(k))
            self.tab_btns[key] = (b, bar)
        tk.Frame(r, height=1, bg=LINE).pack(fill="x", padx=24)
        self.body = tk.Frame(r, bg=PANEL, highlightthickness=1, highlightbackground=LINE)
        self.body.pack(fill="both", expand=True, padx=24, pady=16)
        foot = tk.Frame(r, bg=BG)
        foot.pack(fill="x", padx=24, pady=(0, 18))
        self.status = tk.Label(foot, text="Ready.", font=F_BODY, fg=INK2, bg=BG, anchor="w", justify="left", wraplength=430)
        self.status.pack(fill="x")
        self.show(self.mode)

    def show(self, mode: str):
        self.mode = mode
        for k, (b, bar) in self.tab_btns.items():
            b.config(fg=INK if k == mode else INK3)
            bar.config(bg=INK if k == mode else BG)
        for w in self.body.winfo_children():
            w.destroy()
        inner = tk.Frame(self.body, bg=PANEL)
        inner.pack(fill="both", expand=True, padx=20, pady=18)
        self.dots = {}
        if mode == "connect":
            self._label(inner, "Server address").pack(fill="x")
            self.addr = tk.Entry(inner, font=F_MONO, bg=PANEL2, fg=INK, insertbackground=INK, relief="flat",
                                 highlightthickness=1, highlightbackground=LINE, highlightcolor=INK3)
            self.addr.insert(0, self.server_addr)
            self.addr.pack(fill="x", ipady=7, pady=(6, 14))
            self._dot_rows(inner, (("server", "Server"), ("proxy", "Connection helper"), ("game", "Game")))
            self._btn(inner, "Play", lambda: self.run_bg(self.play_connect), primary=True).pack(fill="x", pady=(16, 8))
            row = tk.Frame(inner, bg=PANEL)
            row.pack(fill="x")
            row.columnconfigure((0, 1), weight=1, uniform="r")
            self._btn(row, "Account page", lambda: self.open_url("/")).grid(row=0, column=0, sticky="ew", padx=(0, 4))
            self._btn(row, "GM panel", lambda: self.open_url("/admin")).grid(row=0, column=1, sticky="ew", padx=(4, 0))
            row2 = tk.Frame(inner, bg=PANEL)
            row2.pack(fill="x", pady=(8, 0))
            row2.columnconfigure((0, 1), weight=1, uniform="r")
            self._btn(row2, "Change game location", self.pick_game).grid(row=0, column=0, sticky="ew", padx=(0, 4))
            self._btn(row2, "Stop helper", self.stop_proxy).grid(row=0, column=1, sticky="ew", padx=(4, 0))
            tip = tk.Label(inner, text="Log in in the game with the email and password from the account page.",
                           font=F_BODY, fg=INK3, bg=PANEL, anchor="w", justify="left", wraplength=390)
            tip.pack(fill="x", pady=(14, 0))
            self._game_link(inner)
        else:
            self._dot_rows(inner, (("server", "Server"), ("online", "Friends can connect"),
                                   ("proxy", "Connection helper"), ("game", "Game")))
            self._btn(inner, "Play", lambda: self.run_bg(self.play_host), primary=True).pack(fill="x", pady=(16, 8))
            grid = tk.Frame(inner, bg=PANEL)
            grid.pack(fill="x")
            grid.columnconfigure((0, 1), weight=1, uniform="r")
            items = (("Admin panel", self.open_admin), ("Account page", lambda: self.open_url("/", local=True)),
                     ("Start server", lambda: self.run_bg(self.ensure_server)), ("Stop all", self.stop_all),
                     ("Friends on / off", lambda: self.run_bg(self.toggle_online)), ("Allow in firewall", self.firewall))
            for i, (t, c) in enumerate(items):
                self._btn(grid, t, c).grid(row=i // 2, column=i % 2, sticky="ew", padx=(0 if i % 2 == 0 else 4, 4 if i % 2 == 0 else 0), pady=(0, 8))
            self.host_hint = tk.Label(inner, text="", font=F_BODY, fg=INK3, bg=PANEL, anchor="w", justify="left", wraplength=390)
            self.host_hint.pack(fill="x", pady=(6, 0))
            self._game_link(inner)
        self.refresh(once=True)

    def _game_link(self, parent):
        l = tk.Label(parent, text="No game yet? Get it free from the official site  \u2197", font=F_BODY, fg=INK2, bg=PANEL,
                     anchor="w", cursor="hand2")
        l.pack(fill="x", pady=(8, 0))
        l.bind("<Button-1>", lambda e: webbrowser.open(GAME_SITE))
        l.bind("<Enter>", lambda e: l.config(fg=INK))
        l.bind("<Leave>", lambda e: l.config(fg=INK2))

    def _dot_rows(self, parent, rows):
        box = tk.Frame(parent, bg=PANEL, highlightthickness=1, highlightbackground=LINE)
        box.pack(fill="x")
        for i, (key, text) in enumerate(rows):
            f = tk.Frame(box, bg=PANEL)
            f.pack(fill="x", padx=12, pady=(8 if i == 0 else 2, 8 if i == len(rows) - 1 else 2))
            dot = tk.Frame(f, width=8, height=8, bg=INK3)
            dot.pack(side="left", padx=(0, 10))
            dot.pack_propagate(False)
            tk.Label(f, text=text, font=F_BODY, fg=INK, bg=PANEL, anchor="w").pack(side="left")
            val = tk.Label(f, text="", font=F_BODY, fg=INK3, bg=PANEL, anchor="e")
            val.pack(side="right")
            self.dots[key] = (dot, val)

    def set_dot(self, key, state, text):
        if key in self.dots:
            dot, val = self.dots[key]
            dot.config(bg={True: OK, False: BAD, None: INK3}.get(state, WAIT))
            val.config(text=text)

    # ------------------------------------------------------------ status loop
    def target(self) -> str:
        if self.mode == "host":
            return f"127.0.0.1:{self.host_port()}"
        a = self.addr.get().strip() if hasattr(self, "addr") and self.addr.winfo_exists() else self.server_addr
        a = a.replace("http://", "").replace("https://", "").strip("/ ")
        if a and ":" not in a.strip("[]"):
            a += ":10035"
        return a

    def refresh(self, once=False):
        def work():
            t = self.target()
            health = None
            if t:
                try:
                    health = http_json(f"http://{t}/healthz", 2)
                except Exception:
                    health = None
            gr = game_running()
            px = bool(self.proxy and self.proxy.poll() is None)
            self.ui(self._apply_status, t, health, gr, px)
        threading.Thread(target=work, daemon=True).start()
        if not once:
            self.root.after(2500, self.refresh)

    def _apply_status(self, t, health, gr, px):
        if health:
            self.set_dot("server", True, "running" if self.mode == "host" else "online" if health.get("online") else "online play off")
        else:
            self.set_dot("server", False if t else None, "not running" if self.mode == "host" else "not reachable" if t else "enter an address")
        if self.mode == "host":
            on = bool(health and health.get("online"))
            self.set_dot("online", on if health else None, "yes" if on else "no")
            if hasattr(self, "host_hint") and self.host_hint.winfo_exists():
                self.host_hint.config(text=self.host_text(on))
        self.set_dot("proxy", True if px else None, f"127.0.0.1:{self.proxy_port}" if px else "off")
        self.set_dot("game", True if gr else None, "running" if gr else "not running")

    def host_text(self, online: bool) -> str:
        try:
            cfg = json.load(open(os.path.join(self.project, "config.json"), encoding="utf-8"))
            o = cfg.get("online") or {}
            addr = o.get("public_address") or "set your address in the admin panel"
            code = o.get("invite_code") or "shown in the admin panel"
        except (OSError, ValueError):
            addr, code = "", ""
        if not online:
            return "Only you can play. Turn friends on to host: they then sign up at your address with the invite code."
        return f"Friends go to http://{addr}/ and sign up with invite code {code}."

    # ------------------------------------------------------------ shared steps
    def game_exe(self, ask=True) -> str:
        g = self.settings.get("gameExe", "")
        if g and os.path.exists(g):
            return g
        for c in GAME_GUESSES:
            if os.path.exists(c):
                self.settings["gameExe"] = c
                store_settings(self.settings)
                return c
        if not ask:
            return ""
        if not self.ask_yes(APP_NAME, "Is the game installed on this PC?\n\nYes: pick its anados.exe.\n"
                                      "No: the official download page opens; install the game, start it once, then press Play again."):
            webbrowser.open(GAME_SITE)
            raise RuntimeError("Install the game from the official site, start it once, then press Play again.")
        ev, box = threading.Event(), {}

        def pick():
            box["p"] = filedialog.askopenfilename(title="Where is anados.exe?", filetypes=[("anados.exe", "anados.exe"), ("Programs", "*.exe")])
            ev.set()
        self.ui(pick)
        ev.wait()
        p = box.get("p") or ""
        if not p:
            raise RuntimeError("No game selected. Press Change game location and pick anados.exe.")
        self.settings["gameExe"] = os.path.normpath(p)
        store_settings(self.settings)
        return self.settings["gameExe"]

    def pick_game(self):
        p = filedialog.askopenfilename(title="Where is anados.exe?", filetypes=[("anados.exe", "anados.exe"), ("Programs", "*.exe")])
        if p:
            self.settings["gameExe"] = os.path.normpath(p)
            store_settings(self.settings)
            self.log(f"Game: {self.settings['gameExe']}", OK)

    def ask_yes(self, title, text) -> bool:
        ev, box = threading.Event(), {}

        def ask():
            box["v"] = messagebox.askyesno(title, text)
            ev.set()
        self.ui(ask)
        ev.wait()
        return bool(box.get("v"))

    def mitmdump(self) -> str:
        for d, _, files in os.walk(MITM_DIR):
            if "mitmdump.exe" in files:
                return os.path.join(d, "mitmdump.exe")
        if not self.ask_yes(APP_NAME, "First run: the game connection needs mitmproxy %s (about 85 MB, official build from "
                                      "downloads.mitmproxy.org).\n\nDownload it now?" % MITM_VER):
            raise RuntimeError("Cancelled. Press Play again when you want to set it up.")
        os.makedirs(APP_DIR, exist_ok=True)
        zpath = os.path.join(APP_DIR, "mitmproxy.zip")
        self.log("Downloading mitmproxy…", WAIT)
        with urllib.request.urlopen(MITM_URL, timeout=60) as r, open(zpath, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total:
                    self.log(f"Downloading mitmproxy… {done * 100 // total}%", WAIT)
        self.log("Unpacking…", WAIT)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(MITM_DIR)
        os.remove(zpath)
        for d, _, files in os.walk(MITM_DIR):
            if "mitmdump.exe" in files:
                return os.path.join(d, "mitmdump.exe")
        raise RuntimeError("mitmdump.exe was not in the download.")

    def ensure_ca(self, md: str):
        if not os.path.exists(CA_CER):
            self.log("Creating this PC's certificate…", WAIT)
            p = subprocess.Popen([md, "-q", "--listen-host", "127.0.0.1", "-p", str(free_port(18180))], creationflags=NO_WINDOW)
            for _ in range(80):
                if os.path.exists(CA_CER):
                    break
                time.sleep(0.25)
            p.kill()
        if not os.path.exists(CA_CER):
            raise RuntimeError(f"mitmproxy did not create its certificate ({CA_CER}).")
        if ca_trusted():
            return
        if not self.ask_yes(APP_NAME, "The game only uses HTTPS, so Windows must trust this PC's own connection certificate "
                                      "(made on this PC, for your Windows user only).\n\nWindows will ask you to confirm: click Yes.\n\nContinue?"):
            raise RuntimeError("The certificate is needed to connect.")
        subprocess.run(["certutil.exe", "-user", "-addstore", "Root", CA_CER], creationflags=NO_WINDOW)
        if not ca_trusted():
            raise RuntimeError("The certificate was not installed, so the game can't connect.")

    def ensure_proxy(self, upstream: str, host_key: str = ""):
        if self.proxy and self.proxy.poll() is None and self.proxy_for == upstream:
            return
        self.stop_proxy(quiet=True)
        md = self.mitmdump()
        self.ensure_ca(md)
        addon_src = bundled("proxy_redirect.py")
        addon = os.path.join(APP_DIR, "proxy_redirect.py")
        shutil.copy2(addon_src, addon)
        self.proxy_port = free_port(18080)
        env = dict(os.environ, LOCALANADOS_UPSTREAM=upstream, LOCALANADOS_HOST_KEY=host_key,
                   LOCALANADOS_PROXY_LOG=os.path.join(LOG_DIR, "proxy_traffic.log"))
        self.log("Starting the connection helper…", WAIT)
        out = open(os.path.join(LOG_DIR, "proxy.log"), "w", encoding="utf-8")
        self.proxy = subprocess.Popen([md, "--listen-host", "127.0.0.1", "-p", str(self.proxy_port), "-s", addon],
                                      env=env, stdout=out, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        self.proxy_for = upstream
        for _ in range(60):
            if port_open(self.proxy_port):
                return
            if self.proxy.poll() is not None:
                break
            time.sleep(0.25)
        raise RuntimeError("The connection helper did not start. See " + os.path.join(LOG_DIR, "proxy.log"))

    def launch_game(self):
        if game_running():
            self.log("The game is already running.", OK)
            return
        exe = self.game_exe()
        env = dict(os.environ, HTTP_PROXY=f"http://127.0.0.1:{self.proxy_port}",
                   HTTPS_PROXY=f"http://127.0.0.1:{self.proxy_port}", NO_PROXY="127.0.0.1,localhost")
        subprocess.Popen([exe], cwd=os.path.dirname(exe), env=env)
        self.log("Game started. Keep this window open while you play.", OK)

    # ------------------------------------------------------------ connect mode
    def play_connect(self):
        t = self.target()
        if not t:
            raise RuntimeError("Type the server address your friend gave you (for example 100.64.1.2:10035).")
        self.log(f"Checking {t}…", WAIT)
        try:
            h = http_json(f"http://{t}/healthz", 5)
        except Exception:
            raise RuntimeError(f"Can't reach {t}. Is the host's server running, and are you both on the same VPN "
                               "(Tailscale / Radmin) if you use one?")
        if not h.get("online"):
            raise RuntimeError("The server answered, but the host has not turned on online play.")
        self.server_addr = t
        self.settings["server"] = t
        store_settings(self.settings)
        self.ensure_proxy(t)
        self.launch_game()

    def open_url(self, path, local=False):
        t = f"127.0.0.1:{self.host_port()}" if local else self.target()
        if not t:
            self.log("Enter the server address first.", BAD)
            return
        webbrowser.open(f"http://{t}{path}")

    # ------------------------------------------------------------ host mode
    def host_port(self) -> int:
        try:
            return int(json.load(open(os.path.join(self.project, "config.json"), encoding="utf-8")).get("port", 10035))
        except (OSError, ValueError):
            return 10035

    def host_key(self) -> str:
        try:
            return open(os.path.join(self.project, "data", "host_key.txt"), encoding="utf-8").read().strip()
        except OSError:
            return ""

    def server_up(self) -> bool:
        try:
            return http_json(f"http://127.0.0.1:{self.host_port()}/healthz", 1.5).get("server") == "LocalAnaDos"
        except Exception:
            return False

    def ensure_server(self):
        if self.server_up():
            self.log("The server is running.", OK)
            return
        py = find_python()
        if not py:
            raise RuntimeError("Python is not installed. Install Python 3.12 or newer from python.org "
                               "(tick 'Add python.exe to PATH'), then press Start server again.")
        chk = subprocess.run([py, "-c", "import fastapi, uvicorn"], capture_output=True, creationflags=NO_WINDOW)
        if chk.returncode != 0:
            if not self.ask_yes(APP_NAME, "The server needs a few Python packages (fastapi, uvicorn, UnityPy, Pillow).\n\nInstall them now?"):
                raise RuntimeError("The server can't start without its packages.")
            self.log("Installing Python packages… (this can take a minute)", WAIT)
            r = subprocess.run([py, "-m", "pip", "install", "-r", os.path.join(self.project, "requirements.txt")],
                               capture_output=True, text=True, creationflags=NO_WINDOW)
            if r.returncode != 0:
                raise RuntimeError("Installing packages failed:\n" + (r.stderr or r.stdout)[-800:])
        os.makedirs(os.path.join(self.project, "logs"), exist_ok=True)
        if not os.path.exists(os.path.join(self.project, "data", "master", "master_merged.json")):
            self.log("First start: downloading game data and reading icons from your game… (a minute or two)", WAIT)
            r = subprocess.run([py, os.path.join(self.project, "tools", "first_run.py")], cwd=self.project,
                               capture_output=True, text=True, creationflags=NO_WINDOW)
            with open(os.path.join(self.project, "logs", "first_run.log"), "w", encoding="utf-8") as f:
                f.write((r.stdout or "") + (r.stderr or ""))
            if not os.path.exists(os.path.join(self.project, "data", "master", "master_merged.json")):
                raise RuntimeError("Could not download the game data. Check your internet and press Start server again.\n"
                                   "Details: " + os.path.join(self.project, "logs", "first_run.log"))
        self.log("Starting the server…", WAIT)
        out = open(os.path.join(self.project, "logs", "server.log"), "w", encoding="utf-8")
        self.server_proc = subprocess.Popen([py, "-m", "server.app"], cwd=self.project, stdout=out,
                                            stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        for _ in range(80):
            if self.server_up():
                self.log("Server ready.", OK)
                return
            if self.server_proc.poll() is not None:
                break
            time.sleep(0.25)
        raise RuntimeError("The server did not start. See " + os.path.join(self.project, "logs", "server.log"))

    def play_host(self):
        self.ensure_server()
        self.ensure_proxy(f"127.0.0.1:{self.host_port()}", self.host_key())
        self.launch_game()

    def open_admin(self):
        def go():
            self.ensure_server()
            k = self.host_key()
            webbrowser.open(f"http://127.0.0.1:{self.host_port()}/admin" + (f"?key={k}" if k else ""))
        self.run_bg(go)

    def toggle_online(self):
        py = find_python()
        if not py:
            raise RuntimeError("Python is not installed.")
        cfgp = os.path.join(self.project, "config.json")
        cfg = json.load(open(cfgp, encoding="utf-8"))
        now_on = bool((cfg.get("online") or {}).get("enabled"))
        if not now_on and not self.ask_yes(APP_NAME, "Let friends connect to this PC?\n\nThe server will listen on your network "
                                                     "(port %d). Friends need your address and the invite code from the admin panel. "
                                                     "A private VPN such as Tailscale is the safest way to share it." % self.host_port()):
            return
        cfg.setdefault("online", {})["enabled"] = not now_on
        with open(cfgp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        # the listening address changes, so the server restarts (only if this window started it)
        if self.server_proc and self.server_proc.poll() is None:
            self.server_proc.terminate()
            self.server_proc.wait(10)
            self.server_proc = None
            self.ensure_server()
            self.log("Friends can connect now." if not now_on else "Online play is off. Only you can play.", OK)
        elif self.server_up():
            self.log("Saved. Close the other server window and press Start server to apply it.", WAIT)
        else:
            self.log("Saved. It applies when the server starts.", OK)

    def firewall(self):
        port = self.host_port()
        rule = f"LocalAnaDos server (TCP {port})"
        cmd = (f"if (-not (Get-NetFirewallRule -DisplayName '{rule}' -EA SilentlyContinue)) {{ New-NetFirewallRule -DisplayName '{rule}' "
               f"-Direction Inbound -Action Allow -Protocol TCP -LocalPort {port} -Profile Private,Domain,Public | Out-Null }}")
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile -Command \"{cmd}\"'"],
                           creationflags=NO_WINDOW)
            self.log("Firewall rule added (if you clicked Yes).", OK)
        except Exception as e:
            self.log(f"Firewall: {e}", BAD)

    # ------------------------------------------------------------ stop / close
    def stop_proxy(self, quiet=False):
        if self.proxy and self.proxy.poll() is None:
            self.proxy.terminate()
            try:
                self.proxy.wait(5)
            except subprocess.TimeoutExpired:
                self.proxy.kill()
        self.proxy = None
        self.proxy_for = ""
        if not quiet:
            self.log("Connection helper stopped.", INK2)

    def stop_all(self):
        self.stop_proxy(quiet=True)
        if self.server_proc and self.server_proc.poll() is None:
            self.server_proc.terminate()
        self.server_proc = None
        self.log("Stopped the helper and the server this window started.", INK2)

    def on_close(self):
        if game_running() and (self.proxy or self.server_proc):
            if not messagebox.askyesno(APP_NAME, "The game is still running. Closing this window disconnects it.\n\nClose anyway?"):
                return
        self.stop_all()
        self.root.destroy()


def main():
    root = tk.Tk()
    try:
        root.iconbitmap(default=os.path.join(getattr(sys, "_MEIPASS", base_dir()), "icon.ico"))
    except tk.TclError:
        pass
    Launcher(root)
    root.mainloop()


if __name__ == "__main__":
    main()
