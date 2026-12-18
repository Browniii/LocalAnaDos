"""
Response envelope builder matching AnaDosR ApiResponseBase / ApiResponseStatus / ApiResponsePlayer.
Verified against live server response from https://api.anothereidos-r.net/master/world_gacha_housing.
"""
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional


def now_ms() -> int:
    return int(time.time() * 1000)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def build_status(cfg: Dict[str, Any], error: str = "", apierr: str = "0", code: int = 200) -> Dict[str, Any]:
    return {
        "status": code,
        "error": error,
        "servertime": now_ms(),
        "apierr": apierr,
        "maintenance": 0,
        "versions": {
            "App": cfg.get("app_version", "5.20.2"),
            "addressables": {
                "target": cfg.get("addressables_target", "addressable_01"),
                "version": cfg.get("addressables_version", "2"),
            },
        },
        "request_uninstall": False,
    }


def make_response(
    cfg: Dict[str, Any],
    ret: Any,
    player: Optional[Dict[str, Any]] = None,
    error: str = "",
    apierr: str = "0",
    code: int = 200,
) -> Dict[str, Any]:
    return {
        "status": build_status(cfg, error=error, apierr=apierr, code=code),
        "player": player,
        "ret": ret,
    }
