"""
Fetch and cache official AnaDosR masterdata bundles locally for LocalAnaDos.
"""
import json
import os
import urllib.request
import urllib.error

BASE = "https://api.anothereidos-r.net"
OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "master")

ALL_KEYS = [
    "master_game_modes", "master_events", "master_event_stages", "master_exchange_items",
    "master_announcements", "master_home_banners", "master_products", "master_shops",
    "master_piece_shops", "master_product_recommends", "master_shop_recommends",
    "master_login_bonuses", "master_login_rewards_packs", "master_unit_limit_breaks",
    "master_skill_level_up", "master_skill_paramaters", "master_units", "master_unit_exps",
    "master_unit_promotions", "master_unit_arts", "master_items", "master_world_gacha_housings",
    "master_reaction", "master_still", "master_likability", "master_galleries",
    "master_equipments", "master_equipment_exps", "master_equipment_parameters",
    "master_equipment_skills", "master_equipment_skill_level_ups",
    "master_equipment_gacha_housings", "master_piece_shop_group_list", "master_battle_se",
    "master_acquisition_route", "master_story_categories", "master_stories",
    "master_story_fields", "master_chapters", "master_rewards",
]


def post(path: str, payload):
    url = f"{BASE}/{path.lstrip('/')}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "UnityPlayer/6000.3.6f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "X-Unity-Version": "6000.3.6f1",
    }
    r = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(r, timeout=30) as resp:
        return resp.status, resp.read().decode("utf-8", "ignore")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    candidates = [
        ("ints_0_15", {"groups": list(range(0, 16))}),
        ("upper_enum", {"groups": ["ANNOUNCE", "STORY_MASTER", "EVENT", "UNIT_MASTER", "INTERACT_MASTER", "EQUIPMENT_MASTER", "PRODUCT", "SHOP_RECOMMEND", "GACHA_MASTER", "EUIPMENT_GACHA_MASTER", "ITEM_MASTER", "LOGIN_BONUS"]}),
        ("short_names", {"groups": ["announce", "story", "event", "unit", "interact", "equipment", "product", "shop_recommend", "gacha", "equipment_gacha", "item", "login_bonus"]}),
        ("table_keys", {"groups": ALL_KEYS}),
    ]
    for label, payload in candidates:
        try:
            code, body = post("master/bundle", payload)
            parsed = json.loads(body)
            ret = parsed.get("ret")
            keys = list(ret.keys()) if isinstance(ret, dict) else ret
            print(f"[{label}] HTTP {code}, len={len(body)}, ret_type={type(ret).__name__}, keys={str(keys)[:200]}")
            if isinstance(ret, dict) and len(ret) > 0:
                out_path = os.path.join(OUT_DIR, "master_bundle.json")
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(parsed, f, ensure_ascii=False)
                print(f"SUCCESS! Saved {len(ret)} master tables ({len(body):,} bytes) -> {out_path}")
                return
        except Exception as e:
            print(f"[{label}] ERR: {e}")


if __name__ == "__main__":
    main()
