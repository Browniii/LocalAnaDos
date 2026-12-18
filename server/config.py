"""Configuration loader and saver for LocalAnaDos."""
import json
import os
from typing import Any, Dict

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT_DIR, "config.json")
DATA_DIR = os.path.join(ROOT_DIR, "data")
MASTER_DIR = os.path.join(DATA_DIR, "master")
SAVE_PATH = os.path.join(DATA_DIR, "save.json")
LOG_DIR = os.path.join(ROOT_DIR, "logs")

DEFAULT_CONFIG: Dict[str, Any] = {
    "host": "127.0.0.1",
    "port": 10035,
    "app_version": "5.20.2",
    "addressables_target": "addressable_01",
    "addressables_version": "2",
    "upstream_master_base": "https://api.anothereidos-r.net",
    # Used to read the client's Addressables catalog so the server never hands out
    # unit ranks whose art keys (FULL_/SSP_/BSP_<unit>_<rank>) do not exist client-side.
    "game_dir": r"D:\Games\AnaDos",
    "addressables_cache_dir": os.path.join(
        os.environ.get("USERPROFILE", ""), "AppData", "LocalLow", "Habbit", "AnaDosR", "com.unity.addressables"
    ),
    "sandbox": {
        "auto_open_admin_ui": True,
        "unlock_all_on_master_load": False,
        # Normal game rules (no sandbox buffs): scouts/shop charge, stamina is spent and regenerates.
        "free_gacha": False,
        "free_stamina": False,
        "ssr_rate_boost": 0,
        "scout_ticket_stock": 0,
        "starter_dvs": 0,
        "starter_dvs_payment": 0,
        "starter_doller": 0,
        "starter_stamina": 100,
        "starter_level": 1,
    },
    "player_defaults": {
        "uuid": "local-anados-0001",
        "token": "local-anados-token-0001",
        "name": "LocalPlayer",
        "hero_name": "Hero",
        "players_comment": "LocalAnaDos Private Server",
    },
}


def load_config() -> Dict[str, Any]:
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(MASTER_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    if not os.path.exists(CONFIG_PATH):
        save_config(DEFAULT_CONFIG)
        return json.loads(json.dumps(DEFAULT_CONFIG))
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    # Fill any missing keys from defaults
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    for k, v in cfg.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        else:
            merged[k] = v
    return merged


def save_config(cfg: Dict[str, Any]) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
