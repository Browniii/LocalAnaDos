"""
Game API routes for LocalAnaDos (Another Eidos of Dragon Vein R v5.20.2).
All DTO field names match the IL2CPP v39 metadata dump of Assembly-CSharp.dll.
"""
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .envelope import make_response, now_iso
from .accounts import AccountStore, current_base, current_save, online_cfg
from .state import EIDOS_BANNER_ART, MasterDataCache, SaveManager, parse_csv_ints, to_csv, UNIT_MAX_PROFICIENCY, UNIT_MAX_LIKE


async def _json_body(request: Request) -> Dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        obj = json.loads(raw.decode("utf-8", "ignore"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


PAY_COMPLETE_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Purchase complete</title>
<style>body{margin:0;font-family:system-ui,sans-serif;background:#10141c;color:#e6e9ef;display:flex;min-height:100vh;
align-items:center;justify-content:center}main{padding:28px 36px;border:1px solid #2a3242;background:#161c27;text-align:center}
h1{font-size:20px;margin:0 0 8px}p{margin:0;color:#b8c0cc}</style></head><body><main>
<h1>Purchase complete</h1><p>{{NAME}}</p><p>Free on LocalAnaDos. Returning to the game&hellip;</p></main>
<script>
(function(){
  var sent=false;
  function done(){ if(sent) return; sent=true;
    try{ window.vuplex.postMessage({type:"paymentSuccess", message:"true"}); }catch(e){} }
  if (window.vuplex) { setTimeout(done, 400); } else { window.addEventListener("vuplexready", function(){ setTimeout(done, 400); }); }
  // Fallback for a web view without the Vuplex bridge: the client also treats this URL as completion.
  setTimeout(function(){ if(!sent){ sent=true; location.href="habbitlauncher://complete/"; } }, 3000);
})();
</script></body></html>"""


def build_game_router(cfg: Dict[str, Any], master: MasterDataCache, save: SaveManager,
                      accounts: AccountStore = None) -> APIRouter:
    r = APIRouter()

    def _bind_token(request: Request, token: Any) -> None:
        """check_exist_user / join / player/create carry the habbit_token from api/login: use it to pick the
        account. Offline every request is the host (middleware already chose host_save)."""
        if accounts is None or not online_cfg(cfg)["enabled"]:
            return
        acc = accounts.by_token(str(token or ""))
        if acc and not acc.get("banned") and (not acc.get("host") or request.state.is_host):
            current_save.set(accounts.save_for(acc))
            request.state.who = acc["email"]
        elif request.state.is_host:
            current_save.set(accounts.host_save)
        else:
            current_save.set(accounts.guest_save)

    def _base() -> str:
        return current_base.get() or f"http://127.0.0.1:{int(cfg.get('port', 10035))}"

    # =========================================================================
    # APP / LAUNCHER / MASTERDATA / HEARTBEAT
    # =========================================================================

    @r.api_route("/api/applist", methods=["GET", "POST"])
    async def api_applist():
        # Verified directly against https://habxbit.com/api/applist (top-level JSON, no status/ret wrapper)
        return {
            "launcher_version": "1.0.2.0",
            "launcher_request_uninstall": 0,
            "maintenance": 0,
            "apps": [
                {
                    "id": "1",
                    "name": "アナザーエイドスR",
                    "version": cfg.get("app_version", "5.20.2"),
                    "identifier": "com.Habbit.AnaDos",
                    "is_show": 1,
                    "maintenance": 0,
                    "download_url": "",
                    "created_at": None,
                    "updated_at": now_iso(),
                    "request_uninstall": 0,
                }
            ],
        }

    _END_KEYS = {"available_end", "exchanging_available_end", "end_time", "end_date", "valid_period_end"}
    _START_KEYS = {"available_start", "exchanging_available_start", "start_time", "start_date",
                   "stage_available_start", "valid_period_start"}  # not chapter open_date: 2121 = disabled

    def _open_date_windows(ret: Dict[str, Any]) -> Dict[str, Any]:
        """Time-limited content stays open locally: past events, ended shop offers, event stages, the
        login bonus. Only date-window fields change; the cache is untouched."""
        def fix_row(row: Dict[str, Any]) -> Dict[str, Any]:
            if not any(k in row for k in _END_KEYS) and not any(k in row for k in _START_KEYS):
                return row
            row = dict(row)
            for k in _END_KEYS:
                if isinstance(row.get(k), str) and row[k]:
                    row[k] = "2099-12-31 23:59:59"
            for k in _START_KEYS:
                if isinstance(row.get(k), str) and row[k]:
                    row[k] = "2020-01-01 00:00:00"
            return row
        out = {}
        for tk, tv in ret.items():
            if isinstance(tv, list) and tv and isinstance(tv[0], dict):
                out[tk] = [fix_row(x) if isinstance(x, dict) else x for x in tv]
            else:
                out[tk] = tv
        return out

    def _open_sealed_stages(ret: Dict[str, Any]) -> Dict[str, Any]:
        """12 main-story side stages (00_33_05, 00_37_03/05/06, 00_38_03/06, 00_40_03/05/06/07, 00_42_03/04) ship
        with clear_open_stage_id 9999999 (no such stage) and open_date 2121: the official server switched them
        off, so UserDataManager.UpdateClearOpenStageStatus can never open them. Their maps are in the client, so
        each one is chained to the stage before it in story order and unlocks by normal play."""
        rows = ret.get("master_chapters")
        if not isinstance(rows, list) or not rows:
            return ret
        ids = {int(c.get("id", 0)) for c in rows if isinstance(c, dict)}
        by_story: Dict[int, List[Dict[str, Any]]] = {}
        for c in rows:
            if isinstance(c, dict):
                by_story.setdefault(int(c.get("story_id", 0) or 0), []).append(c)
        prev: Dict[int, int] = {}
        for lst in by_story.values():
            lst = sorted(lst, key=lambda c: (int(c.get("sort", 0) or 0), int(c.get("id", 0))))
            for i in range(1, len(lst)):
                prev[int(lst[i]["id"])] = int(lst[i - 1]["id"])
        out = []
        for c in rows:
            if isinstance(c, dict) and int(c.get("clear_open_stage_id") or 0) > 0 and int(c["clear_open_stage_id"]) not in ids and int(c["id"]) in prev:
                c = dict(c, clear_open_stage_id=prev[int(c["id"])], open_date=None)
            out.append(c)
        return dict(ret, master_chapters=out)

    @r.api_route("/master/world_gacha_housing", methods=["GET", "POST"])
    async def master_world_gacha_housing():
        return make_response(cfg, ret=master.get_world_gacha_housing_ret(), player=None)

    @r.api_route("/master/bundle", methods=["GET", "POST"])
    async def master_bundle(request: Request):
        raw = await request.body()
        qs = str(request.url.query)
        hdrs = dict(request.headers)
        ret = master.fetch_or_get_bundle(raw, qs, hdrs)
        if cfg.get("sandbox", {}).get("unlock_all_on_master_load", False) and isinstance(ret, dict) and ret:
            if len(save.data.get("units", {})) <= 5 and master.get_table("master_units"):
                save.unlock_everything(maxed=True)
        if cfg.get("sandbox", {}).get("open_all_dates", True) and isinstance(ret, dict):
            ret = _open_date_windows(ret)
        if cfg.get("sandbox", {}).get("open_sealed_stages", True) and isinstance(ret, dict):
            ret = _open_sealed_stages(ret)
        return make_response(cfg, ret=ret, player=None)

    @r.api_route("/api/heartbeat", methods=["GET", "POST"])
    @r.api_route("/heartbeat", methods=["GET", "POST"])
    async def api_heartbeat():
        return make_response(cfg, ret={}, player=save.get_player())

    # =========================================================================
    # AUTH / LOGIN / CREATE / USER CHECK
    # =========================================================================

    @r.post("/apiext/check_exist_user")
    async def api_check_exist_user(request: Request):
        body = await _json_body(request)
        _bind_token(request, body.get("habbit_token"))
        p = save.get_player()
        return make_response(cfg, ret={"uuid": p["uuid"]}, player=p)

    def _login_bonus_sheets(tick: bool = False):
        """Daily 30-square login bonus from master_login_bonuses / master_login_rewards_packs.
        UILoginBonus.updateSheet indexes entry 0 without a check, so the sheet must never be empty.
        Returns (sheets, newly_acquired)."""
        import datetime as _dt
        bonuses = master.get_table("master_login_bonuses") or []
        if not bonuses:
            return [], False
        lb = bonuses[0]
        packs = sorted([r for r in (master.get_table("master_login_rewards_packs") or [])
                        if int(r.get("pack_id", 0)) == int(lb.get("rewards_pack_id", 0))],
                       key=lambda r: int(r.get("square", 0)))
        if not packs:
            return [], False
        days = len(packs)
        today = _dt.date.today().isoformat()
        new = False
        with save.lock:
            st = save.data.setdefault("login_bonus", {"day": 0, "last": ""})
            if tick and st.get("last") != today:
                st["day"] = int(st.get("day", 0)) % days + 1
                st["last"] = today
                row = packs[st["day"] - 1]
                for i in range(1, 6):
                    iid, qty = int(row.get(f"item_id_{i}", 0) or 0), int(row.get(f"qty_{i}", 0) or 0)
                    if iid and qty:
                        save.grant_reward(iid, qty)
                new = True
                save.save()
            day = int(st.get("day", 0))
        now = _dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        sheet = [{
            "id": idx + 1,
            "master_login_bonus_id": int(lb["id"]),
            "stamp_square_num": int(r.get("square", idx + 1)),
            "rewards_pack_rec_id": int(r["id"]),
            "acquired": 1 if int(r.get("square", idx + 1)) <= day else 0,
            "acquired_count": 1 if int(r.get("square", idx + 1)) <= day else 0,
            "updated_at": now,
        } for idx, r in enumerate(packs)]
        return [{"master_login_bonus_id": int(lb["id"]), "login_sheet": sheet}], new

    def _login_ret() -> Dict[str, Any]:
        return {
            "items": save.get_items_list(),
            "login_bonus_doller": 0,
            "login_bonus_dvs": 0,
            "login_bonus_items": [],
            "acquired_login_bonus": [],
            "login_sheets": _login_bonus_sheets()[0],
            "subscription_doller": 0,
            "subscription_dvs": 0,
            "subscription_items": [],
            "distribution_doller": 0,
            "distribution_dvs": 0,
            "distribution_items": [],
            "distribution_units": [],
        }

    @r.post("/api/join")
    async def api_join(request: Request):
        body = await _json_body(request)
        _bind_token(request, body.get("habbit_token"))
        sheets, new_bonus = _login_bonus_sheets(tick=True)
        p = save.get_player()
        # ApiResponseLogin (decompiled): inventory + login/subscription/distribution bonus blocks.
        # Parsed with JsonUtility, so every field is sent explicitly (empty arrays, zero bonuses).
        return make_response(
            cfg,
            ret={
                "uuid": p["uuid"],
                "token": p["token"],
                "items": save.get_items_list(),
                "login_bonus_doller": 0,
                "login_bonus_dvs": 0,
                "login_bonus_items": [],
                "acquired_login_bonus": sheets if new_bonus else [],
                "login_sheets": sheets,
                "subscription_doller": 0,
                "subscription_dvs": 0,
                "subscription_items": [],
                "distribution_doller": 0,
                "distribution_dvs": 0,
                "distribution_items": [],
                "distribution_units": [],
            },
            player=p,
        )

    @r.post("/api/player/create")
    async def api_player_create(request: Request):
        body = await _json_body(request)
        _bind_token(request, body.get("habbit_token"))
        with save.lock:
            if body.get("name"):
                save.data["player"]["name"] = str(body["name"])
            save.save()
        p = save.get_player()
        return make_response(
            cfg,
            ret={"units": save.get_units_list(), "parties": save.data["parties"]},
            player=p,
        )

    @r.api_route("/api/login", methods=["GET", "POST"])
    async def api_login(request: Request):
        """Any credentials log in.

        Habbit launcher login (habxbit.com/api/login, ApiLauncherLogin) sends {"email","password"} and reads
        ApiResponseLauncherLoginBase = ApiResponseBase envelope + top-level "token"/"error". The client never
        validates email/password itself (only the 18+ birthday), so we accept anything, including blanks.
        The same response also carries the full ApiResponseLogin "ret" so any other caller is satisfied.
        """
        body = await _json_body(request)
        orig_host = (request.headers.get("x-original-host") or "").lower()
        launcher = "habxbit.com" in orig_host or "email" in body or "password" in body or not body
        if accounts is not None and launcher:
            # Online: friends need their own account (first login creates it; later logins check the password).
            # The host (offline mode, or online with the host key) can log in with anything, as before.
            ip = request.client.host if request.client else "?"
            acc, err = accounts.game_login(str(body.get("email") or ""), str(body.get("password") or ""),
                                           ip, bool(request.state.is_host))
            if err:
                return {"token": "", "error": err}  # MainTitleScene.LauncherLoginComplete shows this in a dialog
            if acc is not None:
                current_save.set(accounts.save_for(acc))
        if body.get("uuid"):
            save.ensure_uuid(body.get("uuid"))
        if body.get("lang"):
            with save.lock:
                save.data["lang"] = str(body["lang"])
                save.save()
        if body.get("email"):
            with save.lock:
                save.data["last_login_email"] = str(body["email"])
                save.save()
        p = save.get_player()
        if launcher:
            # Launcher login: shape verified against the real habxbit.com server. Never an error.
            return {"token": p["token"], "error": ""}
        return make_response(cfg, ret=_login_ret(), player=p)

    # =========================================================================
    # PLAYER PROFILE / HOME / LOGINBONUS / LANG / STAMINA / TOKEN
    # =========================================================================

    @r.api_route("/api/player/{uuid}", methods=["GET", "POST"])
    async def api_player(uuid: str, request: Request):
        p = save.ensure_uuid(uuid)
        if request.method == "POST":
            body = await _json_body(request)
            with save.lock:
                for field in (
                    "name",
                    "hero_name",
                    "partner_id",
                    "partner_rank",
                    "supporter_id",
                    "supporter_equipment_id",
                    "players_comment",
                    "bg_image",
                ):
                    if field in body and body[field] is not None:
                        save.data["player"][field] = body[field]
                save.save()
            p = save.get_player()
        return make_response(cfg, ret={}, player=p)

    @r.api_route("/api/player/{uuid}/home", methods=["GET", "POST"])
    async def api_home(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"give_delayed_items": []}, player=p)

    @r.api_route("/api/player/{uuid}/loginbonus", methods=["GET", "POST"])
    async def api_loginbonus(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"login_sheets": _login_bonus_sheets()[0], "subscription_info": []}, player=p)

    @r.post("/api/player/{uuid}/lang")
    async def api_lang(uuid: str, request: Request):
        body = await _json_body(request)
        p = save.ensure_uuid(uuid)
        if body.get("lang"):
            with save.lock:
                save.data["lang"] = str(body["lang"])
                save.save()
        return make_response(cfg, ret={}, player=p)

    @r.post("/api/player/{uuid}/stamina_recover")
    async def api_stamina_recover(uuid: str, request: Request):
        body = await _json_body(request)
        p = save.ensure_uuid(uuid)
        qty = int(body.get("qty", 1) or 1)
        with save.lock:
            save.data["player"]["stamina"] = int(save.data["player"].get("stamina", 0)) + 100 * qty
            save.save()
        return make_response(cfg, ret={}, player=save.get_player())

    @r.api_route("/api/player/{uuid}/habxbit_token", methods=["GET", "POST"])
    async def api_habbit_token(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"token": p["token"]}, player=p)

    @r.post("/api/player/{uuid}/add_currency")
    async def api_add_currency(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        with save.lock:
            save.data["player"]["dvs"] += int(body.get("dvs_qty", body.get("dvs", 0)) or 0)
            save.data["player"]["doller"] += int(body.get("doller_qty", body.get("doller", 0)) or 0)
            save.save()
        return make_response(cfg, ret={}, player=save.get_player())

    @r.post("/api/player/{uuid}/change_time")
    async def api_change_time(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        with save.lock:
            save.data["player"]["debug_time_shift_sec"] = int(body.get("shift_sec", body.get("sec", 0)) or 0)
            save.save()
        return make_response(cfg, ret={}, player=save.get_player())

    @r.api_route("/api/player/{uuid}/dragon_vein_list", methods=["GET", "POST"])
    async def api_dragon_vein_list(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"stones": {"payments": []}}, player=p)

    # =========================================================================
    # UNITS
    # =========================================================================

    @r.api_route("/api/player/{uuid}/unit", methods=["GET", "POST"])
    async def api_units(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"units": save.get_units_list()}, player=p)

    @r.api_route("/api/player/{uuid}/unit/exstills", methods=["GET", "POST"])
    async def api_unit_exstills(uuid: str):
        p = save.ensure_uuid(uuid)
        if save.compute_exstills():
            save.save()
        return make_response(cfg, ret={"unit_exstills": save.data.get("unit_exstills", [])}, player=p)

    def _find_unit(cid):
        cid = int(cid or 0)
        return next((u for u in save.data["units"].values() if int(u["id"]) == cid), None) or \
            next((u for u in save.data["units"].values() if int(u["unit_id"]) == cid), None)

    def _owned(iid):
        it = save.data["items"].get(str(int(iid)))
        return int(it.get("qty", 0)) if it else 0

    def _spend(iid, qty):
        """Take a cost the client already checked. Never goes below zero."""
        iid, qty = int(iid), max(0, int(qty or 0))
        if not iid or not qty:
            return
        p = save.data["player"]
        if iid in (1, 2):
            p["dvs"] = max(0, int(p.get("dvs", 0)) - qty)
        elif iid == 3:
            p["doller"] = max(0, int(p.get("doller", 0)) - qty)
        else:
            it = save.data["items"].get(str(iid))
            if it:
                it["qty"] = max(0, int(it.get("qty", 0)) - qty)

    def _item_param(iid):
        return int((master.get_row("master_items", int(iid)) or {}).get("param", 0) or 0)

    @r.post("/api/player/{uuid}/unit/exp_up")
    async def api_unit_exp_up(uuid: str, request: Request):
        # ApiUnitExpUp: data[{id, use_items[{item_id, qty}]}]. Battle Records give master_items.param EXP each;
        # EXP stops at the current rank's level cap (master_units.battle_params.levelmax).
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        data_list = body.get("data", [])
        if isinstance(data_list, dict):
            data_list = [data_list]
        updated_units: List[Dict[str, Any]] = []
        with save.lock:
            for entry in data_list:
                target = _find_unit(entry.get("id"))
                if not target:
                    continue
                gain = 0
                for ui in entry.get("use_items", []) or []:
                    iid, qty = int(ui.get("item_id", 0) or 0), int(ui.get("qty", 0) or 0)
                    qty = min(qty, _owned(iid))
                    if qty <= 0:
                        continue
                    gain += qty * _item_param(iid)
                    _spend(iid, qty)
                target["exp"] = int(target.get("exp", 0)) + gain
                save.clamp_unit(target)
                updated_units.append(target)
            save.save()
        return make_response(
            cfg,
            ret={"units": updated_units or save.get_units_list(), "items": save.get_items_list()},
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/unit/set_art")
    async def api_unit_set_art(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        data_list = body.get("data", [])
        if isinstance(data_list, dict):
            data_list = [data_list]
        updated = []
        with save.lock:
            for entry in data_list:
                uid = entry.get("id")
                art_id = int(entry.get("art_set_id", 0) or 0)
                target = next((u for u in save.data["units"].values() if u["id"] == uid or u["unit_id"] == uid), None)
                if target:
                    target["art_set_id"] = art_id
                    updated.append(target)
            save.save()
        return make_response(cfg, ret={"units": updated or save.get_units_list()}, player=save.get_player())

    @r.post("/api/player/{uuid}/unit/set_favorite")
    async def api_unit_set_favorite(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        chars = body.get("data", {}).get("chars", []) if isinstance(body.get("data"), dict) else body.get("chars", [])
        updated = []
        with save.lock:
            for c in chars:
                uid = c.get("unit_id")
                fav = int(c.get("favorite", 0) or 0)
                target = next((u for u in save.data["units"].values() if u["unit_id"] == uid or u["id"] == uid), None)
                if target:
                    target["favorite"] = fav
                    updated.append(target)
            save.save()
        return make_response(cfg, ret={"units": updated or save.get_units_list()}, player=save.get_player())

    @r.post("/api/player/{uuid}/unit/{cid}/promote")
    async def api_unit_promote(uuid: str, cid: int, request: Request):
        # Rank up by one. Cost = master_unit_promotions row named by the next rank's battle_params.rank_item_id.
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        updated = []
        with save.lock:
            target = _find_unit(cid)
            if target:
                uid = int(target.get("unit_id", 0) or 0)
                cur = int(target.get("promotion_num", 0) or 0)
                if cur < master.get_unit_max_promotion(uid):
                    mu = master.get_row("master_units", uid) or {}
                    bp = next((b for b in (mu.get("battle_params") or []) if int(b.get("rank", 0)) == cur + 2), {})
                    cost = master.get_row("master_unit_promotions", int(bp.get("rank_item_id", 0) or 0)) or {}
                    for n in range(1, 7):
                        _spend(cost.get(f"item_id_{n}", 0), cost.get(f"need_num_{n}", 0))
                    target["promotion_num"] = cur + 1
                save.clamp_unit(target)
                updated.append(target)
                save.save()
        return make_response(
            cfg,
            ret={"units": updated or save.get_units_list(), "items": save.get_items_list()},
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/unit/{cid}/break_limit")
    async def api_unit_break_limit(uuid: str, cid: int, request: Request):
        # Proficiency +1 (max 99), paid with the unit's Memories (use_items) and Draco (doller_s<rarity>).
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        updated = []
        d = body.get("data", {}) if isinstance(body.get("data"), dict) else {}
        with save.lock:
            target = _find_unit(cid)
            if target:
                cur = int(target.get("limit_break_num", 0) or 0)
                if cur < UNIT_MAX_PROFICIENCY:
                    for ui in d.get("use_items", []) or []:
                        _spend(ui.get("item_id", 0), min(int(ui.get("qty", 0) or 0), _owned(ui.get("item_id", 0))))
                    rarity = int((master.get_row("master_units", int(target["unit_id"])) or {}).get("rarity", 0) or 0)
                    row = next((x for x in master.get_table("master_unit_limit_breaks")
                                if int(x.get("limit_break_num", 0)) == cur + 1), {})
                    _spend(3, row.get(f"doller_s{rarity}", 0) or 0)
                    target["limit_break_num"] = cur + 1
                save.clamp_unit(target)
                updated.append(target)
                save.save()
        return make_response(
            cfg,
            ret={"units": updated or save.get_units_list(), "items": save.get_items_list(), "win": True},
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/unit/{cid}/enhance_skill")
    async def api_unit_enhance_skill(uuid: str, cid: int, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        updated = []
        with save.lock:
            target = next((u for u in save.data["units"].values() if u["id"] == cid or u["unit_id"] == cid), None)
            if target:
                # ApiSkillLevelup.SetSendParamater(skill_1_up_num, skill_2_up_num, skill_3_up_num):
                # enhance_skill_levels holds how many levels to ADD to each skill, not the new level.
                cur = parse_csv_ints(target.get("skill_levels"), [1, 1, 1]) or [1, 1, 1]
                while len(cur) < 3:
                    cur.append(1)
                caps = save.skill_level_caps(int(target["unit_id"]), int(target.get("promotion_num", 0) or 0))
                ups = body.get("enhance_skill_levels")
                if not isinstance(ups, list):
                    d = body.get("data") if isinstance(body.get("data"), dict) else {}
                    ups = d.get("enhance_skill_levels") or [1, 0, 0]
                for idx in range(3):
                    n = int(ups[idx] or 0) if idx < len(ups) else 0
                    cap = caps[idx] if idx < len(caps) else 0
                    for _ in range(max(0, n)):
                        if not cap or cur[idx] >= cap:
                            break
                        for iid, qty in save.skill_cost(int(target["unit_id"]), cur[idx] + 1):
                            _spend(iid, qty)
                        cur[idx] += 1
                target["skill_levels"] = to_csv(cur, default="1,1,1")
                save.clamp_unit(target)
                updated.append(target)
                save.save()
        return make_response(
            cfg,
            ret={"units": updated or save.get_units_list(), "items": save.get_items_list()},
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/unit/{cid}/enhance_likability")
    @r.post("/api/player/{uuid}/unit/enhance_likability2")
    async def api_unit_likability(uuid: str, request: Request, cid: int = 0):
        # ApiPresent: data.use_items[{item_id, qty}] -> each gift adds master_items.param intimacy
        # (green 1, blue 3, purple 5, yellow 10, orange 100), cap 100. Intimacy gates the Eternal
        # Ring (and through it gold rank); Bond is separate and is earned in battle.
        # ApiPresent2: data.chars[{unit_id, like}] + use_items + add_items.
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        updated = []
        with save.lock:
            d = body.get("data", {}) if isinstance(body.get("data"), dict) else {}
            gain = 0
            for ui in d.get("use_items", []) or []:
                iid = int(ui.get("item_id", 0) or 0)
                qty = min(int(ui.get("qty", 0) or 0), _owned(iid))
                if qty > 0:
                    gain += qty * _item_param(iid)
                    _spend(iid, qty)
            for ai in d.get("add_items", []) or []:
                if int(ai.get("item_id", 0) or 0) and int(ai.get("qty", 0) or 0) > 0:
                    save.add_item(int(ai["item_id"]), int(ai["qty"]))
            chars = d.get("chars", []) or []
            if chars:
                for ch in chars:
                    target = _find_unit(ch.get("unit_id"))
                    if target:
                        save.add_unit_like(target, int(ch.get("like", 0) or 0) or gain)
                        updated.append(target)
            elif cid:
                target = _find_unit(cid)
                if target:
                    save.add_unit_like(target, gain)
                    updated.append(target)
            save.data["galleries"] = save.compute_galleries()
            save.compute_exstills()
            save.save()
        return make_response(
            cfg,
            ret={
                "units": updated or save.get_units_list(),
                "items": save.get_items_list(),
                "unit_exstills": save.data.get("unit_exstills", []),
            },
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/unit/eternal_ring")
    async def api_unit_eternal_ring(uuid: str, request: Request):
        # ApiUseEternalRing: data[{id, eternal_ring_id}]. The client only offers it with intimacy 100 and an
        # Eternal Ring (item 30005) in the bag. Sets like_status = 1 (ring used = intimacy "100+"); bond may then grow to 200.
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        data_list = body.get("data", body)
        if isinstance(data_list, dict):
            data_list = [data_list]
        elif not isinstance(data_list, list):
            data_list = []
        updated = []
        with save.lock:
            for entry in data_list:
                if not isinstance(entry, dict):
                    continue
                target = _find_unit(entry.get("id"))
                if target and int(target.get("like_status", 0) or 0) != 1:
                    _spend(30005, 1)  # Eternal Ring
                    target["like_status"] = 1
                    target["like"] = UNIT_MAX_LIKE
                    updated.append(target)
            if updated:
                save.data["galleries"] = save.compute_galleries()
                save.compute_exstills()
                save.save()
        return make_response(
            cfg,
            ret={"units": updated or save.get_units_list(), "items": save.get_items_list()},
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/unit/add")
    async def api_unit_add(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        uid = int(body.get("unit_id", 1) or 1)
        u, _ = save.grant_unit(uid)
        return make_response(cfg, ret={"units": [u]}, player=save.get_player())

    # =========================================================================
    # EQUIPMENTS
    # =========================================================================

    @r.api_route("/api/player/{uuid}/equipment", methods=["GET", "POST"])
    async def api_equipments(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"equipments": save.get_equipments_list()}, player=p)

    @r.api_route("/api/player/{uuid}/equipment/exstills", methods=["GET", "POST"])
    async def api_equipment_exstills(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"equipment_exstills": save.data.get("equipment_exstills", [])}, player=p)

    @r.post("/api/player/{uuid}/equipment/exp_up")
    async def api_equipment_exp_up(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        data_list = body.get("data", [])
        if isinstance(data_list, dict):
            data_list = [data_list]
        updated = []
        with save.lock:
            for entry in data_list:
                eid = str(entry.get("id"))
                eq = save.data["equipments"].get(eid)
                if eq:
                    eq["experience"] = int(eq.get("experience", 0)) + 5000
                    eq["level"] = min(60, int(eq.get("level", 1)) + 5)
                    updated.append(eq)
            save.save()
        return make_response(
            cfg,
            ret={"equipments": updated or save.get_equipments_list(), "items": save.get_items_list()},
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/equipment/set_favorite")
    async def api_equipment_favorite(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        eqs = body.get("data", {}).get("equipments", []) if isinstance(body.get("data"), dict) else []
        updated = []
        with save.lock:
            for e in eqs:
                eid = str(e.get("equipment_id"))
                if eid in save.data["equipments"]:
                    save.data["equipments"][eid]["favorite"] = int(e.get("favorite", 0) or 0)
                    updated.append(save.data["equipments"][eid])
            save.save()
        return make_response(cfg, ret={"equipments": updated or save.get_equipments_list()}, player=save.get_player())

    @r.post("/api/player/{uuid}/equipment/{cid}/promote")
    async def api_equipment_promote(uuid: str, cid: int):
        save.ensure_uuid(uuid)
        updated = []
        with save.lock:
            eq = save.data["equipments"].get(str(cid))
            if eq:
                eq["limit_break_num"] = int(eq.get("limit_break_num", 0)) + 1
                updated.append(eq)
                save.save()
        return make_response(
            cfg,
            ret={"equipments": updated or save.get_equipments_list(), "items": save.get_items_list()},
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/equipment/{cid}/enhance_skill")
    async def api_equipment_skill(uuid: str, cid: int):
        save.ensure_uuid(uuid)
        updated = []
        with save.lock:
            eq = save.data["equipments"].get(str(cid))
            if eq:
                eq["skill_level"] = min(7, int(eq.get("skill_level", 1)) + 1)
                updated.append(eq)
                save.save()
        return make_response(
            cfg,
            ret={"equipments": updated or save.get_equipments_list(), "items": save.get_items_list()},
            player=save.get_player(),
        )

    @r.api_route("/api/player/{uuid}/get_equipment/{eid}", methods=["GET", "POST"])
    async def api_get_equipment(uuid: str, eid: int):
        save.ensure_uuid(uuid)
        eq = save.grant_equipment(eid)
        return make_response(cfg, ret={"equipments": [eq]}, player=save.get_player())

    # =========================================================================
    # PARTY & QUESTS / BATTLES
    # =========================================================================

    @r.api_route("/api/player/{uuid}/party", methods=["GET", "POST"])
    async def api_party(uuid: str, request: Request):
        save.ensure_uuid(uuid)
        if request.method == "POST":
            body = await _json_body(request)
            incoming = body.get("parties", [])
            if isinstance(incoming, list) and incoming:
                with save.lock:
                    by_num = {int(pt["number"]): dict(pt) for pt in save.data["parties"]}
                    for pt in incoming:
                        try:
                            num = int(pt.get("number", 0))
                        except (TypeError, ValueError):
                            continue
                        cur = by_num.setdefault(num, {"number": num, "name": f"Party {num}"})
                        if pt.get("name") is not None:
                            cur["name"] = str(pt["name"])
                        # Never let an update empty a party (client would crash on next Sortie);
                        # normalize_parties falls back to party 1 when no valid unit remains.
                        if "unit_list" in pt:
                            cur["unit_list"] = pt.get("unit_list")
                            cur["equipment_list"] = pt.get("equipment_list", "")
                    save.data["parties"] = save.normalize_parties(list(by_num.values()))
                    save.save()
        with save.lock:
            save.data["parties"] = save.normalize_parties(save.data["parties"])
            parties_out = [dict(pt) for pt in save.data["parties"]]
        return make_response(cfg, ret={"parties": parties_out}, player=save.get_player())

    @r.api_route("/api/player/{uuid}/quest", methods=["GET", "POST"])
    async def api_quest(uuid: str):
        p = save.ensure_uuid(uuid)
        save.skip_battle_only_stages()
        return make_response(cfg, ret={"quests": save.get_quests_list()}, player=p)

    def _not_enough(what: str):
        return make_response(cfg, ret={}, player=save.get_player(), error=f"Not enough {what}", apierr="1", code=400)

    def _chapter(cid: int) -> Dict[str, Any]:
        return next((c for c in master.get_table("master_chapters") if int(c.get("id", -1)) == int(cid)), {}) or {}

    def _pay_scout(group: Optional[Dict[str, Any]], cost_type: str) -> bool:
        """Charge a scout like the official server: cost_type 'ticket' spends detail.ticket_qty of ticket_id,
        'stone' spends detail.stone_qty Dragon Vein Stones (free first). sandbox.free_gacha skips it."""
        if cfg.get("sandbox", {}).get("free_gacha", False) or not group:
            return True
        d = group.get("detail") or {}
        with save.lock:
            stones = int(d.get("stone_qty") or 0)
            # Flyer / Recommendation scouts have no stone price: they are paid with their ticket only.
            if (str(cost_type).lower() == "ticket" or stones <= 0) and int(d.get("ticket_id") or 0):
                return save.spend_currency(int(d["ticket_id"]), int(d.get("ticket_qty") or 1))
            return stones > 0 and save.spend_currency("stone", stones)

    @r.post("/api/player/{uuid}/quest/start")
    async def api_quest_start(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        d = body.get("data", body)
        chapter_id = int(d.get("chapter_id", 1) or 1)
        sup_uuid = str(d.get("supporter_player_uuid", "") or "")
        sup_uid = int(d.get("supporter_unit_id", 0) or 0)
        party_num = int(d.get("party_num", 1) or 1)
        party = next((pt for pt in save.data["parties"] if int(pt["number"]) == party_num), None)
        unit_list = to_csv(party["unit_list"], default="0") if party else "0"
        if not cfg.get("sandbox", {}).get("free_stamina", False):
            if not save.spend_stamina(int(_chapter(chapter_id).get("stamina") or 0)):
                return _not_enough("stamina")
        with save.lock:
            k = str(chapter_id)
            if k not in save.data["quests"]:
                save.data["quests"][k] = {
                    "id": save._alloc_id(),
                    "chapter_id": chapter_id,
                    "status": 0,
                    "supporter_player_uuid": sup_uuid,
                    "supporter_unit_id": sup_uid,
                    "unit_list": unit_list,
                }
            q = save.data["quests"][k]
            q["supporter_player_uuid"] = sup_uuid
            q["supporter_unit_id"] = sup_uid
            q["unit_list"] = unit_list
            q["star4_challenge"] = int(d.get("star4_challenge", 0) or 0)
            save.save()
        # ApiResponseBattleStart: ApiResponseBattleStartData[] quest
        return make_response(cfg, ret={"quest": [save.format_battle_quest(q)]}, player=save.get_player())

    @r.post("/api/player/{uuid}/quest/finish")
    async def api_quest_finish(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        d = body.get("data", body)
        chapter_id = int(d.get("chapter_id", 1) or 1)
        win_flag = int(d.get("win_flag", 1) or 0)
        damage_flag = int(d.get("damage_flag", 0) or 0)
        dead_flag = int(d.get("dead_flag", 0) or 0)
        reward_details = {
            "normal": [],
            "rare": [],
            "anyone": [],
            "s2": [],
            "s3": [],
            "first": [],
            "first_s3": [],
            "first_s4": [],
            "lottery_ticket": [],
        }
        with save.lock:
            k = str(chapter_id)
            q = save.data["quests"].get(k)
            prev_status = int(q.get("status", 0)) if q else 0
            if q is None:
                q = {
                    "id": save._alloc_id(),
                    "chapter_id": chapter_id,
                    "status": 0,
                    "supporter_player_uuid": "",
                    "supporter_unit_id": 0,
                    "unit_list": "0",
                }
                save.data["quests"][k] = q
            if win_flag:
                # Client StageStatus: 3/4/5/6 = 1/2/3/4 stars. No damage -> 3 stars, a hit -> 2, a KO -> 1.
                stars = 3 if (not damage_flag and not dead_flag) else (2 if not dead_flag else 1)
                if stars == 3 and int(q.get("star4_challenge", 0) or 0):
                    stars = 4
                new_status = 2 + stars
                q["status"] = max(prev_status, new_status)
                # Bond: every hero who fought gains bond (sandbox.bond_per_win, default 10).
                bond_gain = int(cfg.get("sandbox", {}).get("bond_per_win", 10))
                for tok in str(q.get("unit_list", "") or "").split(","):
                    tok = tok.strip()
                    if tok.lstrip("-").isdigit() and int(tok) > 0:
                        bu = _find_unit(int(tok))
                        if bu:
                            save.add_unit_bonds(bu, bond_gain)
                save.data["galleries"] = save.compute_galleries()
                save.compute_exstills()
                # Player EXP = the stage's stamina cost (wiki: Player Rank); gold only from the stage rewards.
                save.add_player_exp(int(_chapter(chapter_id).get("stamina") or 0))

                # Populate authentic rewards from master_chapters + master_rewards
                ch = next(
                    (c for c in master.get_table("master_chapters") if int(c.get("id", -1)) == chapter_id),
                    None,
                )
                if ch:
                    all_rewards = master.get_table("master_rewards")

                    def _collect_rewards(rid: Any) -> List[Dict[str, int]]:
                        try:
                            rid_int = int(rid)
                        except (TypeError, ValueError):
                            return []
                        if rid_int <= 0:
                            return []
                        rows = []
                        for mr in all_rewards:
                            if int(mr.get("reward_id", -1)) == rid_int:
                                iid = int(mr.get("item_id", 0) or 0)
                                qty = int(mr.get("item_qty", 0) or 0)
                                if iid > 0 and qty > 0:
                                    rows.append({"item_id": iid, "qty": qty})
                                    if iid == 1:
                                        save.data["player"]["dvs"] = int(save.data["player"].get("dvs", 0)) + qty
                                    elif iid == 3:
                                        save.data["player"]["doller"] = int(save.data["player"].get("doller", 0)) + qty
                                    else:
                                        save.add_item(iid, qty)
                        return rows

                    if prev_status < 3:
                        reward_details["first"] = _collect_rewards(ch.get("first_reward_id"))
                    if prev_status < 5 and new_status >= 5:
                        reward_details["first_s3"] = _collect_rewards(ch.get("first_s3_reward_id"))
                    reward_details["normal"] = _collect_rewards(ch.get("reward_id"))
            save.save()
        return make_response(
            cfg,
            ret={
                "quest": save.format_battle_quest(q),
                "units": save.get_units_list(),
                "items": save.get_items_list(),
                "reward_details": reward_details,
                "new_units": [],
            },
            player=save.get_player(),
        )

    # =========================================================================
    # GACHA (CHARACTER & EQUIPMENT)
    # =========================================================================

    @r.api_route("/api/player/{uuid}/wgacha", methods=["GET", "POST"])
    async def api_wgacha_infos(uuid: str):
        p = save.ensure_uuid(uuid)
        infos = list(save.data.get("gacha_infos", {}).values())
        return make_response(cfg, ret={"infos": infos}, player=p)

    @r.api_route("/api/player/{uuid}/wgacha/list", methods=["GET", "POST"])
    async def api_wgacha_list(uuid: str):
        p = save.ensure_uuid(uuid)
        ret = master.get_world_gacha_housing_ret()
        save.stock_scout_tickets(ret.get("groups", []))
        return make_response(cfg, ret=ret, player=p)

    @r.post("/api/player/{uuid}/wgacha/execute")
    async def api_wgacha_execute(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        group_id = int(body.get("group_id", 1) or 1)
        detail_num = int(body.get("detail_number", 1) or 1)
        # Determine pull count from world_gacha_housing
        count = 10
        group = None
        groups = master.get_world_gacha_housing_ret().get("groups", [])
        for g in groups:
            if int(g.get("id", -1)) == group_id:
                group = g
                det = g.get("detail") or {}
                if isinstance(det, dict) and det.get("lottery_count"):
                    count = int(det["lottery_count"])
                break

        if not _pay_scout(group, str(body.get("cost_type", "stone"))):
            return _not_enough("stones or tickets")
        winning_ids = save.roll_units(count, group)
        units_out = []
        with save.lock:
            for uid in winning_ids:
                units_out.append(save.scout_grant_unit(uid))  # duplicates become memories
            save.save()

        return make_response(
            cfg,
            ret={
                "Winning_ids": winning_ids,
                "units": units_out,
                "items": save.get_items_list(),
                "gacha_infos": list(save.data.get("gacha_infos", {}).values()),
                "bonus_items": [],
                "next_detail": detail_num,
            },
            player=save.get_player(),
        )

    def _eidos_groups() -> List[Dict[str, Any]]:
        # Eidos scout (wiki: Eidos Scouting / 2025-2026 Eidoi Banners). The client ships banner art
        # Weapon_PickUP_009..018_Single (catalog.bin) for wiki Eidoi banners 9-18; each gets a 1-pull and
        # a 10-pull entry with the wiki pickups. Rates: roll_equipments.
        if not cfg.get("sandbox", {}).get("eidos_scout", True):
            return []
        eb = save.scout_tables().get("eidos", {}).get("banners", {})
        out = []
        nums = sorted((int(k) for k, v in eb.items() if k.isdigit() and v.get("pickups") and EIDOS_BANNER_ART[0] <= int(k) <= EIDOS_BANNER_ART[1]), reverse=True)
        for idx, n in enumerate(nums):
            art = f"Weapon_PickUP_{n:03d}_Single"
            for pulls, sub in ((10, 0), (1, 1)):
                out.append({"id": 9000 + n * 2 + sub, "banner": art, "scout_group": 9000 + n, "start_date": None, "end_date": None,
                            "detail": {"detail_number": 1, "next_detail_number": 0, "banner": art, "max_count": 0, "max_daily_count": 0,
                                       "lottery_count": pulls, "ticket_id": 20010, "ticket_qty": pulls, "stone_qty": 4 * pulls,
                                       "housing_id": f"Eidos_{n}", "point_item_id": None, "point_item_qty": None,
                                       "sort_id": 1000 + n, "gacha_type": "Premium", "ratio_url": ""}})
        return out

    @r.api_route("/api/player/{uuid}/equipment_gacha/list", methods=["GET", "POST"])
    async def api_equipment_gacha_list(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"groups": _eidos_groups()}, player=p)

    @r.post("/api/player/{uuid}/equipment_gacha/execute")
    async def api_equipment_gacha_execute(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        d = body.get("data") if isinstance(body.get("data"), dict) else body
        gid = int(d.get("group_id", 0) or 0)
        group = next((g for g in _eidos_groups() if int(g["id"]) == gid), None)
        count = int(((group or {}).get("detail") or {}).get("lottery_count", 10) or 10)
        if not _pay_scout(group, str(d.get("cost_type", body.get("cost_type", "stone")))):
            return _not_enough("stones or tickets")
        winning_ids = save.roll_equipments(count, group)
        with save.lock:
            eqs_out = [e for e in (save.scout_grant_equipment(eid) for eid in winning_ids) if e]  # dupes -> Ether
            save.save()
        return make_response(
            cfg,
            ret={
                "Winning_ids": winning_ids,
                "equipments": eqs_out,
                "items": save.get_items_list(),
                "bonus_items": [],
                "piece_coins": save.data["player"].get("pieceCoin", []),
                "effect_params": [],
            },
            player=save.get_player(),
        )

    # =========================================================================
    # ITEMS / SHOPS / EXCHANGE / PIECE SHOPS / PRODUCTS
    # =========================================================================

    @r.api_route("/api/player/{uuid}/item", methods=["GET", "POST"])
    async def api_items(uuid: str):
        p = save.ensure_uuid(uuid)
        save.stock_scout_tickets(master.get_world_gacha_housing_ret().get("groups", []))
        return make_response(cfg, ret={"items": save.get_items_list()}, player=p)

    @r.post("/api/player/{uuid}/item/use")
    @r.post("/api/player/{uuid}/item/use_char_exchange")
    @r.post("/api/player/{uuid}/item/use_char_select")
    async def api_item_use(uuid: str, request: Request):
        # ApiItemUse (GET_ITEM -> item/use, GET_UNIT -> item/use_char_exchange) and ApiNominationTicket
        # (item/use_char_select, data.selected). Effects come from master_items:
        #  (1,1) stamina drink: +param stamina   (1,6) recommendation letter: recruits unit <param>
        #  (2,5) secret: unlocks extra still (unit param, still param2)
        #  (1,8)/(1,9) select tickets: param3 "id_rank,..." -> the chosen unit / Eidos equipment
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        path = request.url.path
        data_list = body.get("data", [])
        if isinstance(data_list, dict):
            data_list = [data_list]
        units_out, eq_out = [], []
        with save.lock:
            for entry in data_list:
                iid = int(entry.get("item_id", 0) or 0)
                qty = min(max(1, int(entry.get("qty", 1) or 1)), _owned(iid))
                mi = master.get_row("master_items", iid) or {}
                if qty <= 0 or not mi:
                    continue
                cat = (int(mi.get("major_category", 0) or 0), int(mi.get("middle_category", 0) or 0))
                param = int(mi.get("param", 0) or 0)
                done = 0
                if path.endswith("use_char_select") or cat in ((1, 8), (1, 9)):
                    opts = [int(str(x).split("_")[0]) for x in str(mi.get("param3", "")).split(",") if str(x).split("_")[0].isdigit()]
                    sel = int(entry.get("selected", 0) or 0)
                    pick = sel if sel in opts else (opts[sel] if 0 <= sel < len(opts) else (opts[0] if opts else 0))
                    if pick:
                        for _ in range(qty):
                            if cat == (1, 9):
                                eq_out.append(save.grant_equipment(pick))
                            elif master.is_unit_available(pick):
                                units_out.append(save.scout_grant_unit(pick))
                            else:
                                break
                            done += 1
                elif cat == (1, 6) or path.endswith("use_char_exchange"):
                    if param and master.is_unit_available(param):
                        for _ in range(qty):
                            units_out.append(save.scout_grant_unit(param))  # owned already -> a memory
                            done += 1
                elif cat == (1, 1):
                    p = save.data["player"]
                    p["stamina"] = int(p.get("stamina", 0)) + param * qty
                    done = qty
                elif cat == (2, 5):
                    for _ in range(qty):
                        if save.unlock_still_from_item(iid):
                            done += 1
                            break
                if done:
                    _spend(iid, done)
            save.save()
        return make_response(
            cfg,
            ret={"items": save.get_items_list(), "units": units_out, "equipments": eq_out},
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/item/add")
    @r.post("/api/player/{uuid}/item_fillup")
    async def api_item_add(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        iid = int(body.get("item_id", 20000) or 20000)
        qty = int(body.get("qty", 100) or 100)
        save.add_item(iid, qty)
        return make_response(cfg, ret={"items": save.get_items_list()}, player=save.get_player())

    @r.api_route("/api/player/{uuid}/product", methods=["GET", "POST"])
    async def api_product(uuid: str):
        # ShopScene.ConnectProductShopListComplete: every id in `products` is looked up with
        # MasterDataManager.GetShopProductData and every id in `shops` with GetShopData; only those
        # are shown. One-time offers (after_purchase_id) give way to their follow-up once bought.
        p = save.ensure_uuid(uuid)
        bought = {int(x.get("id", 0)) for x in save.data.get("purchase_log", []) if x.get("table") == "master_products"}
        rows = [r for r in master.get_table("master_products") if int(r.get("open", 1) or 0)]
        follow = {int(r.get("after_purchase_id") or 0): int(r["id"]) for r in rows if int(r.get("after_purchase_id") or 0)}
        products = []
        hide_no_art = bool(cfg.get("sandbox", {}).get("hide_packs_without_art", True))
        for r in rows:
            pid = int(r["id"])
            if pid in bought and int(r.get("after_purchase_id") or 0):
                continue  # replaced by its follow-up
            if pid in follow and follow[pid] not in bought:
                continue  # follow-up of an offer not yet bought
            if hide_no_art and not master.catalog_has_image(r.get("image_file") or ""):
                continue  # the client has no picture for this pack: it would show as a blank tile
            products.append(pid)
        shops = [int(r["id"]) for r in master.get_table("master_shops") if int(r.get("open", 1) or 0)
                 and (not hide_no_art or master.catalog_has_image(r.get("image_file") or ""))]
        return make_response(cfg, ret={"products": products, "subscription_info": [], "shops": shops}, player=p)

    @r.post("/api/player/{uuid}/shop/buy")
    async def api_shop_buy(uuid: str, request: Request):
        # ApiShopPurchase {shop_id}: in-game-currency shop (skins etc.), paid in stones/gold like the official one.
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        d = body.get("data") if isinstance(body.get("data"), dict) else body
        sid = int(d.get("shop_id", 0) or 0)
        row = master.get_row("master_shops", sid) if sid else None
        if row:
            # CurrencyType: 100 DVSwithFreeDVS, 101 DVS (paid only), 102 Doller
            cur = {100: "stone", 101: "paid", 102: "doller"}.get(int(row.get("currency_type") or 100), "stone")
            with save.lock:
                if not save.spend_currency(cur, int(row.get("price") or 0)):
                    return _not_enough("currency")
            save.grant_product(sid, table="master_shops")
        return make_response(cfg, ret={"items": save.get_items_list()}, player=save.get_player())

    # =========================================================================
    # FREE PURCHASES (every real-money path succeeds instantly and grants the product)
    # Client flows, from the decompiled ShopPurchaseHandler / PaymentConnectManager / WebviewObject:
    #  - Komoju / e-SCOTT (webview): POST api/player/{uuid}/purchases/{service}/start {product_id}
    #      -> ApiResponse2.ret.next_url, opened in the Vuplex web view. The web view reports success when
    #      the page posts JSON {"type":"paymentSuccess","message":"true"} (or navigates to habbitlauncher://complete/).
    #  - BitCash: same URL, service "bitcash"; success when ret.status == "completed".
    #  - GMO card / PayPal / UnionPay / Amazon Pay go to the payment host (appspot, redirected here):
    #      ott, payment/card/list, payment/card/[3d2/]exec/{seq,number}, payment/paypal/exec,
    #      payment/unionpay/exec, web/amazonpay/session.
    # =========================================================================

    def _pay_page_url(product_id: Any) -> str:
        return f"{_base()}/local_pay/complete?product_id={product_id}"

    def _free_purchase(product_id: Any) -> Dict[str, Any]:
        try:
            pid = int(str(product_id).strip() or 0)
        except ValueError:
            pid = 0
        return save.grant_product(pid) if pid else {"ok": False, "product_id": 0, "granted": []}

    @r.api_route("/api/player/{uuid}/purchases/{service}/start", methods=["GET", "POST"])
    async def api_purchase_start(uuid: str, service: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        res = _free_purchase(body.get("product_id", 0))
        return make_response(
            cfg,
            ret={
                "next_url": _pay_page_url(res["product_id"]),
                "product_id": str(res["product_id"]),
                "amount": "0",
                "status": "completed",
                "error": "",
            },
            player=save.get_player(),
        )

    @r.api_route("/local_pay/complete", methods=["GET", "POST"])
    async def local_pay_complete(request: Request):
        name = ""
        try:
            pid = int(request.query_params.get("product_id", "0") or 0)
            prod = next((x for x in master.get_table("master_products") if int(x.get("id", -1)) == pid), None)
            name = (prod or {}).get("receipt_product_name") or (prod or {}).get("name") or ""
        except ValueError:
            pass
        return HTMLResponse(PAY_COMPLETE_PAGE.replace("{{NAME}}", name.replace("<", "&lt;")))

    @r.api_route("/ott", methods=["GET", "POST"])
    async def pay_ott():
        return make_response(cfg, ret={"ott": "local-ott"}, player=save.get_player())

    @r.api_route("/payment/card/list", methods=["GET", "POST"])
    async def pay_card_list():
        # One saved "card" so the card screen can go straight to purchase without typing anything.
        return make_response(cfg, ret={"cards": [{
            "cardSeq": "0", "defaultFlag": "1", "cardName": "LOCAL FREE", "cardNo": "************0000",
            "expire": "9912", "holderName": "LOCALANADOS", "deleteFlag": "0",
        }], "next_token": ""}, player=save.get_player())

    @r.api_route("/payment/card/remove", methods=["GET", "POST"])
    async def pay_card_remove():
        return make_response(cfg, ret={"cards": [], "next_token": ""}, player=save.get_player())

    @r.api_route("/payment/card/exec/{kind}", methods=["GET", "POST"])
    @r.api_route("/payment/card/3d2/exec/{kind}", methods=["GET", "POST"])
    async def pay_card_exec(kind: str, request: Request):
        body = await _json_body(request)
        res = _free_purchase(body.get("product_id", 0))
        url = _pay_page_url(res["product_id"])
        return make_response(cfg, ret={
            "status": "completed", "error": "", "product_id": str(res["product_id"]),
            "next_url": url, "nextUrl": url, "redirect_url": url, "start_url": url,
        }, player=save.get_player())

    @r.api_route("/payment/card/3d2/begin", methods=["GET", "POST"])
    async def pay_3d2_begin():
        # ShopScene opens <payment host>/payment/card/3d2/begin?redirect=<ApiResponseGMO3d2.ret.redirect_url>
        return HTMLResponse(PAY_COMPLETE_PAGE.replace("{{NAME}}", ""))

    @r.api_route("/payment/paypal/exec", methods=["GET", "POST"])
    async def pay_paypal(request: Request):
        body = await _json_body(request)
        res = _free_purchase(body.get("product_id", 0))
        # client opens nextUrl + "?shop_id=" + shopId + "&access_id=" + accessId
        return make_response(cfg, ret={
            "nextUrl": f"{_base()}/local_pay/complete/{res['product_id']}",
            "shopId": "local", "accessId": "local",
        }, player=save.get_player())

    @r.api_route("/local_pay/complete/{product_id}", methods=["GET", "POST"])
    async def local_pay_complete_path(product_id: str, request: Request):
        return HTMLResponse(PAY_COMPLETE_PAGE.replace("{{NAME}}", ""))

    @r.api_route("/payment/unionpay/exec", methods=["GET", "POST"])
    async def pay_unionpay(request: Request):
        body = await _json_body(request)
        res = _free_purchase(body.get("product_id", 0))
        return make_response(cfg, ret={"start_url": _pay_page_url(res["product_id"]), "access_id": "local", "token": "local"}, player=save.get_player())

    @r.api_route("/web/amazonpay/session", methods=["GET", "POST"])
    async def pay_amazon(request: Request):
        body = await _json_body(request)
        res = _free_purchase(body.get("product_id", 0))
        return make_response(cfg, ret={"session": f"local-{res['product_id']}"}, player=save.get_player())

    @r.api_route("/web/amazonpay/{rest:path}", methods=["GET", "POST"])
    async def pay_amazon_pages(rest: str):
        return HTMLResponse(PAY_COMPLETE_PAGE.replace("{{NAME}}", ""))

    @r.api_route("/api/player/{uuid}/exchange", methods=["GET", "POST"])
    async def api_exchange_info(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"item_exchanges": list(save.data.get("exchanges", {}).values())}, player=p)

    @r.post("/api/player/{uuid}/exchange/do")
    async def api_exchange_do(uuid: str, request: Request):
        save.ensure_uuid(uuid)
        return make_response(
            cfg,
            ret={
                "pieceCoins": save.data["player"].get("pieceCoin", []),
                "items": save.get_items_list(),
                "units": {"units": [], "items": []},
                "equipments": {"equipments": [], "pieceCoins": []},
                "receivedItems": [],
            },
            player=save.get_player(),
        )

    @r.api_route("/api/player/{uuid}/piece_shops", methods=["GET", "POST"])
    async def api_piece_shops(uuid: str):
        # ApiResponsePieceShopData {id, remain}: every open Ether-exchange line with its remaining count.
        p = save.ensure_uuid(uuid)
        bought = save.data.get("piece_shop_counts", {})
        out = []
        for r in master.get_table("master_piece_shops"):
            if not int(r.get("open", 1) or 0):
                continue
            mx = int(r.get("max_count", 0) or 0)
            out.append({"id": int(r["id"]), "remain": max(0, mx - int(bought.get(str(r["id"]), 0))) if mx > 0 else 9999})
        return make_response(cfg, ret={"piece_shops": out}, player=p)

    def _piece_coins() -> List[Dict[str, int]]:
        coins = save.data["player"].setdefault("pieceCoin", [])
        have = {int(c.get("rarity", 0)) for c in coins}
        for r in range(1, 7):
            if r not in have:
                coins.append({"rarity": r, "current_amount": 0})
        coins.sort(key=lambda c: int(c["rarity"]))
        return coins

    @r.post("/api/player/{uuid}/piece_shops/buy")
    async def api_piece_shops_buy(uuid: str, request: Request):
        # ApiExchangeCoin {master_piece_shop_id, count}: pay `price` Ether of the line's rarity per
        # count (never below 0: purchases are free here) and receive the line's items.
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        d = body.get("data") if isinstance(body.get("data"), dict) else body
        sid = int(d.get("master_piece_shop_id", 0) or 0)
        count = max(1, int(d.get("count", 1) or 1))
        row = next((r for r in master.get_table("master_piece_shops") if int(r.get("id", -1)) == sid), None)
        received, new_units, new_eqs = [], [], []
        if row:
            with save.lock:
                mx = int(row.get("max_count", 0) or 0)
                counts = save.data.setdefault("piece_shop_counts", {})
                if mx > 0:
                    count = max(0, min(count, mx - int(counts.get(str(sid), 0))))
                counts[str(sid)] = int(counts.get(str(sid), 0)) + count
                for c in _piece_coins():
                    if int(c["rarity"]) == int(row.get("rarity", 0) or 0):
                        c["current_amount"] = max(0, int(c.get("current_amount", 0)) - int(row.get("price", 0) or 0) * count)
            for it in row.get("items") or []:
                iid, amt = int(it.get("item_id", 0) or 0), int(it.get("amount", 1) or 1) * count
                if not iid or not count:
                    continue
                kind = int(it.get("item_type", 1) or 1)
                if kind == 2 and master.is_unit_available(iid):
                    for _ in range(amt):
                        u, _new = save.grant_unit(iid)
                        new_units.append(u)
                elif kind == 3:
                    for _ in range(amt):
                        new_eqs.append(save.grant_equipment(iid))
                else:
                    save.grant_reward(iid, amt)
                received.append({"item_id": iid, "qty": amt})
            save.save()
        return make_response(
            cfg,
            ret={
                "pieceCoins": _piece_coins(),
                "items": save.get_items_list(),
                "units": {"units": new_units, "items": save.get_items_list()},
                "equipments": {"equipments": new_eqs, "pieceCoins": _piece_coins()},
                "receivedItems": received,
            },
            player=save.get_player(),
        )

    @r.post("/api/player/{uuid}/piece_shops/exchange")
    async def api_piece_shops_exchange(uuid: str, request: Request):
        # ApiExchangeMemory {memory_id, count}: turn spare memories into Ether of the memory's rarity.
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        d = body.get("data") if isinstance(body.get("data"), dict) else body
        iid = int(d.get("memory_id", 0) or 0)
        with save.lock:
            count = min(max(0, int(d.get("count", 0) or 0)), _owned(iid))
            if count:
                _spend(iid, count)
                # Wiki (Ether Exchange Shop): a memory of a 6-star hero gives 10 Gold Ether, 5-star 10 Silver,
                # 4-star 10 Bronze, 3-star 5 Bronze, 1-2-star 1 Bronze.
                mi = master.get_row("master_items", iid) or {}
                coin, per = save.ether_for_dupe(save._unit_rarity(int(mi.get("param", 0) or 0)) if mi.get("param") else 3)
                _piece_coins()
                save.add_piece_coins(coin, per * count)
            save.save()
        return make_response(cfg, ret={"pieceCoins": _piece_coins(), "items": save.get_items_list()}, player=save.get_player())

    # =========================================================================
    # MAIL / FRIENDS / SUPPORTERS / GALLERY
    # =========================================================================

    @r.api_route("/api/player/{uuid}/mail/list", methods=["GET", "POST"])
    async def api_mail_list(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"mails": save.data.get("mails", [])}, player=p)

    @r.post("/api/player/{uuid}/mail/recieve")
    @r.post("/api/player/{uuid}/mail/receive")
    async def api_mail_receive(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        d = body.get("data") if isinstance(body.get("data"), dict) else body
        ids = set(int(x) for x in d.get("ids", []) or [])
        got = []
        for m in list(save.data.get("mails", [])):
            if (not ids or int(m["id"]) in ids) and not m.get("received_date"):
                m["received_date"] = now_iso()
                for att in m.get("items", []) or []:
                    # Attachments may be currency, units or equipment as well as items.
                    save.grant_reward(int(att["item_id"]), int(att.get("qty", 1) or 1))
                    got.append({"id": int(att.get("id", 0) or 0), "item_id": int(att["item_id"]),
                                "qty": int(att.get("qty", 1) or 1), "expiring": att.get("expiring") or ""})
        save.save()
        # ApiResponseMailReceive.items = the attachments just received.
        return make_response(cfg, ret={"items": got}, player=save.get_player())

    @r.post("/api/player/{uuid}/mail/delete")
    async def api_mail_delete(uuid: str, request: Request):
        body = await _json_body(request)
        save.ensure_uuid(uuid)
        d = body.get("data") if isinstance(body.get("data"), dict) else body
        ids = set(int(x) for x in d.get("ids", []) or [])
        with save.lock:
            save.data["mails"] = [m for m in save.data.get("mails", []) if int(m["id"]) not in ids]
            save.save()
        return make_response(cfg, ret={"mails": save.data["mails"]}, player=save.get_player())

    @r.api_route("/api/player/{uuid}/friend", methods=["GET", "POST"])
    async def api_friend_list(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"friends": save.data.get("friends", [])}, player=p)

    @r.post("/api/player/{uuid}/friend/find")
    async def api_friend_find(uuid: str, request: Request):
        # ApiFriendSearch {target_uuid}: friends whose uuid matches (all of them when blank).
        body = await _json_body(request)
        p = save.ensure_uuid(uuid)
        d = body.get("data") if isinstance(body.get("data"), dict) else body
        t = str(d.get("target_uuid", "") or "").strip()
        fr = save.data.get("friends", [])
        return make_response(cfg, ret={"friends": [f for f in fr if not t or f.get("friend_uuid") == t]}, player=p)

    @r.post("/api/player/{uuid}/friend/update_status")
    async def api_friend_update(uuid: str, request: Request):
        # ApiFriendUpdate {others:[{uuid, status}]}: 1 follow, 0 remove, 2 block.
        body = await _json_body(request)
        p = save.ensure_uuid(uuid)
        d = body.get("data") if isinstance(body.get("data"), dict) else body
        with save.lock:
            fr = save.data.setdefault("friends", [])
            for o in d.get("others", []) or []:
                fu, st = str(o.get("uuid", "") or ""), int(o.get("status", 0) or 0)
                if not fu:
                    continue
                cur = next((f for f in fr if f.get("friend_uuid") == fu), None)
                if st == 0:
                    if cur:
                        fr.remove(cur)
                elif cur:
                    cur["status_to_another"] = st
                else:
                    fr.append({"friend_uuid": fu, "status_to_another": st, "status_from_another": 0,
                               "last_support_time": "0001-01-01T00:00:00", "player": {"uuid": fu, "name": ""}})
            save.save()
        return make_response(cfg, ret={"friends": save.data.get("friends", [])}, player=p)

    @r.api_route("/api/player/{uuid}/supporter/recommendation", methods=["GET", "POST"])
    async def api_supporter_recommendation(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"recommended_players": []}, player=p)

    @r.api_route("/api/player/{uuid}/gallery", methods=["GET", "POST"])
    async def api_gallery(uuid: str):
        p = save.ensure_uuid(uuid)
        return make_response(cfg, ret={"galleries": save.compute_galleries()}, player=p)

    return r
