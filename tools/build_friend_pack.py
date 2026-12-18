"""Build the friend patcher zip: python tools/build_friend_pack.py <host:port> -> dist/LocalAnaDos-Friend-<addr>.zip
Contains only friend/ scripts, proxy/proxy_redirect.py and server.json. No game files."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server.online import build_friend_pack  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    addr = sys.argv[1].strip()
    try:
        data = build_friend_pack(addr)
    except ValueError as e:
        print(f"[ERROR] {e}")
        return 1
    out_dir = os.path.join(ROOT, "dist")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"LocalAnaDos-Friend-{re.sub(r'[^A-Za-z0-9.-]', '_', addr)}.zip")
    with open(out, "wb") as f:
        f.write(data)
    print(f"Friend patcher: {out} ({len(data) // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
