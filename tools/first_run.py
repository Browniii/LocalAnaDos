"""
First-run setup for a fresh LocalAnaDos server folder (the GitHub download ships no game data).

  python tools/first_run.py          (the launcher runs this by itself when data is missing)

1. Game data tables: asks the official API for the master data bundle and the scout list, exactly what the
   game itself downloads at start-up, and caches them in data/master/.
2. Icons and English text for the GM panel: read from YOUR installed game's local asset cache
   (tools/extract_icons.py, tools/extract_localize.py). Skipped if the game has not been run on this PC yet.
Nothing is uploaded anywhere.
"""
import json
import os
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MASTER_DIR = os.path.join(ROOT, "data", "master")
API = "https://api.anothereidos-r.net"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "ANADOS/",
           "X-Unity-Version": "6000.3.6f1"}
sys.path.insert(0, ROOT)
# ApiMaster.MASTER_ID: ANNOUNCE, STORY, EVENT, UNIT, INTERACT, EQUIPMENT, PRODUCT, SHOP_RECOMMEND, GACHA,
# EQUIPMENT_GACHA, ITEM, LOGIN_BONUS
GROUPS = (100, 1001, 2001, 3001, 3101, 4001, 6001, 7001, 8001, 8101, 9001, 9101)


def fetch(path: str, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(f"{API}/{path}", data=data, headers=HEADERS, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def write(name: str, obj) -> None:
    p = os.path.join(MASTER_DIR, name)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def master_data() -> bool:
    os.makedirs(MASTER_DIR, exist_ok=True)
    have = os.path.exists(os.path.join(MASTER_DIR, "master_merged.json"))
    if not have:
        print("Downloading game data tables from the official server...", flush=True)
        ret = {}
        body = {}
        for gid in GROUPS:  # one request per group, like the game (ApiMaster.SetSendParamater)
            body = fetch("master/bundle", {"groups": [gid]})
            part = body.get("ret")
            if isinstance(part, dict):
                ret.update({k: v for k, v in part.items() if v})
        if not ret:
            print("  The official server did not return data. Try again later.", flush=True)
            return False
        write("master_merged.json", ret)
        print(f"  {len(ret)} tables saved.", flush=True)
    if not os.path.exists(os.path.join(MASTER_DIR, "master_world_gacha_housing.json")):
        print("Downloading the scout list...", flush=True)
        write("master_world_gacha_housing.json", fetch("master/world_gacha_housing"))
    return True


def icons_and_text() -> None:
    icons = os.path.join(ROOT, "data", "icons")
    if os.path.isdir(icons) and len(os.listdir(icons)) > 2:
        return
    for tool in ("extract_localize.py", "extract_icons.py"):
        print(f"Running {tool} (reads your game's local cache)...", flush=True)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", tool)], cwd=ROOT)
        if r.returncode != 0:
            print(f"  {tool} skipped: start the game once on this PC so its cache exists, then run this again.", flush=True)


def main() -> int:
    ok = master_data()
    icons_and_text()
    print("First-run setup done." if ok else "First-run setup incomplete.", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
