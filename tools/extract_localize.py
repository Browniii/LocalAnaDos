"""
Extract the game's English (and Japanese) text tables from the local Addressables bundle cache into
data/localize/<Table>_<LANG>.json  ({"<category>:<No>": "text", ...}) for the GM panel.

The tables are Odin-serialized LocalizeMasterV2 assets (List<LocalizeDataV2 {int category; long No; string text}>).
This reads Odin's binary format (Sirenix BinaryDataWriter) directly. Nothing is fetched from the internet.
Usage: python tools/extract_localize.py
"""
import json
import os
import re
import struct
import sys

import UnityPy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "localize")
CACHE = os.path.join(os.environ.get("USERPROFILE", ""), "AppData", "LocalLow", "Unity", "Habbit_AnaDosR")
NAME_RX = re.compile(r"^Localize(\w+?)_(EN|JP|CN)_Master$")


class OdinReader:
    def __init__(self, b: bytes):
        self.b, self.i = b, 0

    def u8(self):
        v = self.b[self.i]
        self.i += 1
        return v

    def i32(self):
        v = struct.unpack_from("<i", self.b, self.i)[0]
        self.i += 4
        return v

    def i64(self):
        v = struct.unpack_from("<q", self.b, self.i)[0]
        self.i += 8
        return v

    def string(self):
        wide = self.u8()
        n = self.i32()
        if wide:
            s = self.b[self.i:self.i + 2 * n].decode("utf-16-le", "replace")
            self.i += 2 * n
        else:
            s = self.b[self.i:self.i + n].decode("latin1")
            self.i += n
        return s

    def type_entry(self):
        t = self.u8()
        if t == 47:  # TypeName: id + name
            self.i32()
            self.string()
        elif t == 48:  # TypeID
            self.i32()
        elif t == 46:  # UnnamedNull
            pass
        else:
            self.i -= 1

    def records(self):
        """Yield (category, No, text) for every LocalizeDataV2 node."""
        cur = {}
        sizes = {15: 1, 16: 1, 17: 1, 18: 1, 19: 2, 20: 2, 21: 2, 22: 2, 23: 4, 24: 4, 25: 4, 26: 4,
                 27: 8, 28: 8, 29: 8, 30: 8, 31: 4, 32: 4, 33: 8, 34: 8, 35: 16, 36: 16, 37: 2, 38: 2,
                 41: 16, 42: 16, 43: 1, 44: 1}
        while self.i < len(self.b):
            t = self.u8()
            named = t in (1, 3, 9, 11, 13, 15, 17, 19, 21, 23, 25, 27, 29, 31, 33, 35, 37, 39, 41, 43, 45, 50)
            name = self.string() if named else None
            if t in (1, 2):  # start of reference node: type entry + node id
                self.type_entry()
                self.i32()
                cur = {}
            elif t in (3, 4):  # start of struct node: type entry
                self.type_entry()
                cur = {}
            elif t == 5:  # end of node
                if "text" in cur and "No" in cur:
                    yield cur.get("category", 0), cur["No"], cur["text"]
                cur = {}
            elif t == 6:  # start of array
                self.i64()
            elif t == 7:
                pass
            elif t == 8:  # primitive array
                n, sz = self.i32(), self.i32()
                self.i += n * sz
            elif t in (9, 10, 11, 12):
                self.i32()
            elif t in (13, 14):
                self.i += 16
            elif t in (39, 40):
                cur[name] = self.string()
            elif t in (23, 24):
                cur[name] = self.i32()
            elif t in (27, 28):
                cur[name] = self.i64()
            elif t in sizes:
                self.i += sizes[t]
            elif t in (45, 46):
                cur[name] = None
            elif t in (50, 51):
                self.string()
            elif t == 47:
                self.i32()
                self.string()
            elif t == 48:
                self.i32()
            elif t == 49:
                return
            else:
                raise ValueError(f"unknown Odin entry {t} at {self.i - 1}")


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    done = 0
    for d1 in os.listdir(CACHE):
        p1 = os.path.join(CACHE, d1)
        if not os.path.isdir(p1):
            continue
        for d2 in os.listdir(p1):
            f = os.path.join(p1, d2, "__data")
            if not os.path.isfile(f):
                continue
            try:
                env = UnityPy.load(f)
            except Exception:
                continue
            for o in env.objects:
                if o.type.name != "MonoBehaviour":
                    continue
                try:
                    name = o.peek_name()
                except Exception:
                    continue
                m = NAME_RX.match(name or "")
                if not m:
                    continue
                tt = o.read_typetree()
                raw = bytes(tt["serializationData"]["SerializedBytes"])
                table = {}
                try:
                    for cat, no, text in OdinReader(raw).records():
                        table[f"{cat}:{no}"] = text
                except Exception as e:  # noqa: BLE001
                    print(f"  ! {name}: {e} (kept {len(table)})")
                dst = os.path.join(OUT, f"{m.group(1)}_{m.group(2)}.json")
                json.dump(table, open(dst, "w", encoding="utf-8"), ensure_ascii=False)
                print(f"{name}: {len(table)} strings", flush=True)
                done += 1
    print("DONE", done)
    return 0


if __name__ == "__main__":
    sys.exit(main())
