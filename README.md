# LocalAnaDos

A private server and launcher for **Another Eidos of Dragon Vein R** (Windows PC version): play on your own PC,
or host it for a few friends. Everyone uses their own installed copy of the game; no game files are included here
or changed on your PC.

**→ [Simple guide](GUIDE.md)** · **Get the game (free, official):** [anothereidos-r.com](https://anothereidos-r.com/en/) ·
[Windows installer](https://api.anothereidos-r.net/download/Windows/AnaDosSetup.exe)

## Downloads (Releases page)

| File | For |
|---|---|
| `LocalAnaDos-Server.zip` | Hosting your own server (needs Python 3.12+) |
| `LocalAnaDos.exe` | The launcher alone. Friends normally get it, with the address filled in, from the host's account page |

## What's inside

- `server/`: FastAPI server that answers the game the way the official one does; GM/admin panel (`/admin`)
  and account page (`/`) with invite-code sign-up.
- `launcher/`: the LocalAnaDos.exe window (Play, Admin panel, Account page, Friends on/off...).
  Build it with `python tools/build_launcher.py`.
- `proxy/proxy_redirect.py`: mitmproxy add-on that sends the game's API calls to the server.
- `tools/first_run.py`: downloads the game's data tables from the official API and reads icons/text from your own
  game cache. The repository ships none of the game's data.

## Run from source

```powershell
python -m pip install -r requirements.txt
python tools/first_run.py
python -m server.app
```

Tests: `python tools/smoke_test.py` and `python tools/test_online.py`.

## Notes

- Fan project, not affiliated with the game's publisher. For personal use with a copy of the game you own.
- Scout rates and past banner line-ups come from the community wiki (anothereidos.wikioasis.org); credit to its editors.
- Fonts: Fira Sans, Anton, Anonymous Pro (SIL Open Font License, see `server/static/fonts`).
