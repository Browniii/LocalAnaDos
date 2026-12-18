# LocalAnaDos — simple guide

LocalAnaDos lets you play **Another Eidos of Dragon Vein R** on a private server, alone or with friends.
Everyone needs their own installed copy of the game. Nothing in the game folder is changed.

**Get the game (free, official):** [anothereidos-r.com](https://anothereidos-r.com/en/) →
[Windows installer](https://api.anothereidos-r.net/download/Windows/AnaDosSetup.exe). Install it and start it once so it downloads its files.

---

## I want to play on a friend's server

0. Install the game from the official site (link above) if you don't have it.
1. Open the address your friend gave you in a browser, for example `http://100.64.1.2:10035/`.
2. Click **Create account**. Type an email (or any user name), a password (8+ characters) and the
   **invite code** your friend gave you.
3. Click **Download launcher** and unzip it anywhere.
4. Open **LocalAnaDos.exe** and press **Play**.
   - The first time it downloads a helper (about 85 MB) and Windows asks to trust a certificate. Click **Yes**.
   - If it can't find the game, pick your `anados.exe`.
5. In the game press **Login** and use the same email and password. Set an 18+ birthday.

Next time: open **LocalAnaDos.exe** → **Play**. Keep its window open while you play.

| Button | What it does |
|---|---|
| Play | Starts the connection and the game (press it again to relaunch the game) |
| Account page | Your account: change password, download the launcher again |
| GM panel | Your own save's GM panel (if the host allows it) |
| Stop helper | Disconnects. Closing the window does the same |

---

## I want to host my own server

1. Go to the **Releases** page of this GitHub repo and download **LocalAnaDos-Server.zip**. Unzip it.
2. Install **Python 3.12+** from python.org (tick *Add python.exe to PATH*).
3. Install the game from the [official site](https://anothereidos-r.com/en/) and start it once normally so it downloads its files. Close it.
4. Open **LocalAnaDos.exe** in the server folder, tab **Host my server**, press **Play**.
   The first start installs Python packages and downloads the game data (a minute or two).

| Button | What it does |
|---|---|
| Play | Starts the server, the connection and the game (press again to relaunch the game) |
| Admin panel | The GM panel: items, heroes, accounts, settings |
| Account page | The page your friends use |
| Start server / Stop all | Server only / stop everything this window started |
| Friends on / off | Let friends connect to your PC |
| Allow in firewall | Opens the port in Windows Firewall (asks for admin once) |

### Letting friends in
1. Press **Friends on / off** (turn it on).
2. Install **Tailscale** (free) on your PC and your friends' PCs, all in the same Tailscale network.
   Your address is then `100.x.x.x:10035`. This is the safest way: the traffic is private and encrypted.
3. In **Admin panel → Players & online**: save your address, copy the **invite code**.
4. Send your friends the address and the invite code. They follow "play on a friend's server" above.

You can disable, delete or reset the password of any account in **Players & online**. Press **New code**
to stop the old invite code working (existing accounts keep working).

---

## Safety

- Passwords are stored only as salted hashes (PBKDF2, 200,000 rounds) on the host's PC.
- Only people with the invite code can make an account.
- Every game request must carry that account's secret token, so nobody can play on someone else's save.
- Too many wrong passwords lock the account for 15 minutes.
- Without Tailscale (or another VPN), traffic between friends and the host is plain HTTP. Don't reuse an
  important password, and don't open the port on your router unless you understand that risk.
- Remove the helper and its certificate any time: delete `%LOCALAPPDATA%\LocalAnaDos` and remove the
  "mitmproxy" certificate in *Manage user certificates → Trusted Root Certification Authorities*.

## Something's wrong?

| Problem | Fix |
|---|---|
| "Can't reach the server" | Host's server is running? Both on Tailscale? Host pressed *Allow in firewall*? |
| "No account with that name" in the game | Create the account on the web page first |
| "Wrong invite code" | Ask the host for the current code |
| Game says "log in again" | Log out in the game and log in with your email and password |
| Windows SmartScreen warns about the exe | It's unsigned. Click *More info → Run anyway*, or use the script version from the release |
