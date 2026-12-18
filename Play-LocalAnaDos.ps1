<#
.SYNOPSIS
    One-click launcher for LocalAnaDos personal private server (no Admin/UAC required!).
    Starts the FastAPI server (127.0.0.1:10035), starts mitmproxy (127.0.0.1:18080),
    opens the Sandbox Admin UI, launches D:\Games\AnaDos\anados.exe with HTTP_PROXY/HTTPS_PROXY,
    and cleanly stops proxy & server when the game exits.
#>
$ErrorActionPreference = "Stop"

$Root       = Split-Path -Parent $MyInvocation.MyCommand.Path
$GameExe    = "D:\Games\AnaDos\anados.exe"
$saved = Join-Path $env:LOCALAPPDATA "LocalAnaDos\settings.json"
if (Test-Path $saved) { try { $g = (Get-Content $saved -Raw | ConvertFrom-Json).gameExe; if ($g -and (Test-Path $g)) { $GameExe = $g } } catch {} }
$GameDir    = Split-Path -Parent $GameExe
$MitmDump   = $env:LOCALANADOS_MITMDUMP   # optional: your own mitmdump.exe
if (-not $MitmDump -or -not (Test-Path $MitmDump)) { $MitmDump = (Get-Command mitmdump.exe -ErrorAction SilentlyContinue).Source }
if (-not $MitmDump) {  # the copy LocalAnaDos.exe downloads on its first Play
    $MitmDump = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "LocalAnaDos") -Recurse -Filter mitmdump.exe -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $MitmDump) { $MitmDump = "mitmdump.exe (not found: press Play once in LocalAnaDos.exe to download it)" }
$ProxyPy    = Join-Path $Root "proxy\proxy_redirect.py"
$LogDir     = Join-Path $Root "logs"
$ServerLog  = Join-Path $LogDir "server.log"
$ServerErr  = Join-Path $LogDir "server_err.log"
$ProxyLog   = Join-Path $LogDir "proxy.log"
$ProxyErr   = Join-Path $LogDir "proxy_err.log"
$Port       = 10035
$ProxyPort  = 18080

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host "  LocalAnaDos - One-Click Personal Private Server Launcher" -ForegroundColor Cyan
Write-Host "  Game:        $GameExe" -ForegroundColor Gray
Write-Host "  Server API:  http://127.0.0.1:$Port" -ForegroundColor Gray
Write-Host "  Local Proxy: http://127.0.0.1:$ProxyPort" -ForegroundColor Gray
Write-Host "  Admin UI:    http://127.0.0.1:$Port/admin" -ForegroundColor Green
Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host ""

if (-not (Test-Path $GameExe)) {
    Write-Host "[ERROR] Game executable not found at $GameExe" -ForegroundColor Red
    Read-Host "Press Enter to exit"
    exit 1
}
if (-not (Test-Path $MitmDump)) {
    Write-Host "[ERROR] mitmdump.exe not found at $MitmDump" -ForegroundColor Red
    Read-Host "Press Enter to exit"
    exit 1
}

function Test-LocalAnaDosServer {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 1 -UseBasicParsing
        return ($r.StatusCode -eq 200 -and $r.Content -like '*LocalAnaDos*')
    } catch { return $false }
}

# If Host-Online.bat is already serving friends, play on that server and leave it running afterwards.
$sharedServer = Test-LocalAnaDosServer

# Clean up stale instances so we always start fresh (but never a server that friends are using)
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    ((-not $sharedServer) -and $_.Name -eq 'python.exe' -and $_.CommandLine -like '*server.app*') -or
    ($_.Name -eq 'mitmdump.exe' -and $_.CommandLine -like "*$ProxyPort*")
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 300

$serverProc = $null
$proxyProc  = $null

# The host key tells the server "this is the host's game" when friends are online (see server/accounts.py).
$HostKeyFile = Join-Path $Root "data\host_key.txt"

try {
    if ($sharedServer) {
        Write-Host "[1/3] Using the LocalAnaDos server that is already running (online hosting)." -ForegroundColor Green
    } else {
    # 1. Start LocalAnaDos FastAPI server
    Write-Host "[1/3] Starting LocalAnaDos server on 127.0.0.1:$Port..." -ForegroundColor Yellow
    $serverProc = Start-Process -FilePath "python" `
        -ArgumentList "-m server.app" `
        -WorkingDirectory $Root `
        -RedirectStandardOutput $ServerLog `
        -RedirectStandardError $ServerErr `
        -WindowStyle Hidden `
        -PassThru

    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 250
        try {
            if (Test-LocalAnaDosServer) { $ready = $true; break }
        } catch {}
    }
    if (-not $ready) {
        $errTxt = Get-Content $ServerErr -Raw -ErrorAction SilentlyContinue
        throw "LocalAnaDos server failed to start on port $Port.`n$errTxt"
    }
    Write-Host "      Server ready!" -ForegroundColor Green
    }
    $HostKey = ""
    if (Test-Path $HostKeyFile) { $HostKey = (Get-Content $HostKeyFile -Raw).Trim() }
    $env:LOCALANADOS_HOST_KEY = $HostKey
    $env:LOCALANADOS_UPSTREAM = "127.0.0.1:$Port"

    # 2. Start local mitmproxy on 127.0.0.1:18080 (no Admin/WinDivert needed!)
    Write-Host "[2/3] Starting local HTTPS proxy on 127.0.0.1:$ProxyPort..." -ForegroundColor Yellow
    $proxyProc = Start-Process -FilePath $MitmDump `
        -ArgumentList "--listen-host 127.0.0.1 -p $ProxyPort -s `"$ProxyPy`" --set console_eventlog_verbosity=info" `
        -WorkingDirectory $Root `
        -RedirectStandardOutput $ProxyLog `
        -RedirectStandardError $ProxyErr `
        -WindowStyle Hidden `
        -PassThru

    Start-Sleep -Seconds 2
    if ($proxyProc.HasExited) {
        $errTxt = Get-Content $ProxyErr -Raw -ErrorAction SilentlyContinue
        throw "mitmdump exited early!`n$errTxt"
    }
    Write-Host "      Proxy ready! (PID $($proxyProc.Id))" -ForegroundColor Green

    # 3. Open Sandbox Admin UI if enabled
    $cfgPath = Join-Path $Root "config.json"
    $autoOpenAdmin = $true
    if (Test-Path $cfgPath) {
        try {
            $cfgObj = Get-Content $cfgPath -Raw | ConvertFrom-Json
            if ($null -ne $cfgObj.sandbox.auto_open_admin_ui) {
                $autoOpenAdmin = [bool]$cfgObj.sandbox.auto_open_admin_ui
            }
        } catch {}
    }
    if ($autoOpenAdmin) {
        if ($HostKey) { Start-Process "http://127.0.0.1:$Port/admin?key=$HostKey" } else { Start-Process "http://127.0.0.1:$Port/admin" }
    }

    # 4. Launch AnaDosR with HTTP_PROXY & HTTPS_PROXY pointing to local mitmproxy
    Write-Host "[3/3] Launching AnaDosR ($GameExe)..." -ForegroundColor Cyan
    Write-Host "      Login tip: Use ANY email & password (e.g. local@anados.local / 123456) and an 18+ birthday." -ForegroundColor Yellow
    Write-Host "      Keep this window open while playing. Closing the game stops the server & proxy." -ForegroundColor Gray

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $GameExe
    $psi.WorkingDirectory = $GameDir
    $psi.UseShellExecute = $false
    $psi.EnvironmentVariables["HTTP_PROXY"]  = "http://127.0.0.1:$ProxyPort"
    $psi.EnvironmentVariables["HTTPS_PROXY"] = "http://127.0.0.1:$ProxyPort"
    $psi.EnvironmentVariables["NO_PROXY"]    = "127.0.0.1,localhost"
    $gameProc = [System.Diagnostics.Process]::Start($psi)
    $gameProc.WaitForExit()

    Write-Host ""
    Write-Host "[*] AnaDosR closed. Shutting down proxy and server..." -ForegroundColor Yellow
}
finally {
    if ($proxyProc -and -not $proxyProc.HasExited) {
        Stop-Process -Id $proxyProc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($sharedServer) {
        Write-Host "[*] The online server keeps running for your friends (close its window to stop it)." -ForegroundColor Gray
    } elseif ($serverProc -and -not $serverProc.HasExited) {
        Stop-Process -Id $serverProc.Id -Force -ErrorAction SilentlyContinue
    }
    Write-Host "[*] LocalAnaDos stopped cleanly." -ForegroundColor Green
}
