@echo off
rem Switch LocalAnaDos back to this-PC-only mode (the server listens on 127.0.0.1 again after a restart).
cd /d "%~dp0"
python -c "from server.config import load_config, save_config; c=load_config(); c.setdefault('online',{})['enabled']=False; save_config(c)"
echo Online play is off. Close the Host-Online window if it is still open, then play with Play-LocalAnaDos.bat.
pause
