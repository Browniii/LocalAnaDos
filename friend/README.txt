LocalAnaDos - play on a friend's server
=======================================

You need your own installed copy of Another Eidos of Dragon Vein R (anados.exe).
This zip contains no game files.

1. Unzip this folder anywhere (the Desktop is fine).
2. Double-click Join-LocalAnaDos.bat.
   First run only:
     - pick your anados.exe if it isn't found,
     - allow the mitmproxy download (official build, about 85 MB),
     - click Yes on the Windows certificate prompt.
3. In the game, press Login.
     First time: type an email (or any user name) and a NEW password. That creates
     your account on your friend's server. Use the same login every time after that.
     The birthday must be 18+.
4. Your GM panel (gives things to your own save): open http://<server>/admin in a
   browser and sign in with the same email and password. <server> is in server.json.

To play again, double-click Join-LocalAnaDos.bat.
To remove everything it installed, run  Join-LocalAnaDos.bat -Uninstall  from a terminal.
If the game moved: Join-LocalAnaDos.bat -ChangeGame

Your friend's server sees your login and game traffic. Traffic between you and the
server is not encrypted, so use a private network (Tailscale, ZeroTier, Radmin VPN)
if your friend set one up, and don't reuse a password from anywhere else.
