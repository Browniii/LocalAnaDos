"""
Helpers for reading the Cpp2IL output in docs/ (diffable C# + ISIL dump).

  python tools/isil_tools.py method <ClassFile> <MethodName>   -> annotated disassembly (calls resolved to names)
  python tools/isil_tools.py rva <0xRVA>                         -> method name at that RVA
  python tools/isil_tools.py class <ClassName>                   -> fields/methods of a class (diffable C#)
"""
import os
import pickle
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CS_DIR = os.path.join(ROOT, "docs", "cpp2il_cs", "DiffableCs")
ISIL_DIR = os.path.join(ROOT, "docs", "cpp2il_isil", "IsilDump")
INDEX = os.path.join(ROOT, "docs", "cpp2il_rva_index.pkl")
IMAGE_BASE = 0x180000000

_ADDR = re.compile(r'RVA = "0x([0-9A-F]+)"')
_CLASS = re.compile(r"^\s*(?:public|internal|private|protected)?\s*(?:static\s+|sealed\s+|abstract\s+)*(?:class|struct|enum|interface)\s+(\S+)")


def build_index():
    idx = {}
    for dp, _, fs in os.walk(CS_DIR):
        for f in fs:
            if not f.endswith(".cs"):
                continue
            path = os.path.join(dp, f)
            cls_stack = []
            pending = None
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    m = _CLASS.match(line)
                    if m:
                        cls_stack = [m.group(1)]
                    a = _ADDR.search(line)
                    if a:
                        pending = int(a.group(1), 16)
                        continue
                    s = line.strip()
                    if pending is not None and s and not s.startswith("["):
                        owner = cls_stack[-1] if cls_stack else f[:-3]
                        idx.setdefault(pending, f"{owner} :: {s.rstrip('{ }').strip()}")
                        pending = None
    with open(INDEX, "wb") as fh:
        pickle.dump(idx, fh)
    return idx


def load_index():
    if os.path.exists(INDEX):
        with open(INDEX, "rb") as fh:
            return pickle.load(fh)
    return build_index()


def find_isil_file(cls):
    for dp, _, fs in os.walk(ISIL_DIR):
        if cls + ".txt" in fs:
            return os.path.join(dp, cls + ".txt")
    return None


def method_disasm(cls, meth):
    path = find_isil_file(cls)
    if not path:
        return f"no ISIL file for {cls}"
    out, on = [], False
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if line.startswith("Method:"):
                if on:
                    break
                on = re.search(r"\b" + re.escape(meth) + r"\(", line) is not None
            if on:
                if line.startswith("ISIL:"):
                    break
                out.append(line.rstrip("\n"))
    idx = load_index()
    res = []
    for l in out:
        m = re.search(r"call\s+0*([0-9A-F]+)h", l)
        if m:
            rva = int(m.group(1), 16) - IMAGE_BASE
            name = idx.get(rva)
            if name:
                l = f"{l}    ; {name}"
        res.append(l)
    return "\n".join(res)


def class_summary(cls):
    for dp, _, fs in os.walk(CS_DIR):
        if cls + ".cs" in fs:
            with open(os.path.join(dp, cls + ".cs"), encoding="utf-8", errors="ignore") as fh:
                return "\n".join(
                    l.rstrip() for l in fh
                    if l.strip() and not l.strip().startswith("[")
                )
    return f"no class file {cls}"


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "index":
        print(len(build_index()), "methods indexed")
    elif cmd == "rva":
        print(load_index().get(int(sys.argv[2], 16)))
    elif cmd == "method":
        print(method_disasm(sys.argv[2], sys.argv[3]))
    elif cmd == "class":
        print(class_summary(sys.argv[2]))
