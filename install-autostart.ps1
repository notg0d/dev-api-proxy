<#
    install-autostart.ps1 -- register a Windows scheduled task that starts the
    dev-api-proxy at logon.

    Semantics: LOGON autostart, not boot autostart. The task uses an
    Interactive principal and an at-logon trigger, so the proxy starts a few
    seconds after you log in and nothing runs while you are logged off.
    No elevation is needed.

    Usage:
      .\install-autostart.ps1
      .\install-autostart.ps1 -Mode combined
      .\install-autostart.ps1 -Mode responses -TaskName AgentRouterCodexProxy -Port 8789
      .\install-autostart.ps1 -WhatIf_        # show the plan, change nothing

    Remove it again with .\uninstall-autostart.ps1
#>

[CmdletBinding()]
param(
    [string]$TaskName = 'AgentRouterCodexProxy',
    [int]$Port = 8789,
    [ValidateSet('responses', 'combined')]
    [string]$Mode = 'combined',
    [int]$DelaySeconds = 8,
    [int]$MaxLogKB = 1024,
    [switch]$NoAutoUpdate,
    [switch]$WhatIf_
)

$ErrorActionPreference = 'Stop'

$root   = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $root 'service.py'
if ($Mode -eq 'combined') {
    if (-not $PSBoundParameters.ContainsKey('TaskName')) { $TaskName = 'AgentRouterCombinedProxy' }
}
if ($Port -lt 1 -or $Port -gt 65535) { throw 'Port must be between 1 and 65535.' }

if (-not (Test-Path $script)) {
    Write-Host "[fail ] service.py not found next to this script ($root)" -ForegroundColor Red
    exit 1
}

$account = "$env:USERDOMAIN\$env:USERNAME"

# Resolve GUI-subsystem pythonw.exe so Windows Task Scheduler never opens or
# flashes a console / Windows Terminal window when starting at logon.
$launcher = Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $launcher)) {
    $launcher = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
}
if (-not $launcher) {
    $pyCmd = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    if (-not $pyCmd) { $pyCmd = (Get-Command py.exe -ErrorAction SilentlyContinue).Source }
    if ($pyCmd) {
        $candidate = Join-Path (Split-Path -Parent $pyCmd) 'pythonw.exe'
        if (Test-Path $candidate) { $launcher = $candidate }
    }
}
if (-not $launcher -or -not (Test-Path $launcher)) {
    Write-Host '[fail ] pythonw.exe not found in .venv\Scripts or on PATH. Install Python 3.10+ first.' -ForegroundColor Red
    exit 1
}

$arguments = '"{0}" --mode {1} --port {2} --max-log-kb {3}' -f $script, $Mode, $Port, $MaxLogKB
if ($NoAutoUpdate) { $arguments += ' --no-auto-update' }
$healthUrl = "http://127.0.0.1:$Port/_health"

Write-Host ''
Write-Host '  dev-api-proxy | logon setup' -ForegroundColor Cyan
Write-Host ('  ' + ('-' * 72)) -ForegroundColor Cyan
Write-Host "    Task         $TaskName"
Write-Host "    Mode         $Mode"
Write-Host "    Account      $account"
Write-Host "    Trigger      At logon, after ${DelaySeconds}s"
Write-Host '    Logon        Interactive (runs only while signed in)'
Write-Host '    Window       Headless (pythonw.exe)'
Write-Host "    Listen       http://127.0.0.1:$Port (loopback only)"
Write-Host "    Health       $healthUrl"
Write-Host ''
Write-Host '  Scheduled task action' -ForegroundColor Cyan
Write-Host "    Program      $launcher"
Write-Host "    Arguments    $arguments"
Write-Host "    Directory    $root"
Write-Host ''

if ($WhatIf_) {
    Write-Host '[info ] Preview only (-WhatIf_). No task was registered or started.' -ForegroundColor Cyan
    exit 0
}

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "[warn ] a task named '$TaskName' already exists -- it will be replaced." -ForegroundColor Yellow
}

$action = New-ScheduledTaskAction -Execute $launcher -Argument $arguments -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$trigger.Delay = "PT${DelaySeconds}S"
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited

$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
                                         -DontStopIfGoingOnBatteries `
                                         -StartWhenAvailable `
                                         -RestartCount 3 `
                                         -RestartInterval (New-TimeSpan -Minutes 1) `
                                         -ExecutionTimeLimit ([TimeSpan]::Zero) `
                                         -MultipleInstances IgnoreNew
$settings.Hidden = $true

Register-ScheduledTask -TaskName $TaskName `
                       -Action $action `
                       -Trigger $trigger `
                       -Principal $principal `
                       -Settings $settings `
                       -Force | Out-Null

$verify = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
if ($verify) {
    Write-Host "[ ok  ] Registered scheduled task '$TaskName'." -ForegroundColor Green
    Write-Host '[start] Starting the proxy in the background.' -ForegroundColor Cyan
    Start-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 3

    # Check health
    try {
        $health = Invoke-RestMethod $healthUrl -TimeoutSec 5 -ErrorAction Stop
        $required = if ($Mode -eq 'combined') { @('responses', 'chat.completions') } else { @('responses') }
        $missing = @($required | Where-Object { $_ -notin $health.supported_apis })
        if ($health.proxy -in @('dev-api-proxy', 'agentrouter-codex-proxy', 'agentrouter-chat-proxy', 'agentrouter-llm-proxy', 'agentrouter-proxy') -and
            $health.status -eq 'ok' -and $health.listen -eq "127.0.0.1:$Port" -and $missing.Count -eq 0) {
            Write-Host "[ ok  ] Proxy is ready: $healthUrl" -ForegroundColor Green
        } else {
            Write-Host '[warn ] The listener does not match the requested proxy mode. Check logs/proxy.log.' -ForegroundColor Yellow
        }
    } catch {
        Write-Host '[warn ] The proxy has not passed the health check yet. See logs/proxy.log.' -ForegroundColor Yellow
    }
}
