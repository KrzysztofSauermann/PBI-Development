<#
.SYNOPSIS
    Uruchamia lokalny workflow CI/CD (`pbi flow run <nazwa>`) z logiem w `logs/`.
    Przystosowany do Harmonogramu zadań Windows (Task Scheduler) oraz ręcznego uruchamiania.
.EXAMPLE
    .\app\scripts\run-flow.ps1 -Flow daily-bi
    .\app\scripts\run-flow.ps1 -Flow local-ci
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$Flow,
    [string[]]$ExtraArgs = @()
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"

$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$PbiExe = Join-Path $RepoRoot ".venv\Scripts\pbi.exe"
$LogDir = Join-Path $RepoRoot "logs"

if (-not (Test-Path $PbiExe)) {
    throw "Nie znaleziono $PbiExe. Najpierw uruchom .\scripts\setup.ps1."
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$label = $Flow -replace "[^A-Za-z0-9_-]", "_"
$logFile = Join-Path $LogDir "${timestamp}_flow_${label}.log"

$cliArgs = @("flow", "run", $Flow)
if ($ExtraArgs.Count -gt 0) {
    $cliArgs += $ExtraArgs
}

Push-Location $RepoRoot
try {
    "=== Start flow: $(Get-Date -Format o) | Args: $($cliArgs -join ' ') ===" | Out-File -FilePath $logFile -Encoding utf8
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $PbiExe @cliArgs 2>&1 | Tee-Object -FilePath $logFile -Append
    $exitCode = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    "=== End flow: $(Get-Date -Format o) | ExitCode: $exitCode ===" | Out-File -FilePath $logFile -Append -Encoding utf8
} finally {
    Pop-Location
}

exit $exitCode
