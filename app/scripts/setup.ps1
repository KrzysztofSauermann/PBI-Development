<#
.SYNOPSIS
    Jednorazowy setup środowiska `pbi-development` na Windows (PowerShell).
.EXAMPLE
    .\app\scripts\setup.ps1
    .\app\scripts\setup.ps1 -Python "py -3.12"
#>
param(
    [string]$Python = "",
    [switch]$WithSharePointGraph
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $RepoRoot

function Resolve-PythonCommand {
    if ($Python) { return $Python }
    foreach ($ver in @("-3.13", "-3.12", "-3.14", "-3.11")) {
        if (Get-Command py -ErrorAction SilentlyContinue) {
            & py $ver --version *> $null
            if ($LASTEXITCODE -eq 0) { return "py $ver" }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        return "python"
    }
    throw "Nie znaleziono Pythona 3.11+. Zainstaluj z https://www.python.org/downloads/ (zaznacz 'py launcher' i PATH)."
}

$pyCmd = Resolve-PythonCommand
Write-Host "Używany Python: $pyCmd" -ForegroundColor Cyan

if (-not (Test-Path ".venv")) {
    Write-Host "Tworzenie .venv..." -ForegroundColor Cyan
    $parts = $pyCmd -split " "
    if ($parts.Length -eq 2) {
        & $parts[0] $parts[1] -m venv .venv
    } else {
        & $parts[0] -m venv .venv
    }
    if ($LASTEXITCODE -ne 0) { throw "Nie udało się utworzyć .venv." }
}

$venvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$venvPbi = Join-Path $RepoRoot ".venv\Scripts\pbi.exe"

Write-Host "Aktualizacja pip i instalacja pakietu (postgres + dev)..." -ForegroundColor Cyan
& $venvPython -m pip install --upgrade pip
$extras = if ($WithSharePointGraph) { "postgres,sharepoint,dev" } else { "postgres,dev" }
& $venvPython -m pip install -e ".[$extras]"
if ($LASTEXITCODE -ne 0) { throw "Instalacja pakietu nie powiodła się." }

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Utworzono .env na podstawie .env.example — uzupełnij SHAREPOINT_SYNC_DIR i DB_POSTGRES_URL." -ForegroundColor Yellow
}

$env:PYTHONUTF8 = "1"
Write-Host "`nSprawdzenie środowiska (pbi doctor):" -ForegroundColor Green
& $venvPbi doctor

Write-Host "`nGotowe! Aby aktywować środowisko w tej sesji, uruchom:" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\Activate.ps1"
