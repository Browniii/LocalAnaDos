"""
Thread-safe SaveManager and MasterDataCache for LocalAnaDos.
Handles local save persistence, official masterdata caching, and sandbox unlock helpers.
"""
import hashlib
import json
import time
import os
import random
import shutil
import threading
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .config import MASTER_DIR, SAVE_PATH, load_config, save_config
from .envelope import now_iso, now_ms


# Client facts (from decompiled GameAssembly):
#  - UserDataManager.CheckConnectUpdateParty / ConnectManager.ConnectUpdateParty only handle parties 1..4.
#  - GetUnitParty(n) returns null when party n has no units, and ConnectUpdateParty dereferences it
#    without a null check -> Sortie crashes (NullReferenceException) if any of parties 1..4 is empty.
#  - Party Edit strips UnitID.None (0) from unit lists, and ConnectUpdateParty sends unit_list and
#    equipment_list as equal-length CSVs (equipment aligned per unit). Zero padding therefore makes
#    checkPartyUpdate() see a change on every Sortie.
PARTY_COUNT = 4
PARTY_MAX_UNITS = 12


def to_csv(val: Any, default: str = "0") -> str:
    """Convert a list of ints/strings or CSV string into a non-empty comma-separated int string."""
    if isinstance(val, list):
        parts = [str(int(x)) for x in val if x is not None and str(x).strip() != ""]
        return ",".join(parts) if parts else default
    if isinstance(val, str):
        parts = [p.strip() for p in val.split(",") if p.strip() != ""]
        clean = []
        for p in parts:
            try:
                clean.append(str(int(p)))
            except ValueError:
                pass
        return ",".join(clean) if clean else default
    return default


def parse_csv_ints(val: Any, default: Optional[List[int]] = None) -> List[int]:
    """Parse a CSV string or list into a list of ints."""
    if default is None:
        default = [1, 1, 1]
    if isinstance(val, list):
        out = []
        for x in val:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                pass
        return out if out else list(default)
    if isinstance(val, str):
        out = []
        for p in val.split(","):
            p = p.strip()
            if p:
                try:
                    out.append(int(p))
                except ValueError:
                    pass
        return out if out else list(default)
    return list(default)


def normalize_party(units_val: Any, equips_val: Any, owned: set, fallback: List[int]) -> Tuple[str, str]:
    """Return (unit_list, equipment_list) CSVs the client accepts.

    unit_list: owned, non-zero, de-duplicated master unit ids (never empty: uses `fallback`).
    equipment_list: same length as unit_list, each entry the equipment for the unit at that index (0 = none).
    """
    units = parse_csv_ints(units_val, default=[])
    equips = parse_csv_ints(equips_val, default=[])
    pairs: List[Tuple[int, int]] = []
    seen = set()
    for i, uid in enumerate(units):
        if uid <= 0 or uid in seen or (owned and uid not in owned):
            continue
        seen.add(uid)
        pairs.append((uid, equips[i] if i < len(equips) and equips[i] > 0 else 0))
    if not pairs:
        pairs = [(u, 0) for u in fallback if u > 0]
    pairs = pairs[:PARTY_MAX_UNITS]
    return ",".join(str(u) for u, _ in pairs), ",".join(str(e) for _, e in pairs)


class MasterDataCache:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.bundle_cache_path = os.path.join(MASTER_DIR, "master_bundle_cache.json")
        self.merged_path = os.path.join(MASTER_DIR, "master_merged.json")
        self.wgacha_path = os.path.join(MASTER_DIR, "master_world_gacha_housing.json")

        self.bundle_cache: Dict[str, Any] = self._load_json(self.bundle_cache_path, {})
        self.merged: Dict[str, Any] = self._load_json(self.merged_path, {})
        self.wgacha_raw: Dict[str, Any] = self._load_json(self.wgacha_path, {})
        self._max_promo_cache: Optional[Dict[int, int]] = None
        self._unit_art_ids_cache: Optional[Dict[int, set]] = None
        self._units_without_art: set = set()
        self._catalog_loaded = False

    @staticmethod
    def _load_json(path: str, default: Any) -> Any:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return default
        return default

    @staticmethod
    def _save_json(path: str, obj: Any) -> None:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)

    def _wiki_banners(self) -> Dict[str, Any]:
        if getattr(self, "_wiki_banner_cache", None) is None:
            try:
                with open(os.path.join(os.path.dirname(MASTER_DIR), "wiki", "scout_tables.json"), encoding="utf-8") as f:
                    self._wiki_banner_cache = json.load(f).get("banners", {})
            except (OSError, ValueError):
                self._wiki_banner_cache = {}
        return self._wiki_banner_cache

    def get_world_gacha_housing_ret(self) -> Dict[str, Any]:
        with self.lock:
            if isinstance(self.wgacha_raw, dict) and isinstance(self.wgacha_raw.get("ret"), dict):
                # Banners carry the official end dates; locally every scout stays open.
                ret = json.loads(json.dumps(self.wgacha_raw["ret"]))
                groups = ret.get("groups", [])
                for g in groups:
                    g["start_date"] = None
                    g["end_date"] = None
                # Past pickup banners whose art ships in the client (Housing_PickUP_179..290), with their
                # wiki pickups (data/wiki/scout_tables.json); 1-pull and 10-pull entries like the live ones.
                if self.cfg.get("sandbox", {}).get("past_banners", True):
                    live = {str((g.get("detail") or {}).get("housing_id")) for g in groups}
                    tmpl = next((g for g in groups if (g.get("detail") or {}).get("gacha_type") == "Premium"), None)
                    wiki = self._wiki_banners()
                    if tmpl:
                        for n in range(PAST_BANNER_ART[0], PAST_BANNER_ART[1] + 1):
                            hid = f"Housing_PickUP_{n}"
                            if hid in live or str(n) not in wiki:
                                continue
                            for pulls, gid in ((10, 3000 + n * 2), (1, 3001 + n * 2)):
                                g = json.loads(json.dumps(tmpl))
                                g.update({"id": gid, "banner": f"{hid}_single", "scout_group": 2000 + n, "start_date": None, "end_date": None})
                                g["detail"].update({"banner": f"{hid}_single", "housing_id": hid, "lottery_count": pulls,
                                                    "ticket_qty": pulls, "stone_qty": 4 * pulls, "sort_id": 655 + n, "ratio_url": ""})
                                groups.append(g)
                return ret
            return {"groups": []}

    def fetch_or_get_bundle(self, raw_body: bytes, query_string: str, incoming_headers: Dict[str, str]) -> Any:
        key = hashlib.sha256(raw_body + b"|" + query_string.encode("utf-8")).hexdigest()[:16]
        with self.lock:
            if key in self.bundle_cache:
                return self.bundle_cache[key]

        # Transparent one-time fetch from official API so every master table is 100% authentic
        base = self.cfg.get("upstream_master_base", "https://api.anothereidos-r.net").rstrip("/")
        url = f"{base}/master/bundle"
        if query_string:
            url += f"?{query_string}"
        headers = {
            "Content-Type": incoming_headers.get("content-type", "application/json"),
            "User-Agent": incoming_headers.get(
                "user-agent",
                "UnityPlayer/6000.3.6f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
            ),
            "X-Unity-Version": incoming_headers.get("x-unity-version", "6000.3.6f1"),
        }
        # Forward any custom auth/app headers the client sent
        for hk, hv in incoming_headers.items():
            hl = hk.lower()
            if hl.startswith("x-") and hl not in ("x-unity-version",):
                headers[hk] = hv

        try:
            req = urllib.request.Request(url, data=raw_body if raw_body else None, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                txt = resp.read().decode("utf-8", "ignore")
            parsed = json.loads(txt)
            ret = parsed.get("ret", {})
            if isinstance(ret, dict) and len(ret) > 0:
                with self.lock:
                    self.bundle_cache[key] = ret
                    self._save_json(self.bundle_cache_path, self.bundle_cache)
                    for tk, tv in ret.items():
                        if tv:
                            self.merged[tk] = tv
                    self._max_promo_cache = None
                    self._unit_art_ids_cache = None
                    self._save_json(self.merged_path, self.merged)
                return ret
            return ret
        except Exception as e:
            print(f"[LocalAnaDos] Upstream master/bundle fetch failed ({e}); serving cached merged masterdata")
            with self.lock:
                return self.merged

    def get_table(self, name: str) -> List[Dict[str, Any]]:
        with self.lock:
            val = self.merged.get(name)
            return val if isinstance(val, list) else []

    def get_row(self, table: str, row_id: int) -> Optional[Dict[str, Any]]:
        idx = self.__dict__.setdefault("_row_index", {})
        rows = self.get_table(table)
        cached = idx.get(table)
        if cached is None or cached[0] is not rows:
            cached = (rows, {int(r["id"]): r for r in rows if r.get("id") is not None})
            idx[table] = cached
        return cached[1].get(int(row_id))

    def summary(self) -> Dict[str, int]:
        with self.lock:
            return {k: len(v) if isinstance(v, list) else 1 for k, v in self.merged.items()}

    # Art key prefixes the client loads per unit rank; all must exist for a rank to be safe.
    _CATALOG_ART_PREFIXES = (b"FULL", b"SSP", b"BSP")

    def _catalog_paths(self) -> List[str]:
        """Client Addressables catalogs: the newest downloaded one plus the bundled StreamingAssets one."""
        paths: List[str] = []
        cache_dir = self.cfg.get("addressables_cache_dir") or ""
        if cache_dir and os.path.isdir(cache_dir):
            cands = [
                os.path.join(cache_dir, f)
                for f in os.listdir(cache_dir)
                if f.startswith("catalog") and f.endswith(".bin")
            ]
            if cands:
                paths.append(max(cands, key=os.path.getmtime))
        game_dir = self.cfg.get("game_dir") or ""
        bundled = os.path.join(game_dir, "anados_Data", "StreamingAssets", "aa", "catalog.bin")
        if game_dir and os.path.isfile(bundled):
            paths.append(bundled)
        return paths

    def catalog_has_image(self, name: str) -> bool:
        """True when the client catalogs list `name`.png/.jpg (shop pack art, banners). True if no catalog."""
        if getattr(self, "_catalog_blob", None) is None:
            blob = b""
            for path in self._catalog_paths():
                try:
                    with open(path, "rb") as f:
                        blob += f.read()
                except OSError:
                    pass
            self._catalog_blob = blob
        if not self._catalog_blob or not name:
            return bool(name) and not self._catalog_blob
        n = str(name).encode("utf-8")
        return (n + b".png") in self._catalog_blob or (n + b".jpg") in self._catalog_blob

    def _load_catalog_unit_ranks(self) -> Optional[Dict[int, int]]:
        """Map unit_id -> highest contiguous rank (1-based) with FULL/SSP/BSP art keys in the client catalog.

        Returns None when no catalog is readable, so callers fall back to masterdata only.
        """
        import re

        per_prefix: List[Dict[int, set]] = []
        found_any = False
        for pfx in self._CATALOG_ART_PREFIXES:
            per_prefix.append({})
        for path in self._catalog_paths():
            try:
                with open(path, "rb") as f:
                    buf = f.read()
            except OSError:
                continue
            found_any = True
            for i, pfx in enumerate(self._CATALOG_ART_PREFIXES):
                for m in re.finditer(rb"(?<![A-Za-z])" + pfx + rb"_(\d+)_(\d+)", buf):
                    per_prefix[i].setdefault(int(m.group(1)), set()).add(int(m.group(2)))
        if not found_any:
            return None
        out: Dict[int, int] = {}
        for uid in per_prefix[0]:
            ranks = set(per_prefix[0][uid])
            for d in per_prefix[1:]:
                ranks &= d.get(uid, set())
            r = 0
            while (r + 1) in ranks:
                r += 1
            out[uid] = r
        return out

    def _build_unit_art_and_promo_caches(self) -> None:
        # master_unit_arts lists selectable art sets (skins); used to validate art_set_id only.
        # It is NOT a list of ranks (e.g. unit 1014 lists only its rank-1 art), so it must not cap promotion.
        arts_table = self.merged.get("master_unit_arts")
        arts_by_uid: Dict[int, set] = {}
        if isinstance(arts_table, list):
            for a in arts_table:
                uid = a.get("unit_id")
                aid = a.get("art_set_id")
                if uid is not None and aid is not None:
                    arts_by_uid.setdefault(int(uid), set()).add(int(aid))

        catalog_ranks = self._load_catalog_unit_ranks()
        self._catalog_loaded = catalog_ranks is not None

        units_table = self.merged.get("master_units")
        promo_map: Dict[int, int] = {}
        no_art: set = set()
        if isinstance(units_table, list):
            for mu in units_table:
                uid = mu.get("id")
                if uid is None:
                    continue
                uid_i = int(uid)
                bps_list = mu.get("battle_params") or []
                bp_by_rank = {
                    int(bp.get("rank", idx + 1)): bp
                    for idx, bp in enumerate(bps_list)
                    if isinstance(bp, dict)
                }
                r2_lm = int(bp_by_rank.get(2, {}).get("levelmax", -1) or -1)
                r3_lm = int(bp_by_rank.get(3, {}).get("levelmax", -1) or -1)
                # Rank 3 (promotion 2) requires enable_grank; levelmax -1 marks a rank as unreachable.
                enable_grank = int(mu.get("enable_grank", 0) or 0)
                if r2_lm > 0 and enable_grank == 1 and r3_lm > 0:
                    promo = 2
                elif r2_lm > 0:
                    promo = 1
                else:
                    promo = 0

                if catalog_ranks is not None:
                    cat_rank = catalog_ranks.get(uid_i, 0)
                    if cat_rank <= 0:
                        no_art.add(uid_i)
                        promo = 0
                    else:
                        promo = min(promo, cat_rank - 1)
                promo_map[uid_i] = promo

        self._unit_art_ids_cache = arts_by_uid
        self._units_without_art = no_art
        self._max_promo_cache = promo_map

    def _ensure_promo_cache(self) -> None:
        if self._max_promo_cache is None:
            self._build_unit_art_and_promo_caches()

    def get_unit_max_promotion(self, unit_id: int) -> int:
        """Highest promotion_num (0..2) that is reachable per masterdata AND has art keys in the client catalog."""
        with self.lock:
            self._ensure_promo_cache()
            if not self._max_promo_cache:
                return 2
            return self._max_promo_cache.get(int(unit_id), 0)

    def is_unit_available(self, unit_id: int) -> bool:
        """False for units that exist in masterdata but have no art in the client catalog (e.g. 5123, 6149)."""
        with self.lock:
            self._ensure_promo_cache()
            return int(unit_id) not in self._units_without_art

    def units_without_art(self) -> List[int]:
        with self.lock:
            self._ensure_promo_cache()
            return sorted(self._units_without_art)

    def get_unit_valid_art_sets(self, unit_id: int) -> Optional[set]:
        """Return valid art_set_ids for unit_id from master_unit_arts, or None if master_unit_arts is not loaded."""
        with self.lock:
            self._ensure_promo_cache()
            arts_table = self.merged.get("master_unit_arts")
            if not isinstance(arts_table, list) or not arts_table:
                return None
            return self._unit_art_ids_cache.get(int(unit_id), set())


UNIT_MAX_PROFICIENCY = 99   # master_unit_limit_breaks goes 1..99 (wiki: proficiency 熟練度 +99)
UNIT_MAX_SKILL_LEVEL = 7
PAST_BANNER_ART = (179, 290)
EIDOS_BANNER_ART = (9, 18)
# Event partner referrals -> the wiki banners of that event (pickups form the pool). Matched by event and
# year on the wiki (2022-2026 Banners); A/B order follows the banners' release order.
REFERRAL_BANNERS = {
    "Housing_2022Summer_A_Rec": [17], "Housing_2022Summer_B_Rec": [18],
    "Housing_2022Summer_C_Rec": [19], "Housing_2022Summer_D_Rec": [20],
    "Housing_2023Bridal_A_Rec": [38], "Housing_2023Bridal_B_Rec": [39],
    "Housing_2023Summer_Rec": [40, 41, 45, 46],
    "Housing_2023School_A_Rec": [56], "Housing_2023School_B_Rec": [55],  # A = Hieratic Knight course
    "Housing_2024Summer_A_Rec": [95], "Housing_2024Summer_B_Rec": [97],  # Pololympics league tickets
    "Housing_2024Summer_C_Rec": [101], "Housing_2024Summer_D_Rec": [102, 103],  # Deep Sea Delivery
    "Housing_2025Summer_A_Rec": [160], "Housing_2025Summer_B_Rec": [161, 165],  # Bachelor Island
}  # Weapon_PickUP_0NN_Single art in catalog.bin
SKILL_CAP_BY_RANK = (3, 7, 10)
# Secret items whose master_still scene has no other key and that no shop, exchange, reward or pack ever gives:
# Leonhart, Harimau, Pino, Dakar scene #4. Without a source the scene could never open, so it opens at intimacy 100.
UNOBTAINABLE_SECRET_ITEMS = frozenset({124010, 125012, 126012, 126013})  # Bronze, Silver, Gold (wiki: Character Progression)  # Housing_PickUP_N art present in StreamingAssets/aa/catalog.bin
UNIT_MAX_LIKE = 100
UNIT_MAX_BONDS_RING = 200
PROFILES_DIR = os.path.join(os.path.dirname(SAVE_PATH), "profiles")
_PROFILE_RX = __import__("re").compile(r"^[A-Za-z0-9 _\-]{1,40}$")


class SaveManager:
    """One player's save. The host's save is data/save.json; each friend account gets its own
    SaveManager with save_path data/accounts/<uuid>/save.json and a fixed identity (uuid/token/name)."""

    def __init__(self, cfg: Dict[str, Any], master: MasterDataCache,
                 save_path: Optional[str] = None, identity: Optional[Dict[str, Any]] = None):
        self.cfg = cfg
        self.master = master
        self.save_path = save_path or SAVE_PATH
        self.is_host = os.path.abspath(self.save_path) == os.path.abspath(SAVE_PATH)
        self.identity = identity or {}
        self.profiles_dir = PROFILES_DIR if self.is_host else os.path.join(os.path.dirname(self.save_path), "profiles")
        self.lock = threading.RLock()
        self.data: Dict[str, Any] = self._load_or_init()

    def _default_save(self) -> Dict[str, Any]:
        sb = self.cfg.get("sandbox", {})
        pd = self.cfg.get("player_defaults", {})
        ts = now_iso()
        uuid = self.identity.get("uuid") or pd.get("uuid", "local-anados-0001")
        token = self.identity.get("token") or pd.get("token", "local-anados-token-0001")

        # Starter units: the hero (unit 1) and Goblin Archer (1001). Unit 2 is the hero's dragon form
        # (same group_id 1); starting with both showed the hero twice.
        starter_units = {
            "1": self._make_unit(1, uid=1),
            "1001": self._make_unit(1001, uid=3),
        }
        parties = [
            {
                "id": i,
                "name": f"Party {i}",
                "number": i,
                "unit_list": "1,1001",
                "equipment_list": "0,0",
            }
            for i in range(1, PARTY_COUNT + 1)
        ]

        return {
            "next_id": 1000,
            "lang": "en",
            "player": {
                "uuid": uuid,
                "token": token,
                "name": self.identity.get("name") or pd.get("name", "LocalPlayer"),
                "hero_name": pd.get("hero_name", "Hero"),
                "level": sb.get("starter_level", 1),
                "exp": 0,
                "stamina": sb.get("starter_stamina", 100),
                "recovery_time": now_ms(),
                "doller": sb.get("starter_doller", 0),
                "dvs": sb.get("starter_dvs", 0),
                "dvs_payment": sb.get("starter_dvs_payment", 0),
                "partner_id": 1,
                "partner_rank": 0,
                "supporter_id": 1,
                "supporter_equipment_id": 0,
                "players_comment": pd.get("players_comment", "LocalAnaDos Private Server"),
                "last_login": ts,
                "invalid": 0,
                "msg": "",
                "created_at": ts,
                "debug_time_shift_sec": 0,
                "bg_image": 0,
                "pieceCoin": [
                    {"rarity": r, "current_amount": 0} for r in range(1, 7)
                ],
            },
            "units": starter_units,
            "equipments": {},
            "items": {},
            "parties": parties,
            "quests": {},
            "unit_exstills": [],
            "equipment_exstills": [],
            "galleries": [],
            "mails": [
                {
                    "id": 1,
                    "title": "Welcome to LocalAnaDos",
                    "icon": "",
                    "description": "Personal local private server active! Open http://127.0.0.1:10035/admin anytime to customize currency, rates, or unlock all content.",
                    "created_at": ts,
                    "limit_date": "2099-12-31 23:59:59",
                    "received_date": "",
                    "items": [
                        {"id": 1, "item_id": 20000, "qty": 1000, "expiring": ""}
                    ],
                }
            ],
            "friends": [],
            "gacha_infos": {},
            "exchanges": {},
            "piece_shops": {},
        }

    def _alloc_id(self) -> int:
        nid = int(self.data.get("next_id", 1000))
        self.data["next_id"] = nid + 1
        return nid

    # --- Game rules (from the decompiled client + master tables) ------------------------------
    # EXP is cumulative. Rank 1 (promotion_num 0) uses master_unit_exps.rank1_total; rank 2+ uses
    # rank2_s<rarity>_total, whose level 1 equals the rank-1 cap. The level cap of each rank is
    # master_units.battle_params[rank].levelmax, so EXP is clamped to the total of that level.
    # like_status: 1 = Eternal Ring used, else 0 (UserCharacterData.IsLikeStatus_UseRing).
    # Quest status == client StageStatus: 0 close, 1 new, 2 open, 3/4/5/6 = 1/2/3/4 stars.
    def _unit_rank_table(self, unit_id: int, promotion: int) -> Tuple[str, int]:
        mu = self.master.get_row("master_units", int(unit_id)) or {}
        rarity = int(mu.get("rarity", 0) or 0)
        bps = {int(b.get("rank", 0)): b for b in (mu.get("battle_params") or [])}
        rank = int(promotion) + 1
        lm = int((bps.get(rank) or {}).get("levelmax", -1) or -1)
        if lm <= 0:  # rank not available for this unit: fall back to the highest defined rank
            for r in sorted(bps, reverse=True):
                if int(bps[r].get("levelmax", -1) or -1) > 0 and r <= rank:
                    rank, lm = r, int(bps[r]["levelmax"])
                    break
        if lm <= 0:
            lm = 50
        col = "rank1_total" if rank <= 1 else f"rank2_s{rarity}_total"
        return col, lm

    def _exp_rows(self) -> Dict[int, Dict[str, Any]]:
        if getattr(self, "_exp_cache", None) is None:
            self._exp_cache = {int(r["level"]): r for r in self.master.get_table("master_unit_exps") if r.get("level") is not None}
        return self._exp_cache

    def unit_exp_for_level(self, unit_id: int, promotion: int, level: int) -> int:
        col, lm = self._unit_rank_table(unit_id, promotion)
        rows = self._exp_rows()
        level = max(1, min(int(level), lm))
        while level > 1 and (rows.get(level) or {}).get(col) is None:
            level -= 1
        v = (rows.get(level) or {}).get(col)
        return int(v or 0)

    def unit_exp_bounds(self, unit_id: int, promotion: int) -> Tuple[int, int]:
        col, lm = self._unit_rank_table(unit_id, promotion)
        return self.unit_exp_for_level(unit_id, promotion, 1), self.unit_exp_for_level(unit_id, promotion, lm)

    def unit_level(self, u: Dict[str, Any]) -> int:
        uid, promo, exp = int(u.get("unit_id", 0)), int(u.get("promotion_num", 0) or 0), int(u.get("exp", 0) or 0)
        col, lm = self._unit_rank_table(uid, promo)
        rows = self._exp_rows()
        lv = 1
        for L in range(1, lm + 1):
            v = (rows.get(L) or {}).get(col)
            if v is None or int(v) > exp:
                break
            lv = L
        return lv

    def unit_level_max(self, unit_id: int, promotion: int) -> int:
        return self._unit_rank_table(unit_id, promotion)[1]

    def clamp_unit(self, u: Dict[str, Any]) -> bool:
        """Bring a unit back inside the game's rules. Returns True if anything changed."""
        before = dict(u)
        uid = int(u.get("unit_id", 0) or 0)
        mp = self.master.get_unit_max_promotion(uid)
        u["promotion_num"] = max(0, min(int(u.get("promotion_num", 0) or 0), mp))
        lo, hi = self.unit_exp_bounds(uid, u["promotion_num"])
        u["exp"] = max(lo if u["promotion_num"] > 0 else 0, min(int(u.get("exp", 0) or 0), hi))
        u["limit_break_num"] = max(0, min(int(u.get("limit_break_num", 0) or 0), UNIT_MAX_PROFICIENCY))
        caps = self.skill_level_caps(int(u.get("unit_id", 0) or 0), int(u.get("promotion_num", 0) or 0))
        sl = [max(1, min(caps[i] if i < len(caps) and caps[i] else (caps[0] if caps and caps[0] else UNIT_MAX_SKILL_LEVEL), x))
              for i, x in enumerate(parse_csv_ints(u.get("skill_levels"), [1, 1, 1]))]
        u["skill_levels"] = ",".join(str(x) for x in sl)
        ring = 1 if int(u.get("like_status", 0) or 0) == 1 else 0
        u["like_status"] = ring
        u["like"] = max(0, min(int(u.get("like", 0) or 0), UNIT_MAX_LIKE))
        u["bonds"] = max(0, min(int(u.get("bonds", 0) or 0), UNIT_MAX_BONDS_RING if ring else UNIT_MAX_LIKE))
        return u != before

    def set_unit_maxed(self, u: Dict[str, Any]) -> None:
        uid = int(u.get("unit_id", 0) or 0)
        u["promotion_num"] = self.master.get_unit_max_promotion(uid)
        u["exp"] = self.unit_exp_bounds(uid, u["promotion_num"])[1]
        u["limit_break_num"] = UNIT_MAX_PROFICIENCY
        u["skill_levels"] = ",".join(["10"] * max(1, len(parse_csv_ints(u.get("skill_levels"), [1, 1, 1]))))  # clamp_unit applies the caps
        u["like"] = UNIT_MAX_LIKE
        u["bonds"] = max(int(u.get("bonds", 0) or 0), UNIT_MAX_LIKE)
        u["like_status"] = 1 if int(u.get("like_status", 0) or 0) == 1 else 0
        self.clamp_unit(u)

    def add_unit_like(self, u: Dict[str, Any], amount: int) -> None:
        """Gift intimacy (UserCharacterData.Like, cap 100). In the game Bond is a separate, battle-earned
        stat; here gifts raise it too (sandbox.bond_follows_intimacy, default on) so scenes unlock."""
        amount = max(0, int(amount))
        u["like"] = min(UNIT_MAX_LIKE, int(u.get("like", 0) or 0) + amount)
        if self.cfg.get("sandbox", {}).get("bond_follows_intimacy", True):
            self.add_unit_bonds(u, amount)

    def add_unit_bonds(self, u: Dict[str, Any], amount: int) -> None:
        """Bond (UserCharacterData.Bonds): earned by fighting; the game sums it over a character's
        versions (GetCharacterSumBonds) for gallery "Bond at 100" locks. Cap 100, 200 after the ring."""
        cap = UNIT_MAX_BONDS_RING if int(u.get("like_status", 0) or 0) == 1 else UNIT_MAX_LIKE
        u["bonds"] = max(0, min(cap, int(u.get("bonds", 0) or 0) + int(amount)))

    def skill_level_caps(self, unit_id: int, promotion: Optional[int] = None) -> List[int]:
        """Per-skill max level: the skill's own max in master_skill_paramaters, limited by rank (wiki:
        Character Progression - Bronze up to 3, Silver up to 7, Gold up to 10). 0 = no skill in that slot."""
        mu = self.master.get_row("master_units", int(unit_id)) or {}
        if not hasattr(self, "_skill_max_cache"):
            mx: Dict[int, int] = {}
            for r in self.master.get_table("master_skill_paramaters"):
                sid = int(r.get("id", 0) or 0)
                mx[sid] = max(mx.get(sid, 0), int(r.get("level", 0) or 0))
            self._skill_max_cache = mx
        caps = []
        for k in ("skill01", "skill02", "skill03"):
            sid = int(mu.get(k, 0) or 0)
            caps.append(self._skill_max_cache.get(sid, UNIT_MAX_SKILL_LEVEL) if sid else 0)
        if promotion is not None:
            rank_cap = SKILL_CAP_BY_RANK[min(max(0, int(promotion)), len(SKILL_CAP_BY_RANK) - 1)]
            caps = [min(c, rank_cap) for c in caps]
        return caps

    def skill_cost(self, unit_id: int, to_level: int) -> List[Any]:
        """Items for raising a skill to to_level: master_skill_level_up row for (class_id, rarity)."""
        mu = self.master.get_row("master_units", int(unit_id)) or {}
        cls, rar = int(mu.get("class_id", 0) or 0), int(mu.get("rarity", 0) or 0)
        row = next((r for r in self.master.get_table("master_skill_level_up")
                    if int(r.get("class_id", -1)) == cls and int(r.get("rarity", -1)) == rar), None)
        if not row:
            return []
        out = []
        for n in range(1, 7):
            iid = int(row.get(f"level{to_level}_item_id_{n}", 0) or 0)
            qty = int(row.get(f"level{to_level}_item_num_{n}", 0) or 0)
            if iid and qty:
                out.append((iid, qty))
        return out

    def _group_of(self, unit_id: int) -> int:
        mu = self.master.get_row("master_units", int(unit_id)) or {}
        return int(mu.get("group_id", unit_id) or unit_id)

    def compute_galleries(self) -> List[int]:
        """Unlocked gallery entries (outfits/expressions/scenes) from master_galleries' own rules."""
        with self.lock:
            owned = {int(u["unit_id"]): u for u in self.data["units"].values()}
            bonds_by_group: Dict[int, int] = {}
            for u in owned.values():
                g = self._group_of(int(u["unit_id"]))
                bonds_by_group[g] = bonds_by_group.get(g, 0) + int(u.get("bonds", 0) or 0)
            items = {int(i["item_id"]): int(i.get("qty", 0) or 0) for i in self.data["items"].values()}
            cleared = {int(q["chapter_id"]) for q in self.data["quests"].values() if int(q.get("status", 0) or 0) >= 3}
            out = set(int(x) for x in self.data.get("galleries", []))
            for g in self.master.get_table("master_galleries"):
                uid = int(g.get("unit_id", 0) or 0)
                if uid:
                    u = owned.get(uid)
                    if not u or int(u.get("promotion_num", 0) or 0) < int(g.get("unit_rank", 0) or 0):
                        continue
                    if int(g.get("level", 0) or 0) and self.unit_level(u) < int(g["level"]):
                        continue
                    if int(g.get("like", 0) or 0) and int(u.get("like", 0) or 0) < int(g["like"]):
                        continue
                if int(g.get("bonds", 0) or 0):
                    grp = self._group_of(uid) if uid else 0
                    if bonds_by_group.get(grp, 0) < int(g["bonds"]):
                        continue
                if int(g.get("item_id", 0) or 0) and items.get(int(g["item_id"]), 0) <= 0:
                    continue
                if int(g.get("chapter_id", 0) or 0) and int(g["chapter_id"]) not in cleared:
                    continue
                out.add(int(g["id"]))
            return sorted(out)

    def compute_exstills(self) -> int:
        """Open scenes the way the client expects: unit_exstills rows {id, unit_id = master_still.character_base_id
        (CharacterData.StillGID), still_no = number}; UIInteractStillPanel.UpdateLock looks them up by StillGID.
        Rules from master_still + Still_EN text:
          unit_id set        -> own that hero with intimacy 100 (and the item/Eidos too if item_id is set)
          nothing set        -> any owned hero whose still_gid is this base, intimacy 100 ("A [Goblin] unit ...")
          chapter_id         -> that story/event stage cleared
          item_id (Eidos)    -> own the Eidos; item_id (secret item) -> opened by using the item."""
        with self.lock:
            mu = {int(u["id"]): u for u in self.master.get_table("master_units") if u.get("id") is not None}
            units = list(self.data["units"].values())
            liked = {int(u["unit_id"]) for u in units if int(u.get("like", 0) or 0) >= UNIT_MAX_LIKE or int(u.get("like_status", 0) or 0) == 1}
            liked_gid = {int((mu.get(i) or {}).get("still_gid") or 0) for i in liked}
            owned_eq = {int(e.get("master_equipment_id", 0)) for e in self.data["equipments"].values()}
            cleared = {int(q["chapter_id"]) for q in self.data["quests"].values() if int(q.get("status", 0) or 0) >= 3}
            have = {(int(x["unit_id"]), int(x["still_no"])) for x in self.data["unit_exstills"]}
            added = 0
            for ms in self.master.get_table("master_still"):
                gid, num = int(ms.get("character_base_id") or 0), int(ms.get("number") or 0)
                if not gid or (gid, num) in have:
                    continue
                uid, ch, iid = int(ms.get("unit_id") or 0), int(ms.get("chapter_id") or 0), int(ms.get("item_id") or 0)
                ok = False
                if uid:
                    ok = uid in liked and (not iid or iid in owned_eq or iid >= 100000)
                elif ch:
                    ok = ch in cleared
                elif iid in UNOBTAINABLE_SECRET_ITEMS:
                    ok = gid in liked_gid  # item never given out anywhere: open it like a bond scene instead
                elif iid:
                    ok = iid in owned_eq  # secret items (id >= 100000) are opened in unlock_still_from_item
                else:
                    ok = gid in liked_gid
                if ok:
                    self.data["unit_exstills"].append({"id": self._alloc_id(), "unit_id": gid, "still_no": num})
                    have.add((gid, num))
                    added += 1
            return added

    def unlock_still_from_item(self, item_id: int) -> Optional[Dict[str, Any]]:
        """'Secret' items (category 2/5): the master_still row whose item_id is this item gives base + number."""
        it = self.master.get_row("master_items", int(item_id)) or {}
        row = next((m for m in self.master.get_table("master_still") if int(m.get("item_id") or 0) == int(item_id)), None)
        if row:
            uid, num = int(row["character_base_id"]), int(row["number"])
        else:  # param = hero id; scenes are keyed by that hero's still_gid (CharacterData.StillGID)
            hero = self.master.get_row("master_units", int(it.get("param", 0) or 0)) or {}
            uid, num = int(hero.get("still_gid") or it.get("param", 0) or 0), int(it.get("param2", 0) or 0)
        if not uid or not num:
            return None
        with self.lock:
            for s in self.data["unit_exstills"]:
                if int(s["unit_id"]) == uid and int(s["still_no"]) == num:
                    return s
            s = {"id": self._alloc_id(), "unit_id": uid, "still_no": num}
            self.data["unit_exstills"].append(s)
            return s

    def _make_unit(self, unit_id: int, uid: Optional[int] = None, maxed: bool = False) -> Dict[str, Any]:
        u = self._make_unit_raw(unit_id, uid, maxed)
        if maxed:
            self.set_unit_maxed(u)
        else:
            self.clamp_unit(u)
        return u

    def _make_unit_raw(self, unit_id: int, uid: Optional[int] = None, maxed: bool = False) -> Dict[str, Any]:
        max_promo = self.master.get_unit_max_promotion(int(unit_id))
        return {
            "id": uid if uid is not None else self._alloc_id(),
            "unit_id": int(unit_id),
            "art_set_id": 0,
            "like": 100 if maxed else 0,
            "exp": 9999999 if maxed else 0,
            "bonds": 100 if maxed else 0,
            "possession": 1,
            "promotion_num": max_promo if maxed else 0,
            "limit_break_num": UNIT_MAX_PROFICIENCY if maxed else 0,
            "skill_levels": "7,7,7" if maxed else "1,1,1",
            "favorite": 0,
            "like_status": 0,
            "created_at": now_iso(),
        }

    def _make_equipment(self, master_eq: Dict[str, Any], maxed: bool = False) -> Dict[str, Any]:
        eid = self._alloc_id()
        max_lv = int(master_eq.get("max_equipment_level") or 60)
        max_sk = int(master_eq.get("max_skill_level") or 7)
        return {
            "id": eid,
            "master_equipment_id": int(master_eq.get("id", 1)),
            "group_id": int(master_eq.get("group_id", 0)),
            "rarity": int(master_eq.get("rarity", 3)),
            "limit_break_num": 5 if maxed else 0,
            "experience": 999999 if maxed else 0,
            "level": max_lv if maxed else 1,
            "favorite": 0,
            "base_unlock_level": int(master_eq.get("hp_unlock_level", 1) or 1),
            "add_hp_fixed": int(master_eq.get("max_add_hp_fixed" if maxed else "add_hp_fixed", 0) or 0),
            "add_hp_ratio": int(master_eq.get("max_add_hp_ratio" if maxed else "add_hp_ratio", 0) or 0),
            "attack_fixed": int(master_eq.get("max_attack_fixed" if maxed else "attack_fixed", 0) or 0),
            "attack_ratio": int(master_eq.get("max_attack_ratio" if maxed else "attack_ratio", 0) or 0),
            "attack_unlock_level": int(master_eq.get("attack_unlock_level", 1) or 1),
            "defense_fixed": int(master_eq.get("max_defense_fixed" if maxed else "defense_fixed", 0) or 0),
            "defense_ratio": int(master_eq.get("max_defense_ratio" if maxed else "defense_ratio", 0) or 0),
            "defense_unlock_level": int(master_eq.get("defense_unlock_level", 1) or 1),
            "speed_fixed": int(master_eq.get("max_speed_fixed" if maxed else "speed_fixed", 0) or 0),
            "speed_ratio": int(master_eq.get("max_speed_ratio" if maxed else "speed_ratio", 0) or 0),
            "speed_unlock_level": int(master_eq.get("speed_unlock_level", 1) or 1),
            "regist_magic": int(master_eq.get("max_resist_magic" if maxed else "resist_magic", 0) or 0),
            "regist_unlock_level": int(master_eq.get("resist_unlock_level", 1) or 1),
            "block_count": int(master_eq.get("block_count", 0) or 0),
            "block_unlock_level": int(master_eq.get("block_unlock_level", 1) or 1),
            "cost": int(master_eq.get("cost", 0) or 0),
            "cost_unlock_level": int(master_eq.get("cost_unlock_level", 1) or 1),
            "sp_ratio": int(master_eq.get("sp_ratio", 0) or 0),
            "start_sp": int(master_eq.get("start_sp", 0) or 0),
            "add_sp": int(master_eq.get("add_sp", 0) or 0),
            "attack_range": int(master_eq.get("attack_range_h", 0) or 0),
            "status_flag": 0,
            "status_unlock_level": int(master_eq.get("status_attack1_unlock_level", 1) or 1),
            "status_attack1": int(master_eq.get("status_attack1", 0) or 0),
            "param1": int(master_eq.get("param1", 0) or 0),
            "status_attack1_unlock_level": int(master_eq.get("status_attack1_unlock_level", 1) or 1),
            "attack2": int(master_eq.get("status_attack2", 0) or 0),
            "param2": int(master_eq.get("param2", 0) or 0),
            "status_attack2_unlock_level": int(master_eq.get("status_attack2_unlock_level", 1) or 1),
            "status_attack3": int(master_eq.get("status_attack3", 0) or 0),
            "param3": int(master_eq.get("param3", 0) or 0),
            "status_attack3_unlock_level": int(master_eq.get("status_attack3_unlock_level", 1) or 1),
            "status_attack_ratio": int(master_eq.get("status_attack_ratio", 0) or 0),
            "max_status_attack_count": int(master_eq.get("max_status_attack_count", 0) or 0),
            "master_equipment_skill_id": int(master_eq.get("master_equipment_skill_id", 0) or 0),
            "skill_level": max_sk if maxed else 1,
            "deleted": 0,
            "created_at": now_iso(),
        }

    def _migrate_save(self, data: Dict[str, Any]) -> bool:
        """Normalize legacy save fields to match exact IL2CPP C# DTO types."""
        changed = False
        player = data.get("player", {})
        if not isinstance(player.get("recovery_time"), int):
            player["recovery_time"] = now_ms()
            changed = True

        # Check valid master unit IDs if master_units is loaded
        master_units = self.master.get_table("master_units")
        valid_unit_ids = {int(u["id"]) for u in master_units if u.get("id") is not None} if master_units else set()

        units = data.get("units", {})
        if valid_unit_ids and "3" in units and 3 not in valid_unit_ids:
            del units["3"]
            if "1001" not in units and 1001 in valid_unit_ids:
                units["1001"] = self._make_unit(1001, uid=3)
            changed = True

        removed_unit_ids = set()
        for k in list(units.keys()):
            mid = int(units[k].get("unit_id", 0) or 0)
            if mid and not self.master.is_unit_available(mid):
                removed_unit_ids.add(mid)
                del units[k]
        if removed_unit_ids:
            changed = True
            if os.path.exists(self.save_path):
                shutil.copy2(self.save_path, os.path.join(os.path.dirname(self.save_path), "save_backup_pre_artless_purge.json"))
            print(f"[LocalAnaDos] Removed units with no client art from save: {sorted(removed_unit_ids)}")

        for u in units.values():
            sl = u.get("skill_levels")
            norm = to_csv(sl, default="1,1,1")
            if sl != norm:
                u["skill_levels"] = norm
                changed = True
            uid_i = int(u.get("unit_id", 0) or 0)
            if uid_i:
                max_promo = self.master.get_unit_max_promotion(uid_i)
                cur_promo = int(u.get("promotion_num", 0) or 0)
                clamped_promo = max(0, min(cur_promo, max_promo))
                if cur_promo != clamped_promo:
                    u["promotion_num"] = clamped_promo
                    changed = True
                cur_art = int(u.get("art_set_id", 0) or 0)
                if cur_art != 0:
                    valid_arts = self.master.get_unit_valid_art_sets(uid_i)
                    if valid_arts is not None and cur_art not in valid_arts:
                        u["art_set_id"] = 0
                        changed = True

        for pt in data.get("parties", []):
            ids = parse_csv_ints(pt.get("unit_list"), [0])
            if valid_unit_ids and 3 not in valid_unit_ids:
                ids = [1001 if x == 3 else x for x in ids]
            pt["unit_list"] = ",".join(str(x) for x in ids)
        new_parties = self.normalize_parties(data.get("parties", []), units)
        if new_parties != data.get("parties"):
            data["parties"] = new_parties
            changed = True

        for q in data.get("quests", {}).values():
            ul = q.get("unit_list")
            ul_norm = to_csv(ul, default="0")
            if ul != ul_norm:
                q["unit_list"] = ul_norm
                changed = True

        for it in data.get("items", {}).values():
            if it.get("expiring") is None:
                it["expiring"] = ""
                changed = True

        for m in data.get("mails", []):
            if m.get("received_date") is None:
                m["received_date"] = ""
                changed = True
            desc = m.get("description")
            if isinstance(desc, str) and "127.0.0.1:10030/admin" in desc:
                m["description"] = desc.replace("127.0.0.1:10030/admin", "127.0.0.1:10035/admin")
                changed = True
            for att in m.get("items", []):
                if att.get("expiring") is None:
                    att["expiring"] = ""
                    changed = True

        # Game-rule pass: EXP within the rank's level cap, like_status 0/1, bonds/like caps.
        for u in units.values():
            if self.master.get_table("master_unit_exps") and self.clamp_unit(u):
                changed = True
        # One-time: bond follows intimacy (gifts used to raise only intimacy).
        if self.cfg.get("sandbox", {}).get("bond_follows_intimacy", True) and not data.get("_bonds_follow_like_v2"):
            for u in units.values():
                if int(u.get("bonds", 0) or 0) < int(u.get("like", 0) or 0):
                    u["bonds"] = int(u.get("like", 0) or 0)
            data["_bonds_follow_like_v2"] = True
            changed = True
        # One-time: quest status is the client's StageStatus (3/4/5 = 1/2/3 stars). Older saves stored
        # 3 meaning "3 stars", which the game shows as 1 star. Upgrade every past clear to 3 stars.
        if not data.get("_quest_status_v2"):
            for q in data.get("quests", {}).values():
                st = int(q.get("status", 0) or 0)
                if 3 <= st < 5:
                    q["status"] = 5
            data["_quest_status_v2"] = True
            changed = True

        return changed

    def normalize_parties(self, parties: List[Dict[str, Any]], units: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Exactly PARTY_COUNT parties (1..4), each with >=1 owned unit and aligned equipment."""
        if units is None:
            units = self.data["units"]
        owned = {int(u.get("unit_id", 0) or 0) for u in units.values()}
        owned.discard(0)
        by_num = {}
        for pt in parties or []:
            try:
                by_num[int(pt.get("number", pt.get("id", 0)))] = pt
            except (TypeError, ValueError):
                continue
        first = by_num.get(1, {})
        fallback, _ = normalize_party(first.get("unit_list"), first.get("equipment_list"), owned, [])
        fallback_ids = parse_csv_ints(fallback, default=[]) or sorted(owned)[:3]
        out = []
        for n in range(1, PARTY_COUNT + 1):
            pt = by_num.get(n, {})
            ul, el = normalize_party(pt.get("unit_list"), pt.get("equipment_list"), owned, fallback_ids)
            out.append({
                "id": n,
                "name": str(pt.get("name") or f"Party {n}"),
                "number": n,
                "unit_list": ul,
                "equipment_list": el,
            })
        return out

    def _apply_identity(self, data: Dict[str, Any]) -> bool:
        """A friend account's uuid/token are owned by the account record, never by the save."""
        changed = False
        pl = data.setdefault("player", {})
        for k in ("uuid", "token"):
            v = self.identity.get(k)
            if v and pl.get(k) != v:
                pl[k] = v
                changed = True
        return changed

    def _load_or_init(self) -> Dict[str, Any]:
        os.makedirs(os.path.dirname(self.save_path), exist_ok=True)
        if os.path.exists(self.save_path):
            try:
                with open(self.save_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                changed = self._migrate_save(data)
                changed = self._apply_identity(data) or changed
                if changed:
                    self._write_disk(data)
                return data
            except Exception:
                pass
        data = self._default_save()
        self._write_disk(data)
        return data

    def _write_disk(self, data: Optional[Dict[str, Any]] = None) -> None:
        obj = self.data if data is None else data
        tmp = self.save_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.save_path)

    def save(self) -> None:
        with self.lock:
            self._write_disk()

    def backup(self, tag: str = "manual") -> str:
        with self.lock:
            dst = os.path.join(os.path.dirname(self.save_path), f"save_backup_{tag}.json")
            if os.path.exists(self.save_path):
                shutil.copy2(self.save_path, dst)
            return dst

    def get_player(self) -> Dict[str, Any]:
        with self.lock:
            p = self.data["player"]
            p["last_login"] = now_iso()
            if self.cfg.get("sandbox", {}).get("free_stamina", False):
                p["recovery_time"] = now_ms()
                p["stamina"] = max(int(p.get("stamina", 999)), 999)
            else:
                self._regen_stamina(p)
            return dict(p)

    # --- Normal game economy (client constants) --------------------------------------------------
    # MasterDataManager.STAMINA_RECOVERY_TIME = 360000 ms (1 point / 6 min) up to GetUserStaminaMax(level)
    # (user_levels.json "stamina": 100 at every level). Items/level-ups may push stamina past the cap.
    STAMINA_RECOVERY_MS = 360000

    def stamina_max(self) -> int:
        try:
            with open(os.path.join(MASTER_DIR, "user_levels.json"), encoding="utf-8") as f:
                t = json.load(f).get("stamina", [])
            lv = int(self.data["player"].get("level", 1) or 1)
            v = int(t[lv]) if lv < len(t) else 100
            return v if 0 < v < 100000 else 100
        except (OSError, ValueError, IndexError):
            return 100

    def _regen_stamina(self, p: Dict[str, Any]) -> None:
        now = now_ms()
        anchor = int(p.get("recovery_time") or now)
        mx = self.stamina_max()
        st = int(p.get("stamina", 0) or 0)
        if st >= mx or anchor > now:
            p["recovery_time"] = now
            return
        ticks = (now - anchor) // self.STAMINA_RECOVERY_MS
        if ticks > 0:
            st = min(mx, st + int(ticks))
            anchor += int(ticks) * self.STAMINA_RECOVERY_MS
        p["stamina"] = st
        p["recovery_time"] = now if st >= mx else anchor

    def spend_stamina(self, amount: int) -> bool:
        with self.lock:
            p = self.data["player"]
            self._regen_stamina(p)
            if amount <= 0:
                return True
            if int(p.get("stamina", 0)) < amount:
                return False
            was_full = int(p["stamina"]) >= self.stamina_max()
            p["stamina"] = int(p["stamina"]) - amount
            if was_full and int(p["stamina"]) < self.stamina_max():
                p["recovery_time"] = now_ms()  # regeneration starts counting from now
            return True

    def add_player_exp(self, amount: int) -> int:
        """Player EXP = stamina spent (wiki: Player Rank). Each level up refunds 100 stamina."""
        from .gm import player_level  # user_levels.json table
        with self.lock:
            p = self.data["player"]
            old = int(p.get("level", 1) or 1)
            p["exp"] = int(p.get("exp", 0) or 0) + max(0, int(amount))
            new = max(old, player_level(int(p["exp"])))
            if new > old:
                p["level"] = new
                p["stamina"] = int(p.get("stamina", 0) or 0) + 100 * (new - old)
            return new - old

    def spend_currency(self, currency: str, amount: int) -> bool:
        """currency: 'stone' (free stones first, then paid = CurrencyType.DVSwithFreeDVS), 'paid' (DVS only),
        'doller', or an item id. Returns False (and spends nothing) if there is not enough."""
        amount = int(amount or 0)
        if amount <= 0:
            return True
        with self.lock:
            p = self.data["player"]
            if currency == "stone":
                free, paid = int(p.get("dvs", 0) or 0), int(p.get("dvs_payment", 0) or 0)
                if free + paid < amount:
                    return False
                use = min(free, amount)
                p["dvs"], p["dvs_payment"] = free - use, paid - (amount - use)
                return True
            if currency == "paid":
                if int(p.get("dvs_payment", 0) or 0) < amount:
                    return False
                p["dvs_payment"] = int(p["dvs_payment"]) - amount
                return True
            if currency == "doller":
                if int(p.get("doller", 0) or 0) < amount:
                    return False
                p["doller"] = int(p["doller"]) - amount
                return True
            it = self.data["items"].get(str(int(currency)))
            if not it or int(it.get("qty", 0)) < amount:
                return False
            it["qty"] = int(it["qty"]) - amount
            return True

    def ensure_uuid(self, uuid: Optional[str]) -> Dict[str, Any]:
        with self.lock:
            if self.identity.get("uuid"):
                return self.get_player()  # friend accounts keep the uuid their account record owns
            if uuid and uuid != "null" and uuid != "undefined":
                self.data["player"]["uuid"] = uuid
            return self.get_player()

    def get_units_list(self) -> List[Dict[str, Any]]:
        with self.lock:
            out = []
            for u in self.data["units"].values():
                if not isinstance(u.get("skill_levels"), str) or not u["skill_levels"]:
                    u["skill_levels"] = to_csv(u.get("skill_levels"), default="1,1,1")
                out.append(u)
            return out

    def get_equipments_list(self) -> List[Dict[str, Any]]:
        with self.lock:
            return list(self.data["equipments"].values())

    def get_items_list(self) -> List[Dict[str, Any]]:
        with self.lock:
            return list(self.data["items"].values())

    def skip_battle_only_stages(self) -> int:
        """Sandbox `skip_battle_only_stages` (default on): every stage with no story scene (master_chapters
        beginning_scenario_label and ending_scenario_label both "0") counts as cleared at 3 stars, so event and
        main-story maps go from one story node to the next. Its first-clear and first-3-star rewards are given.
        Done up front: quest/finish only returns the one stage played, the client reloads /quest rarely."""
        if not self.cfg.get("sandbox", {}).get("skip_battle_only_stages", True):
            return 0
        nos = lambda v: str(v if v is not None else "0").strip() in ("0", "", "None")
        rewards: Dict[int, List[Tuple[int, int]]] = {}
        for r in self.master.get_table("master_rewards"):
            rewards.setdefault(int(r.get("reward_id", 0) or 0), []).append((int(r.get("item_id", 0) or 0), int(r.get("item_qty", 0) or 0)))
        added = 0
        with self.lock:
            for ch in self.master.get_table("master_chapters"):
                if ch.get("id") is None or not (nos(ch.get("beginning_scenario_label")) and nos(ch.get("ending_scenario_label"))):
                    continue
                k = str(int(ch["id"]))
                q = self.data["quests"].get(k)
                prev = int((q or {}).get("status", 0) or 0)
                if prev >= 5:
                    continue
                if q is None:
                    q = {"id": self._alloc_id(), "chapter_id": int(ch["id"]), "status": 0,
                         "supporter_player_uuid": "", "supporter_unit_id": 0, "unit_list": "0"}
                    self.data["quests"][k] = q
                q["status"] = 5
                grant = []
                if prev < 3:
                    grant += rewards.get(int(ch.get("first_reward_id") or 0), [])
                grant += rewards.get(int(ch.get("first_s3_reward_id") or 0), [])
                for iid, qty in grant:
                    if iid <= 0 or qty <= 0:
                        continue
                    if iid in (1, 2):
                        self.data["player"]["dvs"] = int(self.data["player"].get("dvs", 0)) + qty
                    elif iid == 3:
                        self.data["player"]["doller"] = int(self.data["player"].get("doller", 0)) + qty
                    elif iid == 5:
                        self.data["player"]["stamina"] = int(self.data["player"].get("stamina", 0)) + qty
                    else:
                        k2 = str(iid)
                        it = self.data["items"].get(k2)
                        if it:
                            it["qty"] = int(it.get("qty", 0)) + qty
                        else:
                            self.data["items"][k2] = {"id": self._alloc_id(), "item_id": iid, "expiring": "", "qty": qty}
                added += 1
            if added:
                self.data["galleries"] = self.compute_galleries()
                self.compute_exstills()
                self.save()
        return added

    def get_quests_list(self) -> List[Dict[str, Any]]:
        with self.lock:
            out = []
            for q in self.data["quests"].values():
                # ApiResponseQuestData has: int supporter_player_uuid, string unit_list
                sup_raw = q.get("supporter_player_uuid", 0)
                try:
                    sup_int = int(sup_raw) if sup_raw not in ("", None) else 0
                except (TypeError, ValueError):
                    sup_int = 0
                out.append({
                    "id": int(q.get("id", 0)),
                    "chapter_id": int(q.get("chapter_id", 0)),
                    "status": int(q.get("status", 0)),
                    "supporter_player_uuid": sup_int,
                    "supporter_unit_id": int(q.get("supporter_unit_id", 0) or 0),
                    "unit_list": to_csv(q.get("unit_list"), default="0"),
                })
            return out

    @staticmethod
    def format_battle_quest(q: Dict[str, Any]) -> Dict[str, Any]:
        """Format quest for ApiResponseBattleStartData / ApiResponseBattleEndData (string supporter_player_uuid, CSV string unit_list)."""
        sup = q.get("supporter_player_uuid", "")
        return {
            "id": int(q.get("id", 0)),
            "chapter_id": int(q.get("chapter_id", 0)),
            "status": int(q.get("status", 0)),
            "supporter_player_uuid": "" if sup in (None, 0, "0") else str(sup),
            "supporter_unit_id": int(q.get("supporter_unit_id", 0) or 0),
            "unit_list": to_csv(q.get("unit_list"), default="0"),
        }

    def stock_scout_tickets(self, groups: List[Dict[str, Any]]) -> int:
        """Sandbox: keep `sandbox.scout_ticket_stock` (default 99) of every ticket the Recommendation/Flyer scouts
        use plus every partner/Eidos select ticket (items 1/8, 1/9). UIScout only lists ticket scouts whose
        ticket you own (UserDataManager.GetInventoryNum / GetInventoryPossessionList). 0 turns it off."""
        n = int(self.cfg.get("sandbox", {}).get("scout_ticket_stock", 0) or 0)
        if n <= 0:
            return 0
        ids = {int((g.get("detail") or {}).get("ticket_id") or 0) for g in groups
               if (g.get("detail") or {}).get("gacha_type") in ("Recommendation", "Flyer")}
        ids |= {int(i["id"]) for i in self.master.get_table("master_items")
                if (int(i.get("major_category", 0) or 0), int(i.get("middle_category", 0) or 0)) in ((1, 8), (1, 9))}
        ids.discard(0)
        changed = 0
        with self.lock:
            for iid in ids:
                k = str(iid)
                cur = int(self.data["items"].get(k, {}).get("qty", 0) or 0)
                if cur < n:
                    if k in self.data["items"]:
                        self.data["items"][k]["qty"] = n
                    else:
                        self.data["items"][k] = {"id": self._alloc_id(), "item_id": iid, "expiring": "", "qty": n}
                    changed += 1
            if changed:
                self.save()
        return changed

    def add_item(self, item_id: int, qty: int) -> Dict[str, Any]:
        with self.lock:
            k = str(int(item_id))
            if k in self.data["items"]:
                self.data["items"][k]["qty"] = max(0, int(self.data["items"][k]["qty"]) + int(qty))
            else:
                self.data["items"][k] = {
                    "id": self._alloc_id(),
                    "item_id": int(item_id),
                    "expiring": "",
                    "qty": max(0, int(qty)),
                }
            self.save()
            return self.data["items"][k]

    def grant_reward(self, item_id: int, amount: int) -> str:
        """Grant one master reward line (product/shop item). Returns what kind of thing it was.

        master_items 1 = Dragon Vein stone (free), 2 = Dragon Vein stone (paid) -> player.dvs,
        3 = Doller -> player.doller, 5 = stamina; units/equipments by master id; anything else is an item.
        """
        item_id, amount = int(item_id), max(1, int(amount or 1))
        if item_id in (1, 2):
            with self.lock:
                self.data["player"]["dvs"] = int(self.data["player"].get("dvs", 0)) + amount
                self.save()
            return "dvs"
        if item_id == 3:
            with self.lock:
                self.data["player"]["doller"] = int(self.data["player"].get("doller", 0)) + amount
                self.save()
            return "doller"
        if item_id == 5:
            with self.lock:
                self.data["player"]["stamina"] = int(self.data["player"].get("stamina", 0)) + amount
                self.save()
            return "stamina"
        if any(int(i.get("id", -1)) == item_id for i in self.master.get_table("master_items")):
            self.add_item(item_id, amount)
            return "item"
        if self.master.is_unit_available(item_id):
            for _ in range(amount):
                self.grant_unit(item_id)
            return "unit"
        if any(int(e.get("id", -1)) == item_id for e in self.master.get_table("master_equipments")):
            for _ in range(amount):
                self.grant_equipment(item_id)
            return "equipment"
        self.add_item(item_id, amount)
        return "item"

    def grant_product(self, product_id: int, table: str = "master_products") -> Dict[str, Any]:
        """Free purchase: grant every reward line of a master_products / master_shops entry."""
        prod = next((x for x in self.master.get_table(table) if int(x.get("id", -1)) == int(product_id)), None)
        if prod is None:
            return {"ok": False, "product_id": int(product_id), "granted": []}
        granted = []
        for it in prod.get("items") or []:
            kind = self.grant_reward(int(it.get("item_id", 0)), int(it.get("amount", 1) or 1))
            granted.append({"item_id": int(it.get("item_id", 0)), "amount": int(it.get("amount", 1) or 1), "kind": kind})
        with self.lock:
            log = self.data.setdefault("purchase_log", [])
            log.append({"table": table, "id": int(product_id), "name": prod.get("name", ""), "at": int(time.time())})
            del log[:-200]
            self.save()
        return {"ok": True, "product_id": int(product_id), "name": prod.get("name", ""), "granted": granted}

    def grant_unit(self, unit_id: int, maxed: bool = False) -> Tuple[Dict[str, Any], bool]:
        with self.lock:
            k = str(int(unit_id))
            is_new = k not in self.data["units"]
            if is_new:
                self.data["units"][k] = self._make_unit(int(unit_id), maxed=maxed)
            else:
                u = self.data["units"][k]
                u["possession"] = int(u.get("possession", 1)) + 1
                if maxed:
                    self.set_unit_maxed(u)
            self.save()
            return self.data["units"][k], is_new

    def grant_equipment(self, master_eq_id: int, maxed: bool = False) -> Dict[str, Any]:
        with self.lock:
            master_eqs = self.master.get_table("master_equipments")
            meq = next((e for e in master_eqs if int(e.get("id", -1)) == int(master_eq_id)), None)
            if meq is None:
                meq = {"id": int(master_eq_id), "rarity": 4}
            eq = self._make_equipment(meq, maxed=maxed)
            self.data["equipments"][str(eq["id"])] = eq
            self.save()
            return eq

    # --- Sandbox / Admin Bulk Unlock Operations ---

    def unlock_all_units(self, maxed: bool = True) -> int:
        with self.lock:
            master_units = self.master.get_table("master_units")
            count = 0
            for mu in master_units:
                uid = mu.get("id")
                if uid is None or not self.master.is_unit_available(int(uid)):
                    continue
                k = str(int(uid))
                if k not in self.data["units"]:
                    self.data["units"][k] = self._make_unit(int(uid), maxed=maxed)
                elif maxed:
                    u = self.data["units"][k]
                    self.set_unit_maxed(u)
                count += 1
            self.save()
            return count

    def unlock_all_equipments(self, maxed: bool = True) -> int:
        with self.lock:
            master_eqs = self.master.get_table("master_equipments")
            existing_master_ids = {int(e.get("master_equipment_id", -1)) for e in self.data["equipments"].values()}
            count = 0
            for meq in master_eqs:
                mid = meq.get("id")
                if mid is None:
                    continue
                if int(mid) not in existing_master_ids:
                    eq = self._make_equipment(meq, maxed=maxed)
                    self.data["equipments"][str(eq["id"])] = eq
                    existing_master_ids.add(int(mid))
                    count += 1
            self.save()
            return count

    def unlock_all_items(self, qty: int = 9999) -> int:
        with self.lock:
            master_items = self.master.get_table("master_items")
            count = 0
            for mi in master_items:
                iid = mi.get("id")
                if iid is None:
                    continue
                k = str(int(iid))
                if k in self.data["items"]:
                    self.data["items"][k]["qty"] = max(int(self.data["items"][k]["qty"]), qty)
                else:
                    self.data["items"][k] = {
                        "id": self._alloc_id(),
                        "item_id": int(iid),
                        "expiring": "",
                        "qty": qty,
                    }
                count += 1
            self.save()
            return count

    def unlock_all_stills_and_gallery(self) -> Dict[str, int]:
        with self.lock:
            stills = self.master.get_table("master_still")
            existing_stills = {(int(s["unit_id"]), int(s["still_no"])) for s in self.data["unit_exstills"]}
            s_added = 0
            for ms in stills:
                uid = int(ms.get("character_base_id") or 0)  # StillGID, what the client matches on
                num = int(ms.get("number") or 1)
                if uid and (uid, num) not in existing_stills:
                    self.data["unit_exstills"].append({
                        "id": self._alloc_id(),
                        "unit_id": uid,
                        "still_no": num,
                    })
                    existing_stills.add((uid, num))
                    s_added += 1

            galleries = self.master.get_table("master_galleries")
            existing_gal = set(self.data.get("galleries", []))
            g_added = 0
            for mg in galleries:
                gid = mg.get("id")
                if gid is not None and int(gid) not in existing_gal:
                    existing_gal.add(int(gid))
                    g_added += 1
            self.data["galleries"] = sorted(existing_gal)
            self.save()
            return {"stills_added": s_added, "galleries_total": len(self.data["galleries"])}

    def unlock_all_quests(self) -> int:
        with self.lock:
            chapters = self.master.get_table("master_chapters")
            count = 0
            for ch in chapters:
                cid = ch.get("id")
                if cid is None:
                    continue
                k = str(int(cid))
                if k not in self.data["quests"]:
                    self.data["quests"][k] = {
                        "id": self._alloc_id(),
                        "chapter_id": int(cid),
                        "status": 5,
                        "supporter_player_uuid": "",
                        "supporter_unit_id": 0,
                        "unit_list": "0",
                    }
                    count += 1
            self.save()
            return count

    def unlock_everything(self, maxed: bool = True) -> Dict[str, Any]:
        self.backup("pre_unlock_all")
        with self.lock:
            p = self.data["player"]
            p["dvs"] = 999999
            p["dvs_payment"] = 999999
            p["doller"] = 99999999
            p["stamina"] = 999
            p["level"] = 100
            p["pieceCoin"] = [{"rarity": r, "current_amount": 99999} for r in range(1, 7)]
            u_cnt = self.unlock_all_units(maxed=maxed)
            e_cnt = self.unlock_all_equipments(maxed=maxed)
            i_cnt = self.unlock_all_items(qty=9999)
            sg = self.unlock_all_stills_and_gallery()
            q_cnt = self.unlock_all_quests()
            self.save()
            return {
                "units": u_cnt,
                "equipments_added": e_cnt,
                "items": i_cnt,
                "stills_and_gallery": sg,
                "quests_added": q_cnt,
            }

    def max_all_owned(self) -> Dict[str, int]:
        with self.lock:
            u_cnt = 0
            for u in self.data["units"].values():
                self.set_unit_maxed(u)
                u_cnt += 1
            e_cnt = 0
            for e in self.data["equipments"].values():
                meq = self.master.get_row("master_equipments", int(e.get("master_equipment_id", 0) or 0)) or {}
                e["level"] = max(int(e.get("level", 1)), int(meq.get("max_equipment_level") or 60))
                e["experience"] = max(int(e.get("experience", 0)), 999999)
                e["limit_break_num"] = max(int(e.get("limit_break_num", 0)), 5)
                e["skill_level"] = max(int(e.get("skill_level", 1)), 7)
                e_cnt += 1
            self.save()
            return {"units_maxed": u_cnt, "equipments_maxed": e_cnt}

    # --- Save profiles ---------------------------------------------------------
    # save.json is always the live save the game talks to. Profiles are named snapshots in data/profiles/.
    # Switching stores the live save under the active name, then loads the chosen profile into save.json.
    # uuid/token are kept, so the game client (which caches them) keeps working; return to title to reload.

    def active_profile(self) -> str:
        if self.is_host:
            return str(self.cfg.get("active_profile") or "Main")
        try:
            return open(os.path.join(os.path.dirname(self.save_path), "active_profile.txt"), encoding="utf-8").read().strip() or "Main"
        except OSError:
            return "Main"

    def _set_active_profile(self, name: str) -> None:
        if self.is_host:
            self.cfg["active_profile"] = name
            save_config(self.cfg)
        else:
            with open(os.path.join(os.path.dirname(self.save_path), "active_profile.txt"), "w", encoding="utf-8") as f:
                f.write(name)

    def _profile_path(self, name: str) -> str:
        if not _PROFILE_RX.match(name or ""):
            raise ValueError("Profile names use letters, numbers, spaces, - and _ (max 40).")
        return os.path.join(self.profiles_dir, f"{name}.json")

    def list_profiles(self) -> List[Dict[str, Any]]:
        os.makedirs(self.profiles_dir, exist_ok=True)
        active = self.active_profile()
        out, names = [], set()
        for fn in sorted(os.listdir(self.profiles_dir)):
            if not fn.endswith(".json"):
                continue
            name = fn[:-5]
            names.add(name)
            if name == active:
                continue
            try:
                d = json.load(open(os.path.join(self.profiles_dir, fn), encoding="utf-8"))
            except Exception:
                continue
            out.append(self._profile_summary(name, d, False, os.path.getmtime(os.path.join(self.profiles_dir, fn))))
        with self.lock:
            out.insert(0, self._profile_summary(active, self.data, True, os.path.getmtime(self.save_path) if os.path.exists(self.save_path) else time.time()))
        return out

    @staticmethod
    def _profile_summary(name: str, d: Dict[str, Any], active: bool, mtime: float) -> Dict[str, Any]:
        p = d.get("player", {})
        return {
            "name": name, "active": active, "updated": int(mtime),
            "player_name": p.get("name", ""), "hero_name": p.get("hero_name", ""), "level": p.get("level", 1),
            "dvs": p.get("dvs", 0), "doller": p.get("doller", 0),
            "units": len(d.get("units", {})), "equipments": len(d.get("equipments", {})), "items": len(d.get("items", {})),
            "quests": len(d.get("quests", {})),
        }

    def _store_active_snapshot(self) -> None:
        os.makedirs(self.profiles_dir, exist_ok=True)
        with self.lock:
            with open(self._profile_path(self.active_profile()), "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)

    def create_profile(self, name: str, source: str = "blank") -> Dict[str, Any]:
        path = self._profile_path(name)
        if os.path.exists(path) or name == self.active_profile():
            raise ValueError(f"A profile named {name!r} already exists.")
        os.makedirs(self.profiles_dir, exist_ok=True)
        with self.lock:
            data = json.loads(json.dumps(self.data)) if source == "current" else self._default_save()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        return {"name": name}

    def switch_profile(self, name: str) -> Dict[str, Any]:
        if name == self.active_profile():
            return {"name": name, "changed": False}
        path = self._profile_path(name)
        if not os.path.exists(path):
            raise ValueError(f"No profile named {name!r}.")
        self._store_active_snapshot()
        data = json.load(open(path, encoding="utf-8"))
        with self.lock:
            keep = {k: self.data["player"].get(k) for k in ("uuid", "token")}
            data.setdefault("player", {}).update({k: v for k, v in keep.items() if v})
            self._migrate_save(data)
            self._apply_identity(data)
            self.data = data
            self._write_disk()
        os.remove(path)  # the live save is now this profile; its snapshot is written again when switching away
        self._set_active_profile(name)
        return {"name": name, "changed": True}

    def rename_profile(self, old: str, new: str) -> Dict[str, Any]:
        newp = self._profile_path(new)
        if os.path.exists(newp) or new == self.active_profile():
            raise ValueError(f"A profile named {new!r} already exists.")
        if old == self.active_profile():
            self._set_active_profile(new)
        else:
            os.replace(self._profile_path(old), newp)
        return {"name": new}

    def delete_profile(self, name: str) -> Dict[str, Any]:
        if name == self.active_profile():
            raise ValueError("Switch to another profile before deleting this one.")
        path = self._profile_path(name)
        if not os.path.exists(path):
            raise ValueError(f"No profile named {name!r}.")
        trash = os.path.join(self.profiles_dir, "_deleted")
        os.makedirs(trash, exist_ok=True)
        os.replace(path, os.path.join(trash, f"{name}-{int(time.time())}.json"))  # recoverable
        return {"name": name}

    def reset_save(self) -> str:
        b = self.backup("pre_reset")
        with self.lock:
            self.data = self._default_save()
            self.save()
        return b

    # --- Scouting: rates and pools from the AnotherEidos R wiki (tools/build_wiki_tables.py) ---------

    def scout_tables(self) -> Dict[str, Any]:
        if getattr(self, "_scout_tables", None) is None:
            path = os.path.join(os.path.dirname(MASTER_DIR), "wiki", "scout_tables.json")
            try:
                with open(path, encoding="utf-8") as f:
                    self._scout_tables = json.load(f)
            except (OSError, ValueError):
                self._scout_tables = {}
        return self._scout_tables

    def _unit_rarity(self, uid: int) -> int:
        mu = self.master.get_row("master_units", int(uid)) or {}
        return int(mu.get("rarity", 3) or 0)

    def _usable_units(self, ids) -> List[int]:
        return [int(i) for i in ids if self.master.get_row("master_units", int(i)) and self.master.is_unit_available(int(i))]

    def _all_scoutable(self) -> List[int]:
        return self._usable_units(int(u["id"]) for u in self.master.get_table("master_units")
                                  if u.get("id") is not None and int(u["id"]) < 90000)

    @staticmethod
    def _weighted(weights: Dict[Any, float]):
        tot = sum(w for w in weights.values() if w > 0)
        r = random.random() * tot
        for k, w in weights.items():
            if w <= 0:
                continue
            r -= w
            if r <= 0:
                return k
        return next(iter(weights))

    def _roll_one(self, pool_by_rarity: Dict[int, List[int]], rates: Dict[int, float], pickups: List[int]):
        """One pull: wiki rates per rarity; each pickup takes +pickup_each% out of the 3-star rate."""
        weights: Dict[Any, float] = {r: float(p) for r, p in rates.items() if pool_by_rarity.get(r)}
        rt = self.scout_tables().get("rates", {}).get("character", {})
        each, src = float(rt.get("pickup_each", 1)), int(rt.get("pickup_from", 3))
        for pid in pickups:
            if src in weights:
                take = min(each, weights[src])
                weights[src] -= take
                weights[("pick", pid)] = take
        k = self._weighted(weights)
        if isinstance(k, tuple):
            return k[1]
        return random.choice(pool_by_rarity[k])

    def _by_rarity(self, ids, rarity_of) -> Dict[int, List[int]]:
        out: Dict[int, List[int]] = {}
        for i in ids:
            out.setdefault(rarity_of(i), []).append(i)
        return out

    def banner_number(self, housing_id: str) -> int:
        import re
        m = re.search(r"PickUP_(\d+)", housing_id or "")
        return int(m.group(1)) if m else 0

    def roll_units(self, count: int, group: Optional[Dict[str, Any]] = None) -> List[int]:
        """Character scout. Premium banners: Standard Scouting pool + the banner's pickups, 6/5/4/3-star at
        2/10/50/38 %, each pickup +1 % from the 3-star rate (wiki: Character Scouting). Flyers: Flyers Only +
        Standard, weighted to 1-3 stars. Partner referrals ("N_Star_Rec"): Standard + Limited of that rarity."""
        tables = self.scout_tables()
        pools = tables.get("pools", {})
        det = (group or {}).get("detail") or {}
        gtype = str(det.get("gacha_type") or "Premium")
        housing = str(det.get("housing_id") or "")
        standard = self._usable_units(pools.get("standard", [])) or self._all_scoutable()
        boost = float(self.cfg.get("sandbox", {}).get("ssr_rate_boost", 0.0) or 0.0)
        results: List[int] = []
        if gtype == "Recommendation":
            import re
            m = re.search(r"Housing_(\d)_Star_Rec", housing)
            pool = self._usable_units(set(pools.get("standard", [])) | set(pools.get("limited", [])))
            ev = REFERRAL_BANNERS.get(housing)
            if ev:
                bnr = tables.get("banners", {})
                evpool = self._usable_units({u for n in ev for u in bnr.get(str(n), {}).get("pickups", [])})
                if evpool:
                    return [random.choice(evpool) for _ in range(count)]
            if m:
                pool = [u for u in pool if self._unit_rarity(u) == int(m.group(1))] or pool
            else:
                pool = [u for u in pool if self._unit_rarity(u) >= 5] or pool
            return [random.choice(pool) for _ in range(count)] if pool else []
        if gtype == "Flyer":
            ids = self._usable_units(set(standard) | set(pools.get("flyers", [])))
            rates = {int(k): float(v) for k, v in tables.get("rates", {}).get("flyer", {"1": 45, "2": 35, "3": 15, "4": 4, "5": 0.9, "6": 0.1}).items()}
            by = self._by_rarity(ids, self._unit_rarity)
            return [self._roll_one(by, rates, []) for _ in range(count)] if ids else []
        bn = tables.get("banners", {}).get(str(self.banner_number(housing)), {})
        pickups = self._usable_units(bn.get("pickups", []))
        rates = {int(k): float(v) for k, v in tables.get("rates", {}).get("character", {"6": 2, "5": 10, "4": 50, "3": 38}).items() if k.isdigit()}
        if boost > 0:  # sandbox "high-rarity boost": moves that share of the 4/3-star rate up to 6/5 stars
            moved = (rates.get(4, 0) + rates.get(3, 0)) * min(1.0, boost)
            rates[4] = rates.get(4, 0) * (1 - min(1.0, boost)); rates[3] = rates.get(3, 0) * (1 - min(1.0, boost))
            rates[6] = rates.get(6, 0) + moved * 0.25; rates[5] = rates.get(5, 0) + moved * 0.75
        by = self._by_rarity([u for u in standard if u not in pickups], self._unit_rarity)
        for _ in range(count):
            results.append(self._roll_one(by, rates, pickups))
        return results

    def roll_equipments(self, count: int, group: Optional[Dict[str, Any]] = None) -> List[int]:
        """Eidos scout: Standard Eidos pool (+ banner pickups), 6/5/4/3-star at 2/10/50/34 % (wiki: Eidos Scouting)."""
        tables = self.scout_tables()
        eq_ids = {int(e["id"]): int(e.get("rarity", 3) or 3) for e in self.master.get_table("master_equipments") if e.get("id") is not None}
        std = [i for i in tables.get("eidos", {}).get("standard", []) if i in eq_ids] or list(eq_ids)
        pick = []
        if group:
            bn = str((group.get("detail") or {}).get("housing_id") or "").replace("Eidos_", "")
            pick = [i for i in tables.get("eidos", {}).get("banners", {}).get(bn, {}).get("pickups", []) if i in eq_ids]
        rates = {int(k): float(v) for k, v in tables.get("rates", {}).get("eidos", {"6": 2, "5": 10, "4": 50, "3": 34, "2": 4}).items()}
        by = self._by_rarity([i for i in std if i not in pick], lambda i: eq_ids[i])
        return [self._roll_one(by, rates, pick) for _ in range(count)] if eq_ids else []

    def ether_for_dupe(self, rarity: int) -> Tuple[int, int]:
        """(pieceCoin rarity, amount) for a duplicate: 6->10 gold, 5->10 silver, 4->10 bronze, 3->5 bronze, 1-2->1 bronze."""
        t = self.scout_tables().get("rates", {}).get("ether_per_dupe", {})
        r, n = t.get(str(int(rarity)), [4, 1])
        return int(r), int(n)

    def add_piece_coins(self, rarity: int, amount: int) -> None:
        with self.lock:
            coins = self.data["player"].setdefault("pieceCoin", [])
            c = next((x for x in coins if int(x.get("rarity", 0)) == int(rarity)), None)
            if c is None:
                c = {"rarity": int(rarity), "current_amount": 0}
                coins.append(c)
            c["current_amount"] = int(c.get("current_amount", 0)) + int(amount)

    def scout_grant_unit(self, uid: int) -> Dict[str, Any]:
        """Scouted hero: new -> added; duplicate -> one memory (item 110000+id, used for proficiency)."""
        k = str(int(uid))
        if k in self.data["units"]:
            mem = next((i for i in self.master.get_table("master_items")
                        if int(i.get("major_category", 0) or 0) == 2 and int(i.get("middle_category", 0) or 0) == 4
                        and int(i.get("param", 0) or 0) == int(uid)), None)
            if mem:
                self.add_item(int(mem["id"]), 1)
            return self.data["units"][k]
        u, _new = self.grant_unit(int(uid))
        return u

    def scout_grant_equipment(self, eq_id: int) -> Optional[Dict[str, Any]]:
        """Scouted Eidos: new -> added; duplicate -> Ether by rarity (wiki: Eidoi Ether Conversion)."""
        owned = any(int(e.get("master_equipment_id", 0)) == int(eq_id) for e in self.data["equipments"].values())
        if owned:
            meq = next((e for e in self.master.get_table("master_equipments") if int(e.get("id", -1)) == int(eq_id)), {})
            self.add_piece_coins(*self.ether_for_dupe(int(meq.get("rarity", 3) or 3)))
            return None
        return self.grant_equipment(int(eq_id))
