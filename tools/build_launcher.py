"""Build dist/LocalAnaDos.exe (the launcher window) with PyInstaller.
  python -m pip install pyinstaller
  python tools/build_launcher.py
The exe bundles launcher/launcher.py and proxy/proxy_redirect.py only (no game files, no server data)."""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
            "--name", "LocalAnaDos",
            "--add-data", os.path.join(ROOT, "proxy", "proxy_redirect.py") + os.pathsep + ".",
            "--distpath", os.environ.get("LAD_DIST") or os.path.join(ROOT, "dist"),
            "--workpath", os.path.join(ROOT, "build", "pyinstaller"),
            "--specpath", os.path.join(ROOT, "build"),
            os.path.join(ROOT, "launcher", "launcher.py")]
    icon = os.path.join(ROOT, "launcher", "icon.ico")
    if os.path.exists(icon):
        args[5:5] = ["--icon", icon, "--add-data", icon + os.pathsep + "."]
    r = subprocess.run(args, cwd=ROOT)
    exe = os.path.join(os.environ.get("LAD_DIST") or os.path.join(ROOT, "dist"), "LocalAnaDos.exe")
    if r.returncode == 0 and os.path.exists(exe):
        print(f"Built {exe} ({os.path.getsize(exe) // 1024} KB)")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
