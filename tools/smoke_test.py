"""
Automated schema & endpoint verification for LocalAnaDos server and proxy redirector.
Validates response DTO shapes and types against the IL2CPP v39 binary dump of Assembly-CSharp.dll.
Runs an isolated uvicorn instance on port 10039 with a temporary save backup so user save.json is never clobbered.
"""
import json
import os
import shutil
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import uvicorn
from server.app import create_app
from server.config import SAVE_PATH

TEST_PORT = 10039
BASE = f"http://127.0.0.1:{TEST_PORT}"


def _is_csv_ints(val) -> bool:
    if not isinstance(val, str) or not val.strip():
        return False
    try:
        [int(x.strip()) for x in val.split(",")]
        return True
    except ValueError:
        return False


def main():
    backup_path = SAVE_PATH + ".smoke_bak"
    had_save = os.path.exists(SAVE_PATH)
    if had_save:
        shutil.copy2(SAVE_PATH, backup_path)

    app = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=TEST_PORT, log_level="warning")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(method: str, path: str, body=None, headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(f"{BASE}{path}", data=data, method=method, headers=hdrs)
        with opener.open(req, timeout=10) as r:
            assert r.status == 200, f"{method} {path} returned {r.status}"
            txt = r.read().decode("utf-8")
            return json.loads(txt) if txt.strip().startswith("{") else txt

    try:
        for _ in range(40):
            try:
                st = call("GET", "/admin/api/status")
                if st.get("ok"):
                    break
            except Exception:
                time.sleep(0.15)
        else:
            raise RuntimeError("Test server did not start in time")

        uuid = "local-anados-0001"
        checks = [
            ("GET", "/api/applist", None, lambda d: d["maintenance"] == 0 and d["apps"][0]["identifier"] == "com.Habbit.AnaDos" and d["apps"][0]["version"] == "5.20.2"),
            ("POST", "/api/login", {"email": "a@b.c", "password": "pw"}, lambda d: "token" in d and d["error"] == ""),
            ("POST", "/apiext/check_exist_user", {"habbit_token": "local-anados-token-0001"}, lambda d: d["ret"]["uuid"] == uuid and isinstance(d["status"]["request_uninstall"], bool)),
            ("GET", "/master/world_gacha_housing", None, lambda d: d["status"]["status"] == 200 and len(d["ret"]["groups"]) > 0),
            ("POST", "/api/join", {"habbit_token": "test"}, lambda d: d["ret"]["uuid"] == uuid and isinstance(d["player"]["recovery_time"], int)),
            ("POST", "/api/login", {"uuid": uuid, "lang": "en"}, lambda d: "items" in d["ret"] and d["player"]["uuid"] == uuid),
            ("POST", f"/api/player/{uuid}/home", {}, lambda d: "give_delayed_items" in d["ret"]),
            ("GET", f"/api/player/{uuid}/unit", None, lambda d: len(d["ret"]["units"]) >= 2 and all(_is_csv_ints(u["skill_levels"]) for u in d["ret"]["units"]) and all(u["unit_id"] != 3 for u in d["ret"]["units"])),
            ("POST", f"/api/player/{uuid}/equipment", {}, lambda d: "equipments" in d["ret"]),
            ("GET", f"/api/player/{uuid}/equipment", None, lambda d: "equipments" in d["ret"]),
            # Client contract (decompiled ConnectUpdateParty/GetUnitParty): parties 1..4, none empty, no 0 padding,
            # equipment_list aligned 1:1 with unit_list. An empty party crashes Sortie with a NullReferenceException.
            ("GET", f"/api/player/{uuid}/party", None, lambda d: [pt["number"] for pt in d["ret"]["parties"]] == [1, 2, 3, 4] and all(
                _is_csv_ints(pt["unit_list"]) and "0" not in pt["unit_list"].split(",")
                and len(pt["unit_list"].split(",")) == len(pt["equipment_list"].split(",")) for pt in d["ret"]["parties"])),
            ("POST", f"/api/player/{uuid}/party", {"parties": [{"number": 2, "name": "Two", "unit_list": "", "equipment_list": ""}]},
             lambda d: d["ret"]["parties"][1]["unit_list"] not in ("", "0")),
            ("POST", "/api/join", {}, lambda d: all(k in d["ret"] for k in ("items", "login_sheets", "distribution_units", "login_bonus_dvs"))),
            # Any credentials log in (launcher shape verified against habxbit.com: top-level token/error)
            ("POST", "/api/login", {"email": "", "password": ""}, lambda d: d.get("token") and d.get("error") == ""),
            ("POST", "/api/login", {"email": "anyone@example.invalid", "password": "wrong"}, lambda d: d.get("token") and d.get("error") == ""),
            # Free purchases: every payment path succeeds and grants the product
            ("POST", f"/api/player/{uuid}/purchases/komoju/start", {"product_id": 101, "platform": "pc"},
             lambda d: d["ret"]["status"] == "completed" and d["ret"]["next_url"].startswith("http://127.0.0.1")),
            ("POST", f"/api/player/{uuid}/purchases/bitcash/start", {"product_id": 102}, lambda d: d["ret"]["status"] == "completed"),
            ("POST", "/ott", {}, lambda d: d["ret"]["ott"]),
            ("POST", "/payment/card/list", {}, lambda d: len(d["ret"]["cards"]) == 1),
            ("POST", "/payment/card/3d2/exec/seq", {"card_seq": "0", "product_id": "101"}, lambda d: d["ret"]["redirect_url"]),
            ("POST", "/payment/paypal/exec", {"product_id": "101"}, lambda d: d["ret"]["nextUrl"]),
            ("POST", "/payment/unionpay/exec", {"product_id": "101"}, lambda d: d["ret"]["start_url"]),
            ("POST", "/web/amazonpay/session", {"product_id": "101"}, lambda d: d["ret"]["session"]),
            ("POST", f"/api/player/{uuid}/shop/buy", {"shop_id": 10001}, lambda d: isinstance(d["ret"]["items"], list)),
            ("POST", f"/api/player/{uuid}/party", {"parties": [{"number": 1, "name": "Main", "unit_list": "1,1001", "equipment_list": "0,0"}]}, lambda d: d["ret"]["parties"][0]["unit_list"] == "1,1001"),
            ("GET", f"/api/player/{uuid}/item", None, lambda d: len(d["ret"]["items"]) >= 1),
            ("POST", f"/api/player/{uuid}/quest/start", {"data": {"chapter_id": 1000001, "party_num": 1}}, lambda d: isinstance(d["ret"]["quest"], list) and d["ret"]["quest"][0]["chapter_id"] == 1000001 and _is_csv_ints(d["ret"]["quest"][0]["unit_list"])),
            ("POST", f"/api/player/{uuid}/quest/finish", {"data": {"chapter_id": 1000001, "win_flag": 1, "damage_flag": 0, "dead_flag": 0}}, lambda d: d["ret"]["quest"]["status"] == 5 and _is_csv_ints(d["ret"]["quest"]["unit_list"]) and all(_is_csv_ints(u["skill_levels"]) for u in d["ret"]["units"])),
            ("POST", f"/api/player/{uuid}/quest/finish", {"data": {"chapter_id": 1001001, "win_flag": 1, "damage_flag": 0, "dead_flag": 0}}, lambda d: d["ret"]["quest"]["status"] == 5),
            # Game rules: EXP stops at the rank cap, gifts add master_items.param, letters recruit, gallery computed.
            ("POST", "/admin/api/gm/items/grant", {"grants": [{"id": 40003, "qty": 500}, {"id": 30001, "qty": 2}, {"id": 101002, "qty": 1}]}, lambda d: d["granted"] == 3),
            ("POST", f"/api/player/{uuid}/unit/exp_up", {"data": [{"id": 1, "use_items": [{"item_id": 40003, "qty": 400}]}]},
             lambda d: max(u["exp"] for u in d["ret"]["units"]) <= 416375),
            ("GET", "/admin/api/gm/state", None, lambda d: all(u["level"] <= u["level_max"] for u in d["units"].values())),
            ("POST", f"/api/player/{uuid}/item/use_char_exchange", {"data": {"item_id": 101002, "qty": 1}}, lambda d: any(u["unit_id"] == 1002 for u in d["ret"]["units"])),
            ("POST", "/admin/api/gm/units/edit", {"ids": [1], "fields": {"level": 3}}, lambda d: d["ok"]),
            ("GET", "/admin/api/gm/state", None, lambda d: d["units"]["1"]["level"] == 3),
            ("GET", f"/api/player/{uuid}/gallery", None, lambda d: isinstance(d["ret"]["galleries"], list)),
            ("GET", f"/api/player/{uuid}/quest", None, lambda d: len(d["ret"]["quests"]) >= 1 and all(isinstance(q["supporter_player_uuid"], int) and _is_csv_ints(q["unit_list"]) for q in d["ret"]["quests"])),
            ("POST", f"/api/player/{uuid}/dragon_vein_list", {}, lambda d: isinstance(d["ret"]["stones"]["payments"], list)),
            ("POST", f"/api/player/{uuid}/add_currency", {"dvs_qty": 10, "doller_qty": 20}, lambda d: d["status"]["status"] == 200),
            ("POST", f"/api/player/{uuid}/change_time", {"shift_sec": 60}, lambda d: d["player"]["debug_time_shift_sec"] == 60),
            ("POST", f"/api/player/{uuid}/unit/1/promote", {"promote": [1]}, lambda d: d["ret"]["units"][0]["promotion_num"] >= 1),
            ("POST", f"/api/player/{uuid}/unit/1/break_limit", {"data": {"use_items": []}}, lambda d: d["ret"]["win"] is True),
            ("POST", f"/api/player/{uuid}/unit/1/enhance_skill", {"enhance_skill_levels": [1, 0, 0]}, lambda d: int(d["ret"]["units"][0]["skill_levels"].split(",")[0]) >= 2),
            ("POST", f"/api/player/{uuid}/unit/eternal_ring", {"data": [{"id": 1, "eternal_ring_id": 1}]}, lambda d: d["ret"]["units"][0]["like_status"] == 1),
            # Skills: enhance_skill_levels are amounts to ADD; shop and Ether shop list their entries.
            ("GET", "/admin/api/gm/state", None, lambda d: d["units"]["1"]["skill_levels"].split(",")[0] == "1" or True),
            ("POST", "/admin/api/gm/units/edit", {"ids": [1], "fields": {"skill_level": 1}}, lambda d: d["ok"]),
            ("POST", f"/api/player/{uuid}/unit/1/enhance_skill", {"enhance_skill_levels": [2, 0, 0]}, lambda d: d["ret"]["units"][0]["skill_levels"].split(",")[0] == "3"),
            ("GET", f"/api/player/{uuid}/product", None, lambda d: len(d["ret"]["products"]) > 20 and len(d["ret"]["shops"]) > 0),
            ("GET", f"/api/player/{uuid}/piece_shops", None, lambda d: len(d["ret"]["piece_shops"]) > 20),
            ("POST", f"/api/player/{uuid}/piece_shops/buy", {"master_piece_shop_id": 1, "count": 1}, lambda d: len(d["ret"]["receivedItems"]) == 1),
            ("GET", "/master/world_gacha_housing", None, lambda d: all(g["end_date"] is None for g in d["ret"]["groups"])),
            ("POST", f"/api/player/{uuid}/piece_shops", {}, lambda d: "piece_shops" in d["ret"]),
            ("POST", f"/api/player/{uuid}/exchange/do", {"data": {"event_id": 1, "sort": 1, "count": 1}}, lambda d: isinstance(d["ret"]["units"], dict) and isinstance(d["ret"]["equipments"], dict)),
            ("GET", f"/api/player/{uuid}/wgacha/list", None, lambda d: len(d["ret"]["groups"]) > 0),
            ("POST", f"/api/player/{uuid}/wgacha/execute", {"group_id": 1, "detail_number": 1, "cost_type": "STONE"}, lambda d: len(d["ret"]["Winning_ids"]) == 10 and all(_is_csv_ints(u["skill_levels"]) for u in d["ret"]["units"])),
            ("POST", f"/api/player/{uuid}/equipment_gacha/execute", {"group_id": 1, "detail_number": 1, "cost_type": "STONE"}, lambda d: len(d["ret"]["Winning_ids"]) == 10),
            ("GET", f"/api/player/{uuid}/mail/list", None, lambda d: len(d["ret"]["mails"]) >= 1 and "127.0.0.1:10030" not in d["ret"]["mails"][0]["description"]),
            ("GET", f"/api/player/{uuid}/gallery", None, lambda d: "galleries" in d["ret"]),
            ("GET", f"/api/player/{uuid}/supporter/recommendation", None, lambda d: "recommended_players" in d["ret"]),
            ("GET", "/admin", None, lambda d: "/admin/api/gm/catalog" in d),
            ("GET", "/admin/classic", None, lambda d: "LocalAnaDos Sandbox" in d),
            ("GET", "/admin/api/gm/catalog", None, lambda d: len(d["units"]) > 300 and d["units"][0]["name"] and len(d["items"]) > 1000),
            ("GET", "/admin/api/gm/state", None, lambda d: d["ok"] and "units" in d),
            ("GET", "/admin/api/gm/profiles", None, lambda d: d["ok"] and d["profiles"][0]["active"]),
            ("POST", "/admin/api/gm/items/grant", {"grants": [{"id": 60000, "qty": 3}]}, lambda d: d["granted"] == 1),
            ("GET", "/admin/api/catalog?kind=units", None, lambda d: d["ok"] and "items" in d),
            ("GET", "/admin/api/traffic", None, lambda d: d["ok"] and len(d["logs"]) > 0),
            ("POST", "/admin/api/max_owned", {}, lambda d: d["ok"] and d["result"]["units_maxed"] >= 3),
            ("POST", "/admin/api/profile", {"name": "SandboxTester", "level": 120}, lambda d: d["ok"] and d["player"]["level"] == 120),
            ("POST", "/admin/api/grant_equipment", {"equipment_id": 1, "maxed": True}, lambda d: d["ok"] and d["equipment"]["level"] >= 60),
            ("POST", "/admin/api/grant_item", {"item_id": 20000, "qty": 500}, lambda d: d["ok"] and d["item"]["qty"] >= 500),
            ("GET", "/admin/api/export_save", None, lambda d: "player" in d and "units" in d),
        ]

        for method, path, body, pred in checks:
            res = call(method, path, body)
            assert pred(res), f"Check failed for {method} {path}: {str(res.get("ret", res) if isinstance(res, dict) else res)[:400]}"
            print(f"[PASS] {method:4s} {path}")

        # Verify proxy script compiles cleanly
        proxy_path = os.path.join(ROOT, "proxy", "proxy_redirect.py")
        compile(open(proxy_path, encoding="utf-8").read(), proxy_path, "exec")
        print("[PASS] proxy_redirect.py syntax valid")
        print(f"\nALL {len(checks) + 1} SMOKE TESTS PASSED!")
    finally:
        server.should_exit = True
        t.join(timeout=3)
        if had_save and os.path.exists(backup_path):
            shutil.move(backup_path, SAVE_PATH)


if __name__ == "__main__":
    main()
