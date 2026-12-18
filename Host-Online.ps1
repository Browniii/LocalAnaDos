<#
.SYNOPSIS
    Host LocalAnaDos for friends. Switches the server to online mode, offers a firewall rule,
    builds the friend patcher zip for the address you pick, then runs the server in this window.
    Play yourself at the same time with Play-LocalAnaDos.bat (it reuses this server).
    Close this window (or Ctrl+C) to stop hosting.
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$Port = 10035
$RuleName = "LocalAnaDos server (TCP $Port)"

function Say([string]$t, [string]$c = "Gray") { Write-Host $t -ForegroundColor $c }

Say "==============================================================" Cyan
Say "  LocalAnaDos - host for friends" Cyan
Say "==============================================================" Cyan

# 1. Stop an offline (127.0.0.1-only) server; it has to come back listening on the network.
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.Name -eq 'python.exe' -and $_.CommandLine -like '*server.app*'
} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

# 2. Online mode on (config.json -> online.enabled). Python keeps config.json formatting intact.
python -c "from server.config import load_config, save_config; c=load_config(); c.setdefault('online',{})['enabled']=True; save_config(c)"
if ($LASTEXITCODE -ne 0) { throw "Could not update config.json" }

# 3. Firewall (needs one admin prompt, once).
$rule = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
if (-not $rule) {
    Say ""
    Say "Windows Firewall will block friends until port $Port is allowed." Yellow
    $a = Read-Host "Add an inbound rule for TCP $Port now? Windows will ask for admin rights. [Y/n]"
    if ($a -notmatch '^[nN]') {
        $cmd = "New-NetFirewallRule -DisplayName '$RuleName' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -Profile Private,Domain,Public | Out-Null"
        try {
            Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile -Command $cmd"
            if (Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue) { Say "  Firewall rule added." Green }
            else { Say "  The rule was not added. Friends may not be able to connect." Red }
        } catch { Say "  Skipped (the admin prompt was declined)." Red }
    }
}

# 4. Addresses and the friend patcher.
$ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
    Select-Object IPAddress, InterfaceAlias)
Say ""
Say "This PC's addresses:" White
$i = 1
foreach ($ip in $ips) {
    $kind = "network"
    if ($ip.IPAddress -like '100.*') { $kind = "Tailscale (recommended)" }
    elseif ($ip.IPAddress -like '26.*') { $kind = "Radmin VPN" }
    elseif ($ip.IPAddress -like '192.168.*' -or $ip.IPAddress -like '10.*') { $kind = "home network (same Wi-Fi/LAN only)" }
    elseif ($ip.InterfaceAlias -like '*ZeroTier*') { $kind = "ZeroTier" }
    Say ("  [{0}] {1}:{2}   {3} - {4}" -f $i, $ip.IPAddress, $Port, $kind, $ip.InterfaceAlias)
    $i++
}
Say "  Over the internet without a VPN: forward TCP $Port on your router and use your public IP." Gray
$saved = python -c "from server.accounts import online_cfg; from server.config import load_config; print(online_cfg(load_config())['public_address'])"
$prompt = "Address friends should connect to (number, or type host:port)"
if ($saved) { $prompt += " [Enter = $saved]" }
$pick = Read-Host $prompt
if (-not $pick) { $addr = $saved }
elseif ($pick -match '^\d+$' -and [int]$pick -ge 1 -and [int]$pick -le $ips.Count) { $addr = "$($ips[[int]$pick - 1].IPAddress):$Port" }
else { $addr = $pick.Trim() }

if ($addr) {
    python tools\build_friend_pack.py $addr
    if ($LASTEXITCODE -eq 0) {
        Say "Send that zip to your friends. They unzip it and run Join-LocalAnaDos.bat." Green
        Start-Process explorer.exe (Join-Path $Root "dist")
    }
} else {
    Say "No address picked: build the patcher later in the GM panel (Players & online)." Yellow
}

# 5. Serve.
Say ""
Say "Hosting. Friends' first login with a new email + password creates their account." Cyan
Say "GM panel (you):  run Open-AdminPanel.bat   -> Players & online lists accounts." Cyan
Say "Play yourself:   Play-LocalAnaDos.bat      (uses this server)." Cyan
Say "Close this window to stop hosting." Gray
Say ""
python -m server.app
