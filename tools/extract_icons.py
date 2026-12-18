"""
Extract GM-panel icons from the game's local Addressables bundle cache into data/icons/.

Source: %USERPROFILE%/AppData/LocalLow/Unity/Habbit_AnaDosR/<folder>/<hash>/__data (Unity bundles the game
already downloaded). Nothing is fetched from the internet.

Exports (PNG, longest side <= 160 px):
  data/icons/unit/<unit_id>.png        from FS_<unit>_<rank>   (lowest rank wins; rank 1 = base art)
  data/icons/unit_r/<unit_id>_<rank>.png  every rank, for the promotion picker
  data/icons/item/<item_id>.png        from ItemIcon_<id>
  data/icons/weapon/<equipment_id>.png from WeaponIcon_<id>
  data/icons/class/<n>.png             from ClassIcon_<n>
  data/icons/skill/<id>.png            from SkillIcon_<id>
and data/icons/index.json  {"unit": [...ids], "item": [...], ...}

Incremental: bundles already scanned (by path + mtime) are skipped on the next run.
Usage:  python tools/extract_icons.py [--force]
"""
import json
import os
import re
import sys
import time

import UnityPy
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "icons")
CACHE = os.path.join(os.environ.get("USERPROFILE", ""), "AppData", "LocalLow", "Unity", "Habbit_AnaDosR")
STATE = os.path.join(OUT, "_scan_state.json")
MAX_SIDE = 160

PATTERNS = [
    (re.compile(r"^FS_(\d+)_(\d+)$"), "unit"),
    (re.compile(r"^ItemIcon_(\d+)$"), "item"),
    (re.compile(r"^WeaponIcon_(\d+)$"), "weapon"),
    (re.compile(r"^ClassIcon_(\d+)$"), "class"),
    (re.compile(r"^SkillIcon_(\d+)$"), "skill"),
]


def classify(name: str):
    for rx, kind in PATTERNS:
        m = rx.match(name or "")
        if m:
            return kind, m.groups()
    return None, None


def save_png(img: Image.Image, path: str) -> None:
    img = img.convert("RGBA")
    w, h = img.size
    s = MAX_SIDE / max(w, h)
    if s < 1:
        img = img.resize((max(1, int(w * s)), max(1, int(h * s))), Image.LANCZOS)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.save(path, optimize=True)


def main() -> int:
    force = "--force" in sys.argv
    os.makedirs(OUT, exist_ok=True)
    state = {}
    if os.path.exists(STATE) and not force:
        state = json.load(open(STATE, encoding="utf-8"))
    files = []
    for d1 in os.listdir(CACHE):
        p1 = os.path.join(CACHE, d1)
        if not os.path.isdir(p1):
            continue
        for d2 in os.listdir(p1):
            f = os.path.join(p1, d2, "__data")
            if os.path.isfile(f):
                files.append(f)
    print(f"{len(files)} cached bundles", flush=True)
    t0 = time.time()
    exported = 0
    unit_rank_seen = {}
    for i, f in enumerate(files):
        key = f"{f}|{int(os.path.getmtime(f))}"
        if state.get(key) is not None:
            continue
        found = 0
        try:
            env = UnityPy.load(f)
            # Prefer Sprites (cropped); fall back to the Texture2D of the same name.
            by_name = {}
            for obj in env.objects:
                if obj.type.name not in ("Sprite", "Texture2D"):
                    continue
                try:
                    name = obj.peek_name()
                except Exception:
                    continue
                kind, g = classify(name)
                if not kind:
                    continue
                prev = by_name.get(name)
                if prev is None or (prev.type.name == "Texture2D" and obj.type.name == "Sprite"):
                    by_name[name] = obj
            for name, obj in by_name.items():
                kind, g = classify(name)
                try:
                    img = obj.read().image
                except Exception as e:  # noqa: BLE001
                    print(f"  ! {name}: {e}", flush=True)
                    continue
                if kind == "unit":
                    uid, rank = int(g[0]), int(g[1])
                    save_png(img, os.path.join(OUT, "unit_r", f"{uid}_{rank}.png"))
                    if uid not in unit_rank_seen or rank < unit_rank_seen[uid]:
                        unit_rank_seen[uid] = rank
                        save_png(img, os.path.join(OUT, "unit", f"{uid}.png"))
                else:
                    save_png(img, os.path.join(OUT, kind, f"{int(g[0])}.png"))
                found += 1
        except Exception as e:  # noqa: BLE001
            print(f"  ! bundle {f}: {e}", flush=True)
        state[key] = found
        exported += found
        if i % 250 == 0:
            print(f"[{i}/{len(files)}] {exported} icons, {time.time() - t0:.0f}s", flush=True)
            json.dump(state, open(STATE, "w", encoding="utf-8"))
    json.dump(state, open(STATE, "w", encoding="utf-8"))
    # Base unit icon: rank 1 if present (previous runs may have written a higher rank first)
    ur = os.path.join(OUT, "unit_r")
    if os.path.isdir(ur):
        best = {}
        for fn in os.listdir(ur):
            m = re.match(r"(\d+)_(\d+)\.png$", fn)
            if m:
                uid, rank = int(m.group(1)), int(m.group(2))
                if uid not in best or rank < best[uid]:
                    best[uid] = rank
        os.makedirs(os.path.join(OUT, "unit"), exist_ok=True)
        for uid, rank in best.items():
            dst = os.path.join(OUT, "unit", f"{uid}.png")
            src = os.path.join(ur, f"{uid}_{rank}.png")
            if not os.path.exists(dst):
                Image.open(src).save(dst)
    index = {}
    for kind in ("unit", "item", "weapon", "class", "skill"):
        d = os.path.join(OUT, kind)
        index[kind] = sorted(int(x[:-4]) for x in os.listdir(d) if x.endswith(".png")) if os.path.isdir(d) else []
    if os.path.isdir(ur):
        index["unit_ranks"] = sorted(x[:-4] for x in os.listdir(ur) if x.endswith(".png"))
    json.dump(index, open(os.path.join(OUT, "index.json"), "w", encoding="utf-8"))
    print("DONE", {k: len(v) for k, v in index.items()}, f"{time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
