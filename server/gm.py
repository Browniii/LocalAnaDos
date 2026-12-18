"""
GM panel backend: a catalog built from the game's own data (master tables + the English text tables and icons
extracted from the local bundle cache by tools/extract_localize.py and tools/extract_icons.py), plus actions:
grant / edit / remove units, equipment and items, free packs, currencies, account, progress, and save profiles.
"""
import json
import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse, Response

from .config import DATA_DIR
from .state import (UNIT_MAX_BONDS_RING, UNIT_MAX_LIKE, UNIT_MAX_PROFICIENCY, UNIT_MAX_SKILL_LEVEL, MasterDataCache, SaveManager,
                    parse_csv_ints)

ICON_DIR = os.path.join(DATA_DIR, "icons")
LOC_DIR = os.path.join(DATA_DIR, "localize")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
# Account level table (client asset UserExpStaminaMaster, decoded from the local bundle cache):
# total_exp[i] is the EXP needed for level i+1 (UserDataCalculator.GetPlayerLevel).
USER_LEVELS_PATH = os.path.join(DATA_DIR, "master", "user_levels.json")


def _user_level_table() -> List[int]:
    try:
        with open(USER_LEVELS_PATH, encoding="utf-8") as fh:
            return [int(x) for x in json.load(fh).get("total_exp", [])]
    except (OSError, ValueError):
        return []


def player_level(exp: int) -> int:
    t = _user_level_table()
    lv = 1
    for i, need in enumerate(t):
        if int(exp) >= need:
            lv = i + 1
    return lv


def player_exp_for_level(level: int) -> int:
    t = _user_level_table()
    if not t:
        return 0
    return t[max(1, min(int(level), len(t))) - 1]

# master_items (major_category, middle_category) -> panel category. Derived from the item names in each group.
ITEM_CATEGORIES = [
    ((0, None), "Currency"),
    ((1, 6), "Recommendation letters"),
    ((1, 8), "Scout tickets"),
    ((1, 9), "Equipment tickets"),
    ((1, 1), "Stamina"),
    ((1, 7), "Tickets"),
    ((1, 0), "Tickets"),
    ((2, 1), "Recruitment flyers"),
    ((2, 2), "Event items"),
    ((2, 3), "Gift boxes"),
    ((2, 4), "Gifts"),
    ((2, 5), "Secrets"),
    ((2, 0), "Gems"),
    ((3, 1), "EXP (Battle records)"),
    ((3, 2), "Skill manuals"),
    ((3, 3), "Skill materials"),
    ((3, 4), "Memories (proficiency)"),
    ((3, 0), "Upgrade materials"),
    ((5, 0), "Skins"),
    ((7, 0), "Home backgrounds"),
]
# Currency rows that are not real inventory items (stats the game tracks elsewhere)
PSEUDO_ITEMS = {4, 6, 10, 11}

PLACEHOLDER_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" fill="#15181d"/>'
    '<path d="M18 46 46 18M18 18l28 28" stroke="#2b3038" stroke-width="2"/></svg>'
)


def _load_loc(name: str) -> Dict[str, str]:
    for lang in ("EN", "JP"):
        p = os.path.join(LOC_DIR, f"{name}_{lang}.json")
        if os.path.exists(p):
            try:
                return json.load(open(p, encoding="utf-8"))
            except Exception:
                pass
    return {}


def _clean(t: Optional[str]) -> str:
    return (t or "").replace("<br>", " ").replace("<i>", "").replace("</i>", "").strip()


def item_category(major: int, middle: int) -> str:
    for (ma, mi), label in ITEM_CATEGORIES:
        if ma == major and (mi is None or mi == middle):
            return label
    return "Other"


class GMCatalog:
    def __init__(self, master: MasterDataCache):
        self.master = master
        self._cache: Optional[Dict[str, Any]] = None

    def icon_index(self) -> Dict[str, set]:
        p = os.path.join(ICON_DIR, "index.json")
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception:
            d = {}
        return {k: set(v) for k, v in d.items()}

    def build(self) -> Dict[str, Any]:
        if self._cache is not None:
            return self._cache
        ch, it, wp, cl, sk, wsk, rg = (_load_loc(n) for n in ("Character", "Item", "Weapon", "Class", "Skill", "WeaponSkill", "Region"))
        icons = self.icon_index()
        gallery_names = {}
        for g in self.master.get_table("master_galleries"):
            if g.get("unit_id") is not None and g.get("ucharacter_name"):
                gallery_names.setdefault(int(g["unit_id"]), g["ucharacter_name"])
        classes = {int(k.split(":")[1]): v for k, v in cl.items()}

        units = []
        for u in self.master.get_table("master_units"):
            uid = int(u["id"])
            bp = u.get("battle_params") or []
            title_no = int(u.get("char_title") or 0)
            ranks = [b for b in bp if isinstance(b, dict)]
            levelmax = max([int(b.get("levelmax") or 0) for b in ranks] + [0])
            skills = []
            for key in ("skill01", "skill02", "skill03"):
                sid = int(u.get(key) or 0)
                if sid:
                    skills.append(_clean(sk.get(f"3:{sid * 100}")) or f"Skill {sid}")
            units.append({
                "id": uid,
                "name": _clean(ch.get(f"2:{uid * 100}")) or gallery_names.get(uid) or f"Unit {uid}",
                "title": _clean(ch.get(f"2:{title_no}")) if title_no else "",
                "rarity": int(u.get("rarity") or 0),
                "class_id": int(u.get("class_id") or 0),
                "class": classes.get(int(u.get("class_id") or 0), "?"),
                "region": int(u.get("region") or 0),
                "painter": (ranks[0].get("painter") if ranks else "") or "",
                "levelmax": levelmax,
                "max_promo": self.master.get_unit_max_promotion(uid),
                "available": self.master.is_unit_available(uid),
                "icon": uid in icons.get("unit", set()),
                "skills": skills,
            })

        items = []
        hide_no_icon = bool(self.cfg.get("sandbox", {}).get("hide_packs_without_art", True)) if hasattr(self, "cfg") else True
        for i in self.master.get_table("master_items"):
            iid = int(i["id"])
            if iid in PSEUDO_ITEMS:
                continue
            ma, mi = int(i.get("major_category") or 0), int(i.get("middle_category") or 0)
            if hide_no_icon and icons.get("item") and iid not in icons["item"]:
                continue  # no icon extracted from the game -> not shown in the GM panel
            items.append({
                "id": iid,
                "name": _clean(it.get(f"1:{iid * 100}")) or i.get("name") or f"Item {iid}",
                "desc": _clean(it.get(f"1:{iid * 100 + 1}")),
                "rarity": int(i.get("rarity") or 0),
                "category": item_category(ma, mi),
                "icon": iid in icons.get("item", set()),
            })

        equipments = []
        for e in self.master.get_table("master_equipments"):
            eid = int(e["id"])
            usable = [int(x) for x in str(e.get("usable_classes") or "").replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()]
            skill_id = int(e.get("master_equipment_skill_id") or 0)
            equipments.append({
                "id": eid,
                "name": _clean(wp.get(f"18:{eid * 100}")) or f"Equipment {eid}",
                "rarity": int(e.get("rarity") or 0),
                "classes": [classes.get(c, str(c)) for c in usable],
                "max_level": int(e.get("max_equipment_level") or 0),
                "skill": _clean(wsk.get(f"20:{skill_id * 1000000}")) if skill_id else "",
                "icon": eid in icons.get("weapon", set()),
            })

        lang_name = lambda row: next((x.get("resource_text") for x in (row.get("lang") or []) if x.get("lang") == "en" and str(x.get("resource_type")) == "0"), None)
        packs = []
        for table, kind in (("master_products", "product"), ("master_shops", "shop")):
            for p in self.master.get_table(table):
                if hide_no_icon and not self.master.catalog_has_image(p.get("image_file") or ""):
                    continue  # the game has no picture for this pack
                contents = []
                for x in p.get("items") or []:
                    xid = int(x.get("item_id") or 0)
                    nm = _clean(it.get(f"1:{xid * 100}")) or _clean(ch.get(f"2:{xid * 100}")) or f"#{xid}"
                    contents.append({"id": xid, "name": nm, "amount": int(x.get("amount") or 1)})
                packs.append({
                    "id": int(p["id"]), "kind": kind,
                    "name": _clean(lang_name(p) or p.get("receipt_product_name") or p.get("name")),
                    "price": int(p.get("price") or 0),
                    "currency": "JPY" if kind == "product" else "stones",
                    "contents": contents,
                })

        self._cache = {
            "units": units, "items": items, "equipments": equipments, "packs": packs,
            "classes": [classes[k] for k in sorted(classes)],
            "item_categories": sorted({x["category"] for x in items}, key=lambda c: [l for _, l in ITEM_CATEGORIES].index(c) if c in [l for _, l in ITEM_CATEGORIES] else 99),
            "limits": {"proficiency": UNIT_MAX_PROFICIENCY, "skill": 10, "like": UNIT_MAX_LIKE, "bonds_ring": UNIT_MAX_BONDS_RING},
            "has_icons": bool(icons.get("unit")), "has_names": bool(ch),
        }
        return self._cache


def build_gm_router(cfg: Dict[str, Any], master: MasterDataCache, save: SaveManager) -> APIRouter:
    r = APIRouter()
    cat = GMCatalog(master)

    def ok(**kw):
        return {"ok": True, **kw}

    def fail(msg: str):
        return JSONResponse({"ok": False, "error": msg}, status_code=400)

    # ---------- static: fonts + icons ----------
    @r.get("/admin/static/fonts/{name}")
    async def gm_font(name: str):
        p = os.path.join(STATIC_DIR, "fonts", os.path.basename(name))
        if not os.path.isfile(p):
            return Response(status_code=404)
        return FileResponse(p, headers={"Cache-Control": "max-age=604800"})

    @r.get("/admin/icon/{kind}/{ident}")
    async def gm_icon(kind: str, ident: str):
        if kind not in ("unit", "unit_r", "item", "weapon", "class", "skill"):
            return Response(status_code=404)
        name = os.path.basename(ident)
        if not name.endswith(".png"):
            name += ".png"
        p = os.path.join(ICON_DIR, kind, name)
        if os.path.isfile(p):
            return FileResponse(p, media_type="image/png", headers={"Cache-Control": "max-age=604800"})
        return Response(PLACEHOLDER_SVG, media_type="image/svg+xml", headers={"Cache-Control": "max-age=3600"})

    # ---------- catalog + state ----------
    @r.get("/admin/api/gm/catalog")
    async def gm_catalog():
        return ok(**cat.build())

    @r.get("/admin/api/gm/state")
    async def gm_state():
        with save.lock:
            d = save.data
            units = {}
            for u in d.get("units", {}).values():
                uid = int(u["unit_id"])
                row = {k: u.get(k) for k in ("id", "exp", "promotion_num", "limit_break_num", "skill_levels",
                                              "like", "bonds", "like_status", "possession", "favorite", "art_set_id")}
                mp = master.get_unit_max_promotion(uid)
                row["level"] = save.unit_level(u)
                row["level_max"] = save.unit_level_max(uid, int(u.get("promotion_num", 0) or 0))
                row["levelmax_by_rank"] = [save.unit_level_max(uid, p) for p in range(mp + 1)]
                row["max_promo"] = mp
                row["skill_caps"] = [c for c in save.skill_level_caps(uid, int(u.get("promotion_num", 0) or 0)) if c] or [7]
                units[uid] = row
            eq_counts: Dict[int, int] = {}
            eq_list = []
            for e in d.get("equipments", {}).values():
                mid = int(e.get("master_equipment_id", 0))
                eq_counts[mid] = eq_counts.get(mid, 0) + 1
                eq_list.append({k: e.get(k) for k in ("id", "master_equipment_id", "level", "limit_break_num", "skill_level", "favorite")})
            items = {int(i["item_id"]): int(i.get("qty", 0)) for i in d.get("items", {}).values()}
            pl = dict(d["player"])
            pl["level"] = player_level(int(pl.get("exp", 0) or 0))
            pl["level_max"] = len(_user_level_table()) or 120
            return ok(
                player=pl,
                profile=save.active_profile(),
                units=units, equipment_counts=eq_counts, equipments=eq_list, items=items,
                counts={"units": len(units), "equipments": len(eq_list), "items": len(items),
                        "quests": len(d.get("quests", {})), "galleries": len(d.get("galleries", [])),
                        "stills": len(d.get("unit_exstills", []))},
                purchases=list(reversed(d.get("purchase_log", [])))[:20],
                sandbox=cfg.get("sandbox", {}),
            )

    # ---------- units ----------
    @r.post("/admin/api/gm/units/grant")
    async def gm_units_grant(payload: Dict[str, Any]):
        ids = [int(x) for x in payload.get("ids", [])]
        maxed = bool(payload.get("maxed", True))
        added, skipped = [], []
        for uid in ids:
            if not master.is_unit_available(uid):
                skipped.append(uid)
                continue
            u, is_new = save.grant_unit(uid, maxed=maxed)
            if is_new:
                added.append(uid)
        return ok(added=added, skipped=skipped,
                  note=(f"{len(skipped)} unit(s) have no art in the game's catalog and were skipped (they would crash the game)." if skipped else ""))

    @r.post("/admin/api/gm/units/edit")
    async def gm_units_edit(payload: Dict[str, Any]):
        """Edit owned units within the game's rules. Fields (each optional, "max" allowed):
        promotion_num, level, limit_break_num, skill_level, like, ring (bool), favorite (bool).
        increase_only: never lower a value (for mass edits). Order: rank first, then level, so the level
        is always checked against the cap of the unit's final rank."""
        ids = [int(x) for x in payload.get("ids", [])]
        f = dict(payload.get("fields", {}))
        inc = bool(payload.get("increase_only", False))
        if "exp" in f and "level" not in f:  # old clients
            f["level"] = "max" if f["exp"] == "max" else None
        changed = 0

        def pick(cur: int, want: Any, top: int, bottom: int = 0) -> int:
            v = top if want == "max" else max(bottom, min(top, int(want)))
            return max(cur, v) if inc else v

        with save.lock:
            for uid in ids:
                u = save.data["units"].get(str(uid))
                if not u:
                    continue
                before = dict(u)
                cur_level = save.unit_level(u)
                if f.get("promotion_num") is not None:
                    u["promotion_num"] = pick(int(u.get("promotion_num", 0) or 0), f["promotion_num"],
                                              master.get_unit_max_promotion(uid))
                promo = int(u.get("promotion_num", 0) or 0)
                lm = save.unit_level_max(uid, promo)
                if f.get("level") is not None:
                    lv = pick(cur_level, f["level"], lm, 1)
                else:
                    lv = min(cur_level, lm) if promo == int(before.get("promotion_num", 0) or 0) else None
                if lv is not None:
                    u["exp"] = save.unit_exp_for_level(uid, promo, lv)
                if f.get("limit_break_num") is not None:
                    u["limit_break_num"] = pick(int(u.get("limit_break_num", 0) or 0), f["limit_break_num"], UNIT_MAX_PROFICIENCY)
                if f.get("skill_level") is not None:
                    cur = parse_csv_ints(u.get("skill_levels"), [1, 1, 1]) or [1, 1, 1]
                    want = f["skill_level"]
                    u["skill_levels"] = ",".join(str(pick(x, want, 10, 1)) for x in cur)
                if f.get("ring") is not None:
                    if f["ring"]:
                        u["like_status"] = 1
                        u["like"] = UNIT_MAX_LIKE  # the ring needs intimacy 100
                    elif not inc:
                        u["like_status"] = 0
                if f.get("like") is not None:
                    u["like"] = pick(int(u.get("like", 0) or 0), f["like"], UNIT_MAX_LIKE)
                    if f.get("bonds") is None and save.cfg.get("sandbox", {}).get("bond_follows_intimacy", True):
                        u["bonds"] = max(int(u.get("bonds", 0) or 0), u["like"]) if inc else max(u["like"], 0)
                if f.get("bonds") is not None:
                    top = UNIT_MAX_BONDS_RING if int(u.get("like_status", 0) or 0) == 1 else UNIT_MAX_LIKE
                    u["bonds"] = pick(int(u.get("bonds", 0) or 0), f["bonds"], top)
                if f.get("favorite") is not None:
                    u["favorite"] = 1 if f["favorite"] else 0
                save.clamp_unit(u)
                if u != before:
                    changed += 1
            save.data["galleries"] = save.compute_galleries()
            save.compute_exstills()
            save.save()
        return ok(changed=changed)

    @r.post("/admin/api/gm/units/remove")
    async def gm_units_remove(payload: Dict[str, Any]):
        ids = {str(int(x)) for x in payload.get("ids", [])}
        with save.lock:
            removed = [k for k in list(save.data["units"].keys()) if k in ids]
            if len(removed) >= len(save.data["units"]):
                return fail("Keep at least one unit: the game needs a non-empty party.")
            for k in removed:
                del save.data["units"][k]
            save.data["parties"] = save.normalize_parties(save.data.get("parties", []))
            save.save()
        return ok(removed=len(removed))

    # ---------- items ----------
    @r.post("/admin/api/gm/items/grant")
    async def gm_items_grant(payload: Dict[str, Any]):
        n = 0
        for g in payload.get("grants", []):
            iid, qty = int(g["id"]), int(g.get("qty", 1))
            if qty:
                save.add_item(iid, qty)
                n += 1
        return ok(granted=n)

    @r.post("/admin/api/gm/items/set")
    async def gm_items_set(payload: Dict[str, Any]):
        iid, qty = int(payload["id"]), max(0, int(payload.get("qty", 0)))
        with save.lock:
            k = str(iid)
            if qty == 0:
                save.data["items"].pop(k, None)
                save.save()
            elif k in save.data["items"]:
                save.data["items"][k]["qty"] = qty
                save.save()
            else:
                save.add_item(iid, qty)
        return ok(id=iid, qty=qty)

    @r.post("/admin/api/gm/items/category")
    async def gm_items_category(payload: Dict[str, Any]):
        label, qty = str(payload.get("category", "")), int(payload.get("qty", 99))
        ids = [x["id"] for x in cat.build()["items"] if x["category"] == label and x["id"] not in (1, 2, 3, 5)]
        for iid in ids:
            save.add_item(iid, qty)
        return ok(granted=len(ids))

    # ---------- equipment ----------
    @r.post("/admin/api/gm/equipments/grant")
    async def gm_eq_grant(payload: Dict[str, Any]):
        ids = [int(x) for x in payload.get("ids", [])]
        count = max(1, min(20, int(payload.get("count", 1))))
        maxed = bool(payload.get("maxed", True))
        for eid in ids:
            for _ in range(count):
                save.grant_equipment(eid, maxed=maxed)
        return ok(granted=len(ids) * count)

    @r.post("/admin/api/gm/equipments/remove")
    async def gm_eq_remove(payload: Dict[str, Any]):
        mids = {int(x) for x in payload.get("master_ids", [])}
        inst = {str(int(x)) for x in payload.get("instance_ids", [])}
        with save.lock:
            gone = [k for k, e in save.data["equipments"].items() if k in inst or int(e.get("master_equipment_id", 0)) in mids]
            for k in gone:
                del save.data["equipments"][k]
            save.data["parties"] = save.normalize_parties(save.data.get("parties", []))
            save.save()
        return ok(removed=len(gone))

    @r.post("/admin/api/gm/equipments/max")
    async def gm_eq_max(payload: Dict[str, Any]):
        with save.lock:
            for e in save.data["equipments"].values():
                meq = master.get_row("master_equipments", int(e.get("master_equipment_id", 0) or 0)) or {}
                e["level"] = int(meq.get("max_equipment_level") or e.get("level") or 1)
                e["experience"] = max(int(e.get("experience", 0)), 999999)
                e["limit_break_num"] = max(int(e.get("limit_break_num", 0)), 5)
                e["skill_level"] = max(int(e.get("skill_level", 1)), int(meq.get("max_skill_level") or 1))
            save.save()
        return ok()

    # ---------- packs ----------
    @r.post("/admin/api/gm/packs/grant")
    async def gm_packs_grant(payload: Dict[str, Any]):
        table = "master_shops" if payload.get("kind") == "shop" else "master_products"
        res = save.grant_product(int(payload["id"]), table=table)
        return ok(**res) if res.get("ok") else fail("Unknown pack.")

    # ---------- account ----------
    @r.post("/admin/api/gm/player")
    async def gm_player(payload: Dict[str, Any]):
        ints = ("dvs", "dvs_payment", "doller", "stamina", "exp", "bg_image")
        strs = ("name", "hero_name", "players_comment")
        with save.lock:
            p = save.data["player"]
            for k in ints:
                if k in payload and str(payload[k]).strip() != "":
                    p[k] = max(0, int(payload[k]))
            for k in strs:
                if k in payload:
                    p[k] = str(payload[k])[:64]
            # Account level is derived from EXP by the client; setting a level sets the matching EXP.
            if "level" in payload and str(payload["level"]).strip() != "":
                p["exp"] = player_exp_for_level(int(payload["level"]))
            p["level"] = player_level(int(p.get("exp", 0) or 0))
            save.save()
            out = dict(save.data["player"])
            out["level_max"] = len(_user_level_table()) or 120
        return ok(player=out)

    @r.post("/admin/api/gm/sandbox")
    async def gm_sandbox(payload: Dict[str, Any]):
        from .config import save_config
        sb = cfg.setdefault("sandbox", {})
        for k in ("free_stamina", "free_gacha", "ssr_rate_boost", "unlock_all_on_master_load", "auto_open_admin_ui"):
            if k in payload:
                sb[k] = payload[k]
        save_config(cfg)
        return ok(sandbox=sb)

    @r.post("/admin/api/gm/bulk")
    async def gm_bulk(payload: Dict[str, Any]):
        action = payload.get("action")
        if action == "all_units":
            return ok(result=save.unlock_all_units(maxed=bool(payload.get("maxed", True))))
        if action == "all_equipments":
            return ok(result=save.unlock_all_equipments(maxed=True))
        if action == "all_items":
            return ok(result=save.unlock_all_items(qty=int(payload.get("qty", 999))))
        if action == "gallery":
            return ok(result=save.unlock_all_stills_and_gallery())
        if action == "quests":
            return ok(result=save.unlock_all_quests())
        if action == "max_owned":
            return ok(result=save.max_all_owned())
        if action == "everything":
            return ok(result=save.unlock_everything(maxed=True))
        return fail("Unknown action.")

    # ---------- profiles ----------
    @r.get("/admin/api/gm/profiles")
    async def gm_profiles():
        return ok(profiles=save.list_profiles(), active=save.active_profile())

    @r.post("/admin/api/gm/profiles/{action}")
    async def gm_profiles_action(action: str, payload: Dict[str, Any]):
        try:
            name = str(payload.get("name", "")).strip()
            if action == "create":
                return ok(**save.create_profile(name, source=str(payload.get("source", "blank"))))
            if action == "switch":
                return ok(**save.switch_profile(name))
            if action == "rename":
                return ok(**save.rename_profile(name, str(payload.get("new_name", "")).strip()))
            if action == "delete":
                return ok(**save.delete_profile(name))
            if action == "backup":
                return ok(path=save.backup("manual"))
        except ValueError as e:
            return fail(str(e))
        return fail("Unknown action.")

    return r
