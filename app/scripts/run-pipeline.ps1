<#
.SYNOPSIS
    Uruchamia pipeline `pbi` na Windows z zapisem logu do `logs/`.
    Przystosowany do Harmonogramu zadań Windows (Task Scheduler) oraz ręcznego uruchamiania.
.EXAMPLE
    .\app\scripts\run-pipeline.ps1 -Pipeline sales-demo
    .\app\scripts\run-pipeline.ps1 -All
    .\app\scripts\run-pipeline.ps1 -Pipeline shared/dim_calendar -ExtraArgs @("--param", "end_date=2028-12-31")
#>
param(
    [string]$Pipeline = "",
    [switch]$All,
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
if (-not $All -and -not $Pipeline) {
    throw "Podaj -Pipeline <nazwa> lub -All."
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$label = if ($All) { "all" } else { $Pipeline -replace "[^A-Za-z0-9_-]", "_" }
$logFile = Join-Path $LogDir "${timestamp}_${label}.log"

$cliArgs = @("run")
if ($All) {
    $cliArgs += "--all"
} else {
    $cliArgs += $Pipeline
}
if ($ExtraArgs.Count -gt 0) {
    $cliArgs += $ExtraArgs
}

Push-Location $RepoRoot
try {
    "=== Start: $(Get-Date -Format o) | Args: $($cliArgs -join ' ') ===" | Out-File -FilePath $logFile -Encoding utf8
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $PbiExe @cliArgs 2>&1 | Tee-Object -FilePath $logFile -Append
    $exitCode = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    "=== End: $(Get-Date -Format o) | ExitCode: $exitCode ===" | Out-File -FilePath $logFile -Append -Encoding utf8
} finally {
    Pop-Location
}

exit $exitCode
