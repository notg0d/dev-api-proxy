<#
    start-proxy.ps1 -- launch dev-api-proxy.

    Every path is derived from this script's own location, so the repository
    can be cloned anywhere by any user.

    Does six things, in order:
      1. Loads .env if one is present (values are never printed).
      2. Reuses a matching proxy and reports conflicts on the requested port.
      3. Activates .venv if one is present, else falls back to system Python.
      4. Verifies fastapi / uvicorn / httpx are importable.
      5. Loads available provider credentials without displaying their values.
      6. Starts uvicorn bound to $BindHost (default 127.0.0.1 loopback only).

    Usage:
      .\start-proxy.ps1                            # combined APIs on 8789, Ctrl+C to stop
      .\start-proxy.ps1 -Port 9001                 # custom port
      .\start-proxy.ps1 -BindHost 0.0.0.0          # bind non-loopback (Docker/LAN; restrict firewall!)
      .\start-proxy.ps1 -Verbose_                  # extra diagnostics
      .\start-proxy.ps1 -Background                # launch headless background service (no console window)
      .\start-proxy.ps1 -Background                # all client APIs on port 8789
      .\start-proxy.ps1 -Update                    # check/apply fast-forward git updates before starting
      .\start-proxy.ps1 -Service                   # supervised, rotating log file
#>

[CmdletBinding()]
param(
    [int]$Port = 8789,
    [ValidateSet('responses', 'combined')]
    [string]$Mode = 'combined',
    [string]$BindHost = '127.0.0.1',
    [switch]$Verbose_,
    [switch]$NoDashboard,
    # Launch detached via pythonw.exe (no console window) and return immediately.
    [switch]$Background,
    # Check and apply fast-forward git updates before launching.
    [switch]$Update,
    # Set by supervisor/CLI: log to a rotating file instead of the console.
    [switch]$Service,
    # Hard ceiling per log file. One previous generation is kept as .1, so
    # total on-disk log usage is bounded at roughly 2 x this value.
    [int]$MaxLogKB = 1024
)

$ErrorActionPreference = 'Stop'

# Script-directory anchored. Works from any clone location and any username.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
if ($Port -lt 1 -or $Port -gt 65535) { throw 'Port must be between 1 and 65535.' }
$appModule = if ($Mode -eq 'combined') { 'chat_proxy:app' } else { 'proxy:app' }

# ---------------------------------------------------------------------------
# Logging. Console when run interactively, rotating file under -Service.
#
# Startup diagnostics never print credentials. Upstream error logs use basic
# credential redaction, but are not guaranteed to exclude all sensitive text.
# ---------------------------------------------------------------------------
$script:LogPath   = $null
$script:MaxBytes  = $MaxLogKB * 1KB
$script:LineCount = 0

if ($Service) {
    $logDir = Join-Path $root 'logs'
    if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $script:LogPath = Join-Path $logDir 'proxy.log'
}

function Invoke-LogRotation {
    if (-not $script:LogPath) { return }
    if (-not (Test-Path $script:LogPath)) { return }
    if ((Get-Item $script:LogPath).Length -le $script:MaxBytes) { return }
    $old = "$($script:LogPath).1"
    if (Test-Path $old) { Remove-Item $old -Force -ErrorAction SilentlyContinue }
    Move-Item $script:LogPath $old -Force -ErrorAction SilentlyContinue
}

function Write-Line {
    param([string]$Text, [string]$Color = 'Gray')
    if (-not $script:LogPath) { Write-Host $Text -ForegroundColor $Color; return }
    if (($script:LineCount % 50) -eq 0) { Invoke-LogRotation }
    $script:LineCount++
    $stamp = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    try { Add-Content -LiteralPath $script:LogPath -Value "$stamp $Text" -Encoding utf8 -ErrorAction Stop } catch { }
}

function Write-Step { param([string]$m) Write-Line "[start] $m" 'Cyan' }
function Write-Ok   { param([string]$m) Write-Line "[ ok  ] $m" 'Green' }
function Write-Warn { param([string]$m) Write-Line "[warn ] $m" 'Yellow' }
function Write-Err  { param([string]$m) Write-Line "[fail ] $m" 'Red' }

# ---------------------------------------------------------------------------
# Load the local configuration before checking a running proxy.
# ---------------------------------------------------------------------------
function Import-ProxyEnvironment {
    param([string]$EnvFile)
    $bodyLimitValue = [Environment]::GetEnvironmentVariable('PROXY_MAX_BODY_BYTES')
    if ([string]::IsNullOrWhiteSpace($bodyLimitValue)) { $bodyLimitValue = '20971520' }
    if (Test-Path -LiteralPath $EnvFile) {
        $loaded = 0
        foreach ($line in (Get-Content -LiteralPath $EnvFile -ErrorAction Stop)) {
            $trimmed = $line.Trim()
            if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
            $split = $trimmed.IndexOf('=')
            if ($split -lt 1) { continue }
            $name  = $trimmed.Substring(0, $split).Trim()
            $value = $trimmed.Substring($split + 1).Trim().Trim('"').Trim("'")
            # Match proxy.py: the local upload limit takes precedence.
            if ($name -eq 'PROXY_MAX_BODY_BYTES') {
                $bodyLimitValue = $value
            } elseif ($name -and $value -and $null -eq [Environment]::GetEnvironmentVariable($name)) {
                Set-Item -Path "Env:$name" -Value $value
                $loaded++
            }
        }
        if ($Verbose_) { Write-Ok ".env loaded ($loaded variable(s) added; values not displayed)" }
        else { Write-Ok 'Configuration loaded (.env)' }
    }
    $limit = 0L
    if (-not [long]::TryParse($bodyLimitValue, [ref]$limit) -or $limit -le 0) {
        throw 'PROXY_MAX_BODY_BYTES must be a positive integer.'
    }
    $env:PROXY_MAX_BODY_BYTES = [string]$limit
    return $limit
}

$expectedBodyLimit = Import-ProxyEnvironment -EnvFile (Join-Path $root '.env')
$concurrencyLimitValue = [Environment]::GetEnvironmentVariable('PROXY_MAX_CONCURRENT_REQUESTS')
if ($null -eq $concurrencyLimitValue) { $concurrencyLimitValue = '0' }
$expectedConcurrencyLimit = 0L
if (-not [long]::TryParse($concurrencyLimitValue, [ref]$expectedConcurrencyLimit) -or $expectedConcurrencyLimit -lt 0) {
    throw 'PROXY_MAX_CONCURRENT_REQUESTS must be zero or a positive integer.'
}

# ---------------------------------------------------------------------------
# Fast single-instance guard.
# ---------------------------------------------------------------------------
if ([string]::IsNullOrWhiteSpace($BindHost)) { $BindHost = '127.0.0.1' } else { $BindHost = $BindHost.Trim() }

function Get-ProbeHost {
    param([string]$OnHost = '127.0.0.1')
    switch ($OnHost) {
        '0.0.0.0' { return '127.0.0.1' }
        '*'       { return '127.0.0.1' }
        '::'      { return '::1' }
        '[::]'    { return '::1' }
        default   { return $OnHost }
    }
}

function Test-IsLoopbackHost {
    param([string]$OnHost = '127.0.0.1')
    $clean = $OnHost.Trim().Trim('[', ']').ToLowerInvariant()
    return ($clean -eq '127.0.0.1' -or $clean -eq 'localhost' -or $clean -eq '::1')
}

function Get-OurProxyHealth {
    param([int]$OnPort, [string]$OnHost = '127.0.0.1')
    $probeHost = Get-ProbeHost -OnHost $OnHost
    $urlHost = if ($probeHost -match ':' -and -not $probeHost.StartsWith('[')) { "[$probeHost]" } else { $probeHost }
    try {
        $probe = Invoke-RestMethod "http://${urlHost}:${OnPort}/_health" -TimeoutSec 5 -ErrorAction Stop
        $required = if ($Mode -eq 'combined') { @('responses', 'chat.completions') } else { @('responses') }
        $missing = @($required | Where-Object { $_ -notin $probe.supported_apis })
        if ($probe.proxy -in @('dev-api-proxy', 'agentrouter-codex-proxy', 'agentrouter-chat-proxy', 'agentrouter-llm-proxy', 'agentrouter-proxy') -and
            $probe.status -eq 'ok' -and $probe.listen -eq "${OnHost}:${OnPort}" -and $missing.Count -eq 0) {
            return $probe
        }
    } catch { return $null }
}

function Test-OurProxy {
    param([int]$OnPort, [string]$OnHost = '127.0.0.1')
    $health = Get-OurProxyHealth -OnPort $OnPort -OnHost $OnHost
    $activeConcurrencyLimit = if ($null -ne $health.max_concurrent_requests) { $health.max_concurrent_requests } else { 0L }
    return ($null -ne $health -and $health.max_body_bytes -eq $expectedBodyLimit -and
        $activeConcurrencyLimit -eq $expectedConcurrencyLimit)
}

function Get-PortOwners {
    param([int]$OnPort)
    $conns = $null
    try { $conns = Get-NetTCPConnection -LocalPort $OnPort -State Listen -ErrorAction SilentlyContinue } catch { }
    if (-not $conns) { return @() }
    return @($conns | Select-Object -ExpandProperty OwningProcess -Unique)
}

function Show-PortConflict {
    param([int]$OnPort, [int[]]$OwnerPids)
    $names = @()
    foreach ($procId in $OwnerPids) {
        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if ($proc) { $names += "$($proc.ProcessName) (PID $procId)" } else { $names += "PID $procId" }
    }
    Write-Err "Port $OnPort is in use: $($names -join ', ')."
    Write-Err 'The listener did not pass the proxy health check. It was left running.'
    Write-Err 'Use -Port <number> to start on a different port.'
}

$owners = Get-PortOwners -OnPort $Port
if ($owners.Count -gt 0) {
    $health = Get-OurProxyHealth -OnPort $Port -OnHost $BindHost
    if ($null -ne $health) {
        if ($health.max_body_bytes -ne $expectedBodyLimit) {
            Write-Err "Proxy on ${BindHost}:${Port} uses an upload limit of $($health.max_body_bytes) bytes (configured: $expectedBodyLimit bytes)."
            Write-Err 'Stop the existing proxy, then run this launcher again.'
            exit 3
        }
        $activeConcurrencyLimit = if ($null -ne $health.max_concurrent_requests) { $health.max_concurrent_requests } else { 0L }
        if ($activeConcurrencyLimit -ne $expectedConcurrencyLimit) {
            Write-Err "Proxy on ${BindHost}:${Port} uses a concurrency cap of $activeConcurrencyLimit (configured: $expectedConcurrencyLimit)."
            Write-Err 'Stop the existing proxy after active requests finish, then run this launcher again.'
            exit 3
        }
        Write-Ok "Using the proxy already running on ${BindHost}:${Port} (PID $($owners -join ', '))."
        exit 0
    }
    Show-PortConflict -OnPort $Port -OwnerPids $owners
    exit 2
}

# ---------------------------------------------------------------------------
# 2. Locate Python
# ---------------------------------------------------------------------------
if (-not (Test-IsLoopbackHost -OnHost $BindHost) -and [string]::IsNullOrEmpty($env:PROXY_AUTH_TOKEN)) {
    Write-Err 'Non-loopback listeners require PROXY_AUTH_TOKEN. Restrict access with a firewall.'
    exit 1
}

if ($Verbose_) { Write-Step 'Locating Python interpreter' }

$venvPython = Join-Path $root '.venv\Scripts\python.exe'
$activate   = Join-Path $root '.venv\Scripts\Activate.ps1'

if (Test-Path $venvPython) {
    $pythonSource = 'virtual environment'
    if (Test-Path $activate) {
        try { . $activate; if ($Verbose_) { Write-Ok 'venv activated' } }
        catch { Write-Warn 'venv activation script failed; using its python.exe directly' }
    }
    $python = $venvPython
} else {
    $pythonSource = 'system'
    $python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $python) { $python = (Get-Command py -ErrorAction SilentlyContinue).Source }
    if (-not $python) {
        Write-Err 'No Python interpreter found on PATH. Install Python 3.10+ and re-run.'
        exit 1
    }
}

$pyVersion = & $python --version 2>&1
Write-Ok "$pyVersion ($pythonSource)"

if ($Update) {
    $updaterPath = Join-Path $root 'updater.py'
    if (Test-Path $updaterPath) {
        Write-Step 'Checking for proxy updates'
        & $python $updaterPath --apply | ForEach-Object { Write-Line ([string]$_) }
    }
}

# ---------------------------------------------------------------------------
# 3. Verify dependencies
# ---------------------------------------------------------------------------
if ($Verbose_) { Write-Step 'Verifying dependencies (fastapi, uvicorn, httpx)' }

$checkScript = @'
import importlib, sys
missing = []
for mod in ("fastapi", "uvicorn", "httpx"):
    try:
        m = importlib.import_module(mod)
        print(f"  {mod:<8} {getattr(m, '__version__', 'unknown')}")
    except ImportError:
        missing.append(mod)
if missing:
    print("MISSING:" + ",".join(missing))
    sys.exit(3)
'@

$ErrorActionPreference = 'Continue'
$depOutput = $checkScript | & $python - 2>&1
$depExit = $LASTEXITCODE
if ($Verbose_ -or $depExit -ne 0) { $depOutput | ForEach-Object { Write-Line ([string]$_) } }

if ($depExit -ne 0) {
    Write-Warn 'Dependencies missing -- installing from requirements.txt'
    & $python -m pip install -r (Join-Path $root 'requirements.txt') 2>&1 |
        ForEach-Object { Write-Line ([string]$_) }
    if ($LASTEXITCODE -ne 0) {
        Write-Err 'pip install failed. Install manually: python -m pip install -r requirements.txt'
        exit 1
    }
    $depOutput = $checkScript | & $python - 2>&1
    if ($LASTEXITCODE -ne 0) { Write-Err 'Dependencies still unavailable after install.'; exit 1 }
    if ($Verbose_) { $depOutput | ForEach-Object { Write-Line ([string]$_) } }
}
Write-Ok 'Dependencies ready (fastapi, uvicorn, httpx)'

$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------------------
# 4. Load user-scoped provider credentials when the process has none.
# ---------------------------------------------------------------------------
foreach ($name in @('CODEX_GATEWAY_API_KEY', 'AGENTROUTER_API_KEY', 'XINGCHI_API_KEY',
                    'XINGCHI_ANTHROPIC_API_KEY', 'FREEGG_API_KEY', 'EXOSAI_API_KEY', 'OPENMINDS_API_KEY', 'TURBOROUTER_API_KEY')) {
    $val = [Environment]::GetEnvironmentVariable($name)
    if ([string]::IsNullOrWhiteSpace($val)) {
        $val = [Environment]::GetEnvironmentVariable($name, 'User')
        if (-not [string]::IsNullOrWhiteSpace($val)) {
            Set-Item -Path "Env:$name" -Value $val
        }
    }
}

# ---------------------------------------------------------------------------
# 5. Start uvicorn on loopback only
# ---------------------------------------------------------------------------
if ($Verbose_) { $env:PROXY_VERBOSE = '1' }
$env:PYTHONIOENCODING = 'utf-8:replace'

try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch { }

if ($Mode -eq 'combined') { $env:CHAT_PROXY_PORT = "$Port" } else { $env:PROXY_PORT = "$Port" }

# Use the worker's configuration and formatter, not another copy of the banner.
$summaryScript = @'
import sys
import proxy

proxy.print_startup_summary(
    mode=sys.argv[1], host=sys.argv[2], port=int(sys.argv[3]),
    log_path=None if sys.argv[4] == '-' else sys.argv[4], control=sys.argv[5],
    terminal_width=int(sys.argv[6]), terminal_color=sys.argv[7] == '1',
)
'@
$summaryLog = if ($Service -or $Background) { Join-Path $root 'logs\proxy.log' } else { '-' }
$summaryControl = if ($Background) { 'background supervisor' } else { 'Ctrl+C' }
$summaryWidth = 0
if (-not $Service -and -not [Console]::IsOutputRedirected -and $env:TERM -ne 'dumb') {
    $summaryWidth = [Console]::WindowWidth
}
$summaryColor = if ($summaryWidth -gt 0 -and $Host.UI.SupportsVirtualTerminal -and
                    $null -eq [Environment]::GetEnvironmentVariable('NO_COLOR')) { '1' } else { '0' }
if ($Service -or $Background) {
    $summaryScript | & $python - $Mode $BindHost $Port $summaryLog $summaryControl $summaryWidth $summaryColor |
        ForEach-Object {
            $line = [string]$_
            if ($script:LogPath) { Write-Line $line } else { Write-Host $line }
        }
    if ($LASTEXITCODE -ne 0) {
        Write-Err 'Cannot read the proxy configuration. Correct its settings before starting.'
        exit 1
    }
}

function Stop-OwnUvicorn {
    $childName = Split-Path -Leaf $python
    $kids = @()
    try {
        $kids = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $PID" -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -eq $childName })
    } catch { }
    foreach ($kid in $kids) {
        Write-Warn "stopping leftover uvicorn (PID $($kid.ProcessId))"
        Stop-Process -Id $kid.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-Uvicorn {
    param([int]$OnPort, [string]$OnHost = '127.0.0.1')
    $savedPreference = $ErrorActionPreference
    $savedSummaryFlag = [Environment]::GetEnvironmentVariable('PROXY_SUPPRESS_STARTUP_SUMMARY')
    $ErrorActionPreference = 'Continue'
    $script:LastUvicornExit = $null
    try {
        $env:PROXY_SUPPRESS_STARTUP_SUMMARY = '1'
        if ($Service) {
            & $python -m uvicorn $appModule --host $OnHost --port $OnPort --timeout-keep-alive 600 --timeout-graceful-shutdown 5 --log-level warning --no-access-log 2>&1 |
                ForEach-Object { Write-Line ([string]$_) }
        } else {
            $entryScript = if ($Mode -eq 'combined') { 'chat_proxy.py' } else { 'proxy.py' }
            $workerArgs = @((Join-Path $root $entryScript), '--host', $OnHost, '--port', [string]$OnPort)
            if ($NoDashboard) { $workerArgs += '--no-dashboard' }
            # Keep the console handles attached so Python can own keyboard input.
            & $python @workerArgs
        }
        $script:LastUvicornExit = $LASTEXITCODE
    } finally {
        [Environment]::SetEnvironmentVariable('PROXY_SUPPRESS_STARTUP_SUMMARY', $savedSummaryFlag)
        $ErrorActionPreference = $savedPreference
        Stop-OwnUvicorn
    }
}

if ($Background) {
    $pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
    if (-not (Test-Path $pythonw)) {
        $pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
    }
    $serviceScript = Join-Path $root 'service.py'
    if (-not $pythonw -or -not (Test-Path $serviceScript)) {
        Write-Err 'pythonw.exe or service.py not found for -Background mode.'
        exit 1
    }
    $svcArgs = "`"$serviceScript`" --mode $Mode --host `"$BindHost`" --port $Port --max-log-kb $MaxLogKB"
    if ($Verbose_) { $svcArgs += ' --verbose' }
    Start-Process -FilePath $pythonw -ArgumentList $svcArgs -WorkingDirectory $root -WindowStyle Hidden
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 300
        if (Test-OurProxy -OnPort $Port -OnHost $BindHost) { $ready = $true; break }
    }
    if ($ready) {
        Write-Ok "Background proxy is ready on port $Port. See logs\proxy.log."
    } else {
        Write-Warn 'The background proxy has not passed the health check yet. See logs\proxy.log.'
    }
    exit 0
}

if ($Service) {
    $backoff = 5
    while ($true) {
        $runStart = [System.Diagnostics.Stopwatch]::StartNew()
        Write-Step 'Supervisor: starting proxy under supervision...'
        Invoke-Uvicorn -OnPort $Port -OnHost $BindHost
        $runStart.Stop()
        $ranForSec = $runStart.Elapsed.TotalSeconds

        if ($ranForSec -ge 30) { $backoff = 5 }

        Write-Warn "Proxy exited (code: $script:LastUvicornExit) after $([math]::Round($ranForSec, 1))s. Restarting in ${backoff}s..."
        Start-Sleep -Seconds $backoff
        $backoff = [math]::Min($backoff * 2, 60)
    }
} else {
    try {
        Invoke-Uvicorn -OnPort $Port -OnHost $BindHost
    } finally {
        Write-Ok 'Proxy stopped.'
    }
    if ($null -ne $script:LastUvicornExit -and $script:LastUvicornExit -ne 0) {
        exit $script:LastUvicornExit
    }
}
