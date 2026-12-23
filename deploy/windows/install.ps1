# SPDX-License-Identifier: AGPL-3.0-or-later
<#
.SYNOPSIS
  Install browser-rd agent on Windows 10/11 for the current user (scheduled task at logon).
.DESCRIPTION
  Checks Python 3.10+, installs requirements, and registers a logon scheduled task.
  The agent listens on 127.0.0.1:8797 by default. Pass -Lan to bind 0.0.0.0
  (plain HTTP; only use on a trusted network or behind an HTTPS tunnel).
#>
param(
  [int]$Port = 8797,
  [switch]$Lan,
  [switch]$NoConfirm,
  [switch]$Files,
  [switch]$Audit,
  [switch]$Ipv6,
  [ValidateSet("auto","x11","wayland","win")][string]$Backend = "auto",
  [string]$Id = $env:COMPUTERNAME,
  [string]$Name = $env:COMPUTERNAME
)
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

function Find-Python {
  foreach ($c in @("python", "py")) {
    try {
      $v = & $c --version 2>&1
      if ($v -match "Python 3\.(1[0-9]|[2-9][0-9])") { return $c }
    } catch {}
  }
  throw "Python 3.10+ not found in PATH. Install it from https://www.python.org/downloads/"
}
$py = Find-Python
Write-Host "Using $py: $(& $py --version)"
& $py -m pip install --quiet --user -r "$Here\requirements.txt"

$tokenDir = Join-Path $env:USERPROFILE ".config\rd-agent"
New-Item -ItemType Directory -Force -Path $tokenDir | Out-Null
$tokenFile = Join-Path $tokenDir "token"
if (-not (Test-Path $tokenFile)) {
  $tok = & $py -c "import secrets; print(secrets.token_urlsafe(24))"
  Set-Content -Path $tokenFile -Value $tok -NoNewline -Encoding ASCII
}
Write-Host "Token file: $tokenFile (use 'agent.py --print-url' to print a URL with token)"

$agentArgs = "`"$Here\agent.py`" --port $Port --id `"$Id`" --name `"$Name`" --token-file `"$tokenFile`""
if ($Lan) { $agentArgs += " --lan" }
if ($NoConfirm) { $agentArgs += " --no-confirm" }
if ($Files) { $agentArgs += " --files" }
if ($Audit) { $agentArgs += " --audit" }
if ($Ipv6) { $agentArgs += " --ipv6" }
if ($Backend -ne "auto") { $agentArgs += " --backend $Backend" }

$action = New-ScheduledTaskAction -Execute (Get-Command $py).Source -Argument $agentArgs -WorkingDirectory $Here
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
Register-ScheduledTask -TaskName "browser-rd" -Action $action -Trigger $trigger `
  -Principal $principal -Description "browser-rd remote desktop agent" -Force | Out-Null
Start-ScheduledTask -TaskName "browser-rd"
Write-Host "Scheduled task 'browser-rd' installed. Check Task Scheduler / agent log for status."
