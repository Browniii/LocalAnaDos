<#
.SYNOPSIS
    LocalAnaDos friend patcher: play on a friend's LocalAnaDos server with your own copy of the game.

    What it does (nothing inside the game folder is changed):
      1. Checks that the server in server.json is reachable.
      2. Finds your anados.exe (asks once, then remembers).
      3. First run only: downloads mitmproxy (official build from downloads.mitmproxy.org) into
         %LOCALAPPDATA%\LocalAnaDosFriend and adds its certificate to YOUR user's trusted roots
         (Windows shows a confirmation dialog). The certificate's key is created on this PC and never leaves it.
      4. Starts that proxy on 127.0.0.1 only, then starts the game through it. The game's API calls go to your
         friend's server; game downloads (assets) still come from the official CDN.
      5. When the game closes, the proxy stops.

    Join-LocalAnaDos.bat -Uninstall   removes the certificate and the downloaded proxy.
    Join-LocalAnaDos.bat -ChangeGame  asks for the game location again.
#>
param([switch]$Uninstall, [switch]$ChangeGame)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Here     = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppDir   = Join-Path $env:LOCALAPPDATA "LocalAnaDosFriend"
$MitmVer  = "12.3.1"
$MitmUrl  = "https://downloads.mitmproxy.org/$MitmVer/mitmproxy-$MitmVer-windows-x86_64.zip"
$MitmDir  = Join-Path $AppDir "mitmproxy-$MitmVer"
$Settings = Join-Path $AppDir "settings.json"
$LogDir   = Join-Path $AppDir "logs"
$CaCer    = Join-Path $env:USERPROFILE ".mitmproxy\mitmproxy-ca-cert.cer"

function Say([string]$t, [string]$c = "Gray") { Write-Host $t -ForegroundColor $c }
function Stop-Here([string]$msg) { Say ""; Say $msg "Red"; Read-Host "Press Enter to close"; exit 1 }

function Get-CaThumb {
    if (-not (Test-Path $CaCer)) { return $null }
    return (New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($CaCer)).Thumbprint
}
function Test-CaTrusted {
    $t = Get-CaThumb
    if (-not $t) { return $false }
    return [bool](Get-ChildItem Cert:\CurrentUser\Root, Cert:\LocalMachine\Root -ErrorAction SilentlyContinue | Where-Object { $_.Thumbprint -eq $t })
}
function Get-FreePort([int]$start) {
    for ($p = $start; $p -lt $start + 50; $p++) {
        try { $l = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $p); $l.Start(); $l.Stop(); return $p } catch {}
    }
    throw "No free port near $start."
}
function Wait-Port([int]$port, [int]$seconds) {
    for ($i = 0; $i -lt $seconds * 4; $i++) {
        try { $c = New-Object System.Net.Sockets.TcpClient; $c.Connect("127.0.0.1", $port); $c.Close(); return $true } catch { Start-Sleep -Milliseconds 250 }
    }
    return $false
}

Say "==============================================================" Cyan
Say "  LocalAnaDos - join a friend's server" Cyan
Say "==============================================================" Cyan

# ------------------------------------------------------------------ uninstall
if ($Uninstall) {
    $t = Get-CaThumb
    if ($t -and (Get-ChildItem Cert:\CurrentUser\Root | Where-Object { $_.Thumbprint -eq $t })) {
        Say "Removing the mitmproxy certificate from your trusted roots (confirm the Windows dialog)..." Yellow
        & certutil.exe -user -delstore Root $t | Out-Null
    }
    if (Test-Path $AppDir) { Remove-Item -Recurse -Force $AppDir }
    Say "Removed. The certificate file in $env:USERPROFILE\.mitmproxy was left in place; delete that folder if no other tool uses it." Green
    Read-Host "Press Enter to close"
    exit 0
}

New-Item -ItemType Directory -Force -Path $AppDir, $LogDir | Out-Null

# ------------------------------------------------------------------ 1. server
$cfgFile = Join-Path $Here "server.json"
if (-not (Test-Path $cfgFile)) { Stop-Here "server.json is missing. Ask your friend for a new patcher zip." }
$cfg = Get-Content $cfgFile -Raw | ConvertFrom-Json
$Server = [string]$cfg.server
Say "Server: $Server" White
try {
    $wc = New-Object System.Net.WebClient
    $wc.Proxy = $null
    $health = $wc.DownloadString("http://$Server/healthz") | ConvertFrom-Json
} catch {
    Stop-Here ("Can't reach http://$Server`n" +
        "  - Is your friend's server running (Host-Online.bat)?`n" +
        "  - If you use Tailscale / ZeroTier / Radmin VPN, are you both connected?`n" +
        "  - Your friend may need to allow the port in their firewall (Host-Online.bat offers this).")
}
if (-not $health.online) { Stop-Here "The server answered, but online play is switched off. Ask your friend to run Host-Online.bat." }
Say "  Server is up." Green

# ------------------------------------------------------------------ 2. game
$st = @{}
if (Test-Path $Settings) { try { (Get-Content $Settings -Raw | ConvertFrom-Json).psobject.Properties | ForEach-Object { $st[$_.Name] = $_.Value } } catch {} }
$GameExe = ""
if (-not $ChangeGame) { $GameExe = [string]$st["gameExe"] }
if (-not $GameExe -or -not (Test-Path $GameExe)) {
    $GameExe = ""
    if (-not $ChangeGame) {
        foreach ($c in @("D:\Games\AnaDos\anados.exe", "C:\Games\AnaDos\anados.exe", "E:\Games\AnaDos\anados.exe",
                         "$env:ProgramFiles\AnaDos\anados.exe", "$env:LOCALAPPDATA\Programs\AnaDos\anados.exe")) {
            if (Test-Path $c) { $GameExe = $c; break }
        }
    }
}
if (-not $GameExe) {
    Say "Pick your anados.exe (Another Eidos of Dragon Vein R) in the window that opens..." Yellow
    Add-Type -AssemblyName System.Windows.Forms
    $dlg = New-Object System.Windows.Forms.OpenFileDialog
    $dlg.Title = "Where is anados.exe?"
    $dlg.Filter = "anados.exe|anados.exe|Programs (*.exe)|*.exe"
    if ($dlg.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { Stop-Here "No game selected." }
    $GameExe = $dlg.FileName
}
$st["gameExe"] = $GameExe
($st | ConvertTo-Json) | Set-Content -Encoding UTF8 $Settings
Say "Game:   $GameExe" White

# ------------------------------------------------------------------ 3. proxy (first run)
$MitmDump = Get-ChildItem -Path $MitmDir -Recurse -Filter mitmdump.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
if (-not $MitmDump) {
    Say ""
    Say "First run: this needs mitmproxy $MitmVer (about 85 MB, official build)." Yellow
    Say "  From: $MitmUrl"
    Say "  To:   $MitmDir"
    $a = Read-Host "Download it now? [Y/n]"
    if ($a -match '^[nN]') { Stop-Here "Cancelled." }
    $zip = Join-Path $AppDir "mitmproxy.zip"
    Say "  Downloading..." Gray
    Invoke-WebRequest -Uri $MitmUrl -OutFile $zip -UseBasicParsing
    Expand-Archive -Path $zip -DestinationPath $MitmDir -Force
    Remove-Item $zip -Force
    $MitmDump = Get-ChildItem -Path $MitmDir -Recurse -Filter mitmdump.exe | Select-Object -First 1 -ExpandProperty FullName
    if (-not $MitmDump) { Stop-Here "mitmdump.exe was not in the download." }
    Say "  Done." Green
}

if (-not (Test-Path $CaCer)) {
    Say "Creating this PC's proxy certificate..." Gray
    $p0 = Get-FreePort 18180
    $gen = Start-Process -FilePath $MitmDump -ArgumentList "-q --listen-host 127.0.0.1 -p $p0" -WindowStyle Hidden -PassThru
    for ($i = 0; $i -lt 60 -and -not (Test-Path $CaCer); $i++) { Start-Sleep -Milliseconds 250 }
    Stop-Process -Id $gen.Id -Force -ErrorAction SilentlyContinue
    if (-not (Test-Path $CaCer)) { Stop-Here "mitmproxy did not create its certificate ($CaCer)." }
}
if (-not (Test-CaTrusted)) {
    Say ""
    Say "The game only talks HTTPS, so it has to trust this PC's proxy certificate." Yellow
    Say "Windows will now ask you to confirm installing 'mitmproxy'. Click Yes." Yellow
    Say "(It is added for your user only. Run Join-LocalAnaDos.bat -Uninstall to remove it.)" Gray
    & certutil.exe -user -addstore Root $CaCer | Out-Null
    if (-not (Test-CaTrusted)) { Stop-Here "The certificate was not installed, so the game can't connect." }
    Say "  Certificate trusted." Green
}

# ------------------------------------------------------------------ 4. play
$ProxyPort = Get-FreePort 18080
$env:LOCALANADOS_UPSTREAM  = $Server
$env:LOCALANADOS_HOST_KEY  = ""
$env:LOCALANADOS_PROXY_LOG = Join-Path $LogDir "proxy_traffic.log"
$proxy = $null
try {
    Say ""
    Say "Starting proxy on 127.0.0.1:$ProxyPort..." Yellow
    $addon = Join-Path $Here "proxy_redirect.py"
    $proxy = Start-Process -FilePath $MitmDump `
        -ArgumentList "--listen-host 127.0.0.1 -p $ProxyPort -s `"$addon`"" `
        -RedirectStandardOutput (Join-Path $LogDir "proxy.log") -RedirectStandardError (Join-Path $LogDir "proxy_err.log") `
        -WindowStyle Hidden -PassThru
    if (-not (Wait-Port $ProxyPort 15)) {
        $e = Get-Content (Join-Path $LogDir "proxy_err.log") -Raw -ErrorAction SilentlyContinue
        throw "The proxy did not start.`n$e"
    }

    Say ""
    Say "Starting the game. In the game:" Cyan
    Say "  - Press Login. FIRST TIME: type an email (or any user name) and a new password." White
    Say "    That creates your account on $Server. Use the same login every time after that." White
    Say "  - The birthday must be 18+." White
    Say "  - Your GM panel (your own save): http://$Server/admin  (same email and password)" White
    Say "  Keep this window open while you play." Gray

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $GameExe
    $psi.WorkingDirectory = Split-Path -Parent $GameExe
    $psi.UseShellExecute = $false
    $psi.EnvironmentVariables["HTTP_PROXY"]  = "http://127.0.0.1:$ProxyPort"
    $psi.EnvironmentVariables["HTTPS_PROXY"] = "http://127.0.0.1:$ProxyPort"
    $psi.EnvironmentVariables["NO_PROXY"]    = "127.0.0.1,localhost"
    $game = [System.Diagnostics.Process]::Start($psi)
    $game.WaitForExit()
    Say "Game closed." Gray
}
catch {
    Say $_.Exception.Message Red
    Read-Host "Press Enter to close"
}
finally {
    if ($proxy -and -not $proxy.HasExited) { Stop-Process -Id $proxy.Id -Force -ErrorAction SilentlyContinue }
    Say "Proxy stopped. Logs: $LogDir" Green
}
