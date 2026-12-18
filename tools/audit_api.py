"""
API contract audit: compares every client API (from the decompiled game, docs/cpp2il_*) with what the
local server actually returns, the way Newtonsoft.Json would deserialize it on the client.

  python tools/audit_api.py            -> report to stdout + docs/api_audit_report.md

Runs the server in-process on a spare port against a COPY of data/save.json (restored afterwards).
"""
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
CS = os.path.join(ROOT, "docs", "cpp2il_cs", "DiffableCs", "Assembly-CSharp")
ISIL = os.path.join(ROOT, "docs", "cpp2il_isil", "IsilDump", "Assembly-CSharp")
REPORT = os.path.join(ROOT, "docs", "api_audit_report.md")
PORT = 10099
UUID = "local-anados-0001"

# ---------------------------------------------------------------- C# model parsing

FIELD_RE = re.compile(r"^(\t*)(?:public|internal|private|protected)\s+(?!static|const|override|abstract|virtual)([\w\.\[\]<>,`\s]+?)\s+(\w+);\s*//Field offset")
TYPE_RE = re.compile(r"^(\t*)(?:public|internal|private|protected)?\s*(?:static\s+|sealed\s+|abstract\s+)*(class|struct|enum)\s+(\w+)(?:\s*:\s*([^{]+))?")
CONST_RE = re.compile(r'const string (\w+) = "([^"]*)"')

classes: Dict[str, Dict[str, Any]] = {}   # qualified name ("Outer.Inner" or "Outer") -> info


def parse_cs_file(path: str) -> None:
    stack: List[Tuple[int, str]] = []
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            m = TYPE_RE.match(line)
            if m:
                depth = len(m.group(1))
                while stack and stack[-1][0] >= depth:
                    stack.pop()
                name = m.group(3)
                qual = ".".join([s[1] for s in stack] + [name])
                classes[qual] = {"kind": m.group(2), "fields": [], "bases": (m.group(4) or "").strip(), "consts": {}, "enum": []}
                stack.append((depth, name))
                continue
            if not stack:
                continue
            cur = ".".join(s[1] for s in stack)
            f = FIELD_RE.match(line)
            if f and len(f.group(1)) > stack[-1][0]:
                classes[cur]["fields"].append((f.group(2).strip(), f.group(3)))
                continue
            c = CONST_RE.search(line)
            if c:
                classes[cur]["consts"][c.group(1)] = c.group(2)


def resolve_type(tname: str, ctx: str) -> Optional[str]:
    """Find a class key for a type name used inside class ctx (nested lookup first)."""
    parts = ctx.split(".")
    for i in range(len(parts), 0, -1):
        cand = ".".join(parts[:i] + [tname])
        if cand in classes:
            return cand
    if tname in classes:
        return tname
    for k in classes:
        if k.endswith("." + tname):
            return k
    return None


# ---------------------------------------------------------------- Newtonsoft-like validation

INTS = {"int", "long", "short", "byte", "uint", "ulong", "ushort", "sbyte", "Int32", "Int64", "Int16", "UInt32", "UInt64"}
FLOATS = {"float", "double", "decimal", "Single", "Double"}


def check(value: Any, tname: str, ctx: str, path: str, issues: List[Tuple[str, str]], depth: int = 0) -> None:
    if depth > 12:
        return
    t = tname.strip()
    if t.endswith("[]") or t.startswith("List<") or t.startswith("List`1<"):
        inner = t[:-2] if t.endswith("[]") else t[t.index("<") + 1:-1]
        if value is None:
            issues.append(("null-array", f"{path}: {t} is null (client code may iterate it -> NullReferenceException)"))
            return
        if not isinstance(value, list):
            issues.append(("TYPE", f"{path}: expected array {t}, got {type(value).__name__} -> JsonSerializationException"))
            return
        for i, v in enumerate(value[:3]):
            check(v, inner, ctx, f"{path}[{i}]", issues, depth + 1)
        return
    if t.startswith("Dictionary"):
        if value is not None and not isinstance(value, dict):
            issues.append(("TYPE", f"{path}: expected object (Dictionary), got {type(value).__name__}"))
        return
    if t in INTS:
        if value is None:
            issues.append(("TYPE", f"{path}: {t} is null -> JsonSerializationException"))
        elif isinstance(value, bool) or isinstance(value, (dict, list)):
            issues.append(("TYPE", f"{path}: expected {t}, got {type(value).__name__}"))
        elif isinstance(value, float) and not value.is_integer():
            issues.append(("TYPE", f"{path}: expected {t}, got non-integer {value}"))
        elif isinstance(value, str):
            try:
                int(value)
                issues.append(("coerce", f"{path}: {t} sent as string {value!r} (Newtonsoft converts it)"))
            except ValueError:
                issues.append(("TYPE", f"{path}: expected {t}, got non-numeric string {value!r}"))
        return
    if t in FLOATS:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            issues.append(("TYPE", f"{path}: expected {t}, got {type(value).__name__}"))
        return
    if t in ("bool", "Boolean"):
        if not isinstance(value, (bool, int)):
            issues.append(("TYPE", f"{path}: expected bool, got {type(value).__name__}"))
        return
    if t in ("string", "String"):
        if isinstance(value, (dict, list)):
            issues.append(("TYPE", f"{path}: expected string, got {type(value).__name__} -> JsonReaderException"))
        return
    if t in ("DateTime", "object", "Object", "JObject", "JToken"):
        return
    key = resolve_type(t, ctx)
    if key is None:
        return
    info = classes[key]
    if info["kind"] == "enum":
        if not isinstance(value, (int, str)):
            issues.append(("TYPE", f"{path}: expected enum {t}, got {type(value).__name__}"))
        return
    if value is None:
        issues.append(("null-object", f"{path}: {t} is null"))
        return
    if not isinstance(value, dict):
        issues.append(("TYPE", f"{path}: expected object {t}, got {type(value).__name__} -> JsonSerializationException"))
        return
    for ftype, fname in all_fields(key):
        if fname not in value:
            ft = ftype.strip()
            ref = ft.endswith("[]") or ft.startswith("List") or (resolve_type(ft, key) and classes[resolve_type(ft, key)]["kind"] != "enum")
            issues.append(("missing-ref" if ref else "missing", f"{path}.{fname} ({ft}) not sent"))
            continue
        check(value[fname], ftype, key, f"{path}.{fname}", issues, depth + 1)


def all_fields(key: str) -> List[Tuple[str, str]]:
    """Fields including base classes; a derived field with the same name hides the base one (C# 'new')."""
    own = list(classes[key]["fields"])
    base = classes[key]["bases"].split(",")[0].strip() if classes[key]["bases"] else ""
    inherited: List[Tuple[str, str]] = []
    if base and not (base.startswith("I") and base[1:2].isupper()):
        bk = resolve_type(base, key)
        if bk and bk != key:
            inherited = all_fields(bk)
    names = {n for _, n in own}
    return [f for f in inherited if f[1] not in names] + own


# ---------------------------------------------------------------- client API catalogue

def isil_method(cls_file: str, meth: str) -> List[str]:
    path = os.path.join(ISIL, cls_file + ".txt")
    if not os.path.exists(path):
        return []
    lines, on, isil = [], False, False
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if line.startswith("Method:"):
                if on:
                    break
                on = re.search(r"\b" + re.escape(meth) + r"\(", line) is not None
                isil = False
                continue
            if on and line.startswith("ISIL:"):
                isil = True
                continue
            if on and isil:
                lines.append(line.rstrip("\n"))
    return lines


def api_urls(api: str) -> List[str]:
    """URL templates from GetApi(): consts + string literals concatenated (vars become {})."""
    urls = []
    for v in classes.get(api, {}).get("consts", {}).values():
        if "/" in v or v.startswith("api") or v in ("ott",):
            urls.append(re.sub(r"\{\d\}", "{}", v))
    lits = []
    for l in isil_method(api, "GetApi"):
        for s in re.findall(r'"((?:[^"\\]|\\.)*)"', l):
            if s.startswith("il2cpp_") or s in ("SzArrayNew",):
                continue
            lits.append(s)
    # ISIL may list pieces out of order; rebuild as base + "{}" + "/piece" ... (vars between pieces)
    bases, pieces = [], []
    for s_ in lits:
        if re.match(r"^(api|apiext|master|payment|web|download|ott)\b", s_):
            if s_ not in bases:
                bases.append(s_)
        elif s_.startswith("/") or s_.startswith("?"):
            if s_ not in pieces:
                pieces.append(s_)
    mids = [p for p in pieces if p.endswith("/")]          # e.g. "/unit/"  (a variable follows)
    ends = [p for p in pieces if not p.endswith("/")] or [""]  # alternative endings, e.g. "/item/use"
    for b in bases:
        for e in ends:
            u = b
            for pc in mids + ([e] if e else []):
                if u.endswith("/"):
                    u += "{}"
                u += pc
            if u.endswith("/"):
                u += "{}"
            urls.append(u)
    clean = []
    for u in urls:
        u = re.sub(r"\{\}\{\}", "{}", u)
        if u.endswith("/") and "player/" in u:
            u += "{}"
        if u not in clean:
            clean.append(u)
    return clean


RESP_OVERRIDES = {
    "ApiChangeArt": "ApiResponseUnitChangeArtBase",
    "ApiPromote": "ApiResponseUnitPromoteBase",
    "ApiSkillLevelup": "ApiResponseUnitSkillLevelupBase",
    "ApiEquipmentsExpUp": "ApiResponseEquipmentExpUpBase",
    "ApiEquipmentGacha": "ApiResponseWeaponGachaBase",
    "ApiExecuteGacha2": "ApiResponseExecuteGacha2Base",
    "ApiMaster": "ApiResponseMasterBase",
    "ApiFavorite": "ApiResponseFavoriteBase",
    "ApiRecommendedPlayer": "ApiResponseRecommendedPlayerParamBase",
    "ApiLauncherLogin": "ApiResponseLauncherLoginBase",
    "ApiItemExchange": "ApiResponseItemUseBase",
    "ApiUseEternalRing": "ApiResponseUnitPromoteBase",
    "ApiPresent2": "ApiResponsePresentBase",
    "ApiFriendSearch": "ApiResponseFriendBase",
    "ApiFriendUpdate": "ApiResponseFriendBase",
    "ApiGacha2HousingPlayer": "ApiResponseGacha2HousingBase",
    "ApiMailDelete": "ApiResponseMailBase",
    "ApiPlayer": "ApiResponseBase",
    "ApiLang": "ApiResponseBase",
    "ApiStaminaRecover": "ApiResponseBase",
    "ApiPurchase2WebviewExec": "ApiResponse2",
    "ApiPurchase2BitCashExec": "ApiResponse2",
    "ApiPurchasePaypalExec": "ApiResponsePayPal",
    "ApiPurchaseUnionPayExec": "ApiResponseUnionPay",
    "ApiCreateSessionAmazonPay": "ApiResponseAmazonPaySession",
    "ApiPurchaseGetOneTimeToken": "ApiResponsePurchaseOtt",
    "ApiPurchaseGMOGetCardList": "ApiResponsePurchaseGetCard",
    "ApiPurchaseGMOExecSeq": "ApiResponseBase",
    "ApiPurchaseGMOExecNumber": "ApiResponseBase",
    "ApiPurchaseGMO3d2ExecSeq": "ApiResponseGMO3d2",
    "ApiPurchaseGMO3d2SecureExecNumber": "ApiResponseGMO3d2",
    "ApiPurchaseGMORemoveSeq": "ApiResponseBase",
    "ApiPaymentDvs": "ApiResponsePaymentDvsBase",
}


def response_for(api: str) -> Optional[str]:
    if api in RESP_OVERRIDES and RESP_OVERRIDES[api] in classes:
        return RESP_OVERRIDES[api]
    stem = api[3:]
    for cand in (f"ApiResponse{stem}Base", f"ApiResponseUnit{stem}Base", f"ApiResponse{stem}sBase", f"ApiResponse{stem.rstrip('s')}Base"):
        if cand in classes:
            return cand
    return None


def api_methods(api: str) -> List[str]:
    """HTTP methods per the client's IsPost(): constant -> one method, field-driven -> both (GET first)."""
    isil = isil_method(api, "IsPost")
    consts = [l for l in isil if re.search(r"Move (?:rax|eax|al), [01]\b", l)]
    reads_field = any(re.search(r"Move (?:rax|eax|al), \[r", l) or "Move rax, [" in l or "Move al, [" in l for l in isil)
    if consts and not reads_field:
        return ["POST"] if consts[-1].strip().endswith("1") else ["GET"]
    return ["GET", "POST"]


def sample_body(api: str) -> Any:
    key = f"{api}.SendParamater"
    if key not in classes:
        return {}
    return sample_obj(key, 0)


def sample_obj(key: str, depth: int) -> Any:
    out = {}
    for ft, fn in classes[key]["fields"]:
        out[fn] = sample_val(ft, key, depth + 1)
    return out


def sample_val(ft: str, ctx: str, depth: int) -> Any:
    ft = ft.strip()
    if depth > 5:
        return None
    if ft.endswith("[]") or ft.startswith("List"):
        inner = ft[:-2] if ft.endswith("[]") else ft[ft.index("<") + 1:-1]
        v = sample_val(inner, ctx, depth + 1)
        return [v] if v is not None else []
    if ft in INTS:
        return 1
    if ft in FLOATS:
        return 1.0
    if ft in ("bool", "Boolean"):
        return False
    if ft in ("string", "String"):
        return ""
    k = resolve_type(ft, ctx)
    if k and classes[k]["kind"] != "enum":
        return sample_obj(k, depth)
    return 1


# ---------------------------------------------------------------- server run

def start_server():
    import uvicorn
    from server.app import create_app
    app = create_app()
    cfg = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error")
    srv = uvicorn.Server(cfg)
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/admin/api/status", timeout=1)
            return srv
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def call(method: str, url: str, body: Any) -> Tuple[int, Any]:
    data = json.dumps(body).encode() if method == "POST" else None
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/{url}", data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            js = json.loads(r.read().decode("utf-8", "ignore") or "null")
            if r.headers.get("X-LocalAnaDos-Unhandled") == "1":
                return 404, {"unhandled": True}
            return r.status, js
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "ignore") or "null")
        except Exception:
            return e.code, None
    except Exception as e:
        return -1, str(e)


SKIP_PREFIX = ("download/",)


def main():
    for f in os.listdir(CS):
        if f.endswith(".cs"):
            parse_cs_file(os.path.join(CS, f))
    apis = sorted(k for k, v in classes.items()
                  if "." not in k and k.startswith("Api") and not k.startswith("ApiResponse")
                  and "IApi" in v["bases"])

    from server.config import SAVE_PATH
    backup = SAVE_PATH + ".audit_bak"
    if os.path.exists(SAVE_PATH):
        shutil.copy2(SAVE_PATH, backup)
    srv = start_server()
    rows = []
    try:
        for api in apis:
            urls = api_urls(api)
            resp = response_for(api)
            body = sample_body(api)
            if not urls:
                rows.append((api, "-", resp, "NO-URL", [("info", "could not derive URL from GetApi()")]))
                continue
            for u in urls:
                if u.startswith(SKIP_PREFIX):
                    rows.append((api, u, resp, "SKIP", [("info", "real-money purchase / web flow, not emulated")]))
                    continue
                concrete = u.replace("{}", UUID, 1).replace("{}", "1")
                results = []
                for method in api_methods(api):
                    results.append((method,) + call(method, concrete, body if method == "POST" else None))
                # prefer an answered call; report the method that was missing a route
                good = [r for r in results if r[1] == 200]
                method, code, js = good[-1] if good else results[-1]
                missing_methods = [r[0] for r in results if r[1] == 404]
                issues: List[Tuple[str, str]] = []
                if not good:
                    rows.append((api, u, resp, "NO-ROUTE", [("MISSING", f"server has no route for {'/'.join(missing_methods) or method} ({code})")]))
                    continue
                if missing_methods:
                    issues.append(("MISSING", f"no route for {'/'.join(missing_methods)} (client may call it that way)"))
                if code != 200 or not isinstance(js, dict):
                    rows.append((api, u, resp, f"HTTP {code}", [("ERROR", str(js)[:300])]))
                    continue
                st = js.get("status")
                if isinstance(st, dict) and str(st.get("apierr", "0")) not in ("0", ""):
                    issues.append(("apierr", f"server returned apierr={st.get('apierr')} error={st.get('error')!r}"))
                if resp:
                    check(js, resp, resp, "$", issues)
                else:
                    issues.append(("info", "no response type paired; only envelope checked"))
                    check(js, "ApiResponseBase", "ApiResponseBase", "$", issues)
                rows.append((api, u, resp, "OK" if not any(s in ("TYPE", "MISSING", "ERROR", "missing-ref", "null-array") for s, _ in issues) else "MISMATCH", issues))
    finally:
        srv.should_exit = True
        time.sleep(0.5)
        if os.path.exists(backup):
            shutil.copy2(backup, SAVE_PATH)
            os.remove(backup)

    lines = ["# API contract audit", "", f"{len(apis)} client API classes checked against the local server.", ""]
    order = {"NO-ROUTE": 0, "MISMATCH": 1, "HTTP": 2, "NO-URL": 3, "OK": 4, "SKIP": 5}
    rows.sort(key=lambda r: (order.get(r[3].split()[0], 2), r[0]))
    for api, u, resp, status, issues in rows:
        lines.append(f"## {status} — {api}  `{u}`  -> `{resp}`")
        for sev, msg in issues:
            lines.append(f"- [{sev}] {msg}")
        lines.append("")
    text = "\n".join(lines)
    with open(REPORT, "w", encoding="utf-8") as fh:
        fh.write(text)
    summary = {}
    for r in rows:
        summary[r[3].split()[0]] = summary.get(r[3].split()[0], 0) + 1
    print(text)
    print("SUMMARY", summary)


if __name__ == "__main__":
    main()
