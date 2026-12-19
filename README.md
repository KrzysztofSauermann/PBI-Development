# pbi-development

Środowisko i rozszerzalne narzędzie CLI (`pbi`) do powtarzalnego przygotowywania danych wejściowych dla raportów **Power BI** (Excel, CSV, SharePoint Online przez OneDrive `local_sync`, PostgreSQL) wraz ze skillami i regułami dla agenta Antigravity.

**Docelowy stos:** Windows (PowerShell, bez CI/CD) · PostgreSQL · SharePoint `local_sync` · `.pbix` w Git · wyjścia `xlsx`/`csv` · Polars.

## Struktura projektu (`app/` vs `data/`)

Architektura rozdziela wyraźnie **część aplikacyjną (`app/`)** od **części danych (`data/`)**:

```text
pbi-development/
├── app/                             # === CZĘŚĆ APLIKACYJNA (kod, definicje, automatyzacja, testy) ===
│   ├── src/pbi_cli/                 # Kod źródłowy narzędzia CLI `pbi`
│   ├── extensions/                  # Automatycznie ładowane pluginy projektu (bez edycji rdzenia CLI)
│   ├── recipes/                     # Przepisy przeróbki zewnętrznych plików (`pbi transform`)
│   ├── reports/<nazwa-raportu>/     # Oddzielny katalog dla każdego raportu (pbix/, pipelines/, README.md)
│   ├── shared/pipelines/            # Wspólne wymiary (np. dim_calendar.yaml)
│   ├── flows/                       # Lokalny odpowiednik CI/CD (`pbi flow run local-ci`, `daily-bi`)
│   ├── automations/power-automate/  # Opis i eksporty przepływów Power Automate
│   ├── scripts/                     # Skrypty Windows PowerShell (setup.ps1, run-pipeline.ps1, run-flow.ps1)
│   ├── schemas/                     # Schemat JSON (`pbi schema`) dla podpowiedzi YAML w VS Code
│   └── tests/                       # Testy automatyczne pytest
├── data/                            # === CZĘŚĆ DANYCH (wszystkie pliki danych w jednym miejscu) ===
│   ├── 01_raw/                      # Surowe pliki wejściowe (gitignored)
│   ├── 02_staging/                  # Przejściowe, kwarantanna, warehouse.sqlite, profile HTML (gitignored)
│   ├── 03_curated/                  # Gotowe tabele XLSX/CSV dla Power BI + _manifest.json (gitignored)
│   ├── mappings/                    # Słowniki mapowania ID (wersjonowane w Git)
│   └── samples/                     # Małe, syntetyczne pliki przykładowe (wersjonowane w Git)
├── docs/                            # Architektura (`architecture.md`) i narzędzia VS Code / npm (`vscode-and-npm-toolkit.md`)
├── .agents/skills/                  # 8 skilli (Power BI, Power Automate, SharePoint/Teams, Excel, Python, pbi CLI, joiny/SQLite, Git/infra)
├── .vscode/                         # Polecane rozszerzenia, walidacja YAML, Tasks i `launch.json` (debugger)
├── .githooks/                       # Lokalny hook `pre-commit` (blokada sekretów + walidacja + ruff)
├── logs/                            # Logi przebiegów (gitignored)
├── AGENTS.md                        # Rola specjalisty BI i reguły pracy (m.in. częste lokalne commity)
└── pyproject.toml
```

## Szybki start (Windows / PowerShell)

Wymagany jest **Python 3.11+** (przy instalacji zaznacz *py launcher* i *Add to PATH*).

```powershell
cd C:\repos\pbi-development

# Jednorazowy setup (tworzy .venv, instaluje pbi + postgres + dev, kopiuje .env.example -> .env)
.\app\scripts\setup.ps1

# Jeśli PowerShell blokuje wykonanie lokalnych skryptów:
# Set-ExecutionPolicy -Scope CurrentUser RemoteSigned

# Aktywacja środowiska w bieżącym oknie:
.\.venv\Scripts\Activate.ps1
```

Uzupełnij w pliku `.env`:
- `SHAREPOINT_SYNC_DIR` — ścieżka do zsynchronizowanego folderu OneDrive/SharePoint (np. `C:/Users/jan/Firma/BI - Dokumenty`),
- `DB_POSTGRES_URL` — connection string do PostgreSQL (`postgresql+psycopg://user:haslo@host:5432/baza`).

Następnie sprawdź środowisko i uruchom przykładowe pipeline'y (`dim_calendar` oraz `sales-demo`):

```powershell
pbi doctor
pbi list
pbi list recipes
pbi validate --all
pbi run --all

# Przeróbka zewnętrznego Excela (kaskadowe mapowanie ID + reguły + kwarantanna niezmapowanych):
pbi transform data/samples/external-orders/raw_orders_2026_03.xlsx --recipe external-orders --output data/03_curated/external-orders/orders_clean.xlsx

# Szybki join dwóch różnych źródeł (np. CSV + Excel) z wyborem kolumn:
pbi join data/samples/sales-demo/sales_2026_01.csv data/mappings/products_map.xlsx `
  --left-on SKU --right-on vendor_code --how left --as-strings `
  --left-cols "Nr zamówienia:order_id,SKU:vendor_sku,Kwota netto:amount" `
  --right-cols "canonical_sku,product_category:category" `
  --output data/03_curated/merged_sales.xlsx

# Praca z lokalnym SQLite (import plików → SQL → eksport do XLSX/CSV dla Power BI):
pbi db import "data/samples/sales-demo/sales_*.csv" --table raw_sales --sep ";" --as-strings --index sku
pbi db import data/mappings/products_map.xlsx --table dim_products --as-strings
pbi db tables
pbi db export --all --format both --output data/03_curated/sqlite
pbi db export --all --single-workbook data/03_curated/sqlite/pbi_model.xlsx

# Raport profilowania jakości danych HTML (100% offline, bez dodatkowych aplikacji):
pbi profile data/02_staging/warehouse.sqlite

# Lokalny odpowiednik CI/CD (walidacja + lint + testy, lub pełny daily-bi):
pbi flow run local-ci
pbi flow run daily-bi

# Obserwowanie folderu (np. zsynchronizowanego z OneDrive) i automatyczna przeróbka nowych plików:
pbi flow watch data/01_raw/inbox --recipe external-orders --pattern "*.xlsx"

# Logowanie kontem firmowym Microsoft 365 (okno przeglądarki + szyfrowanie tokenu w Windows DPAPI):
pbi auth login
pbi auth status
pbi sharepoint sites --search "Finanse"
pbi sharepoint shared --pattern "*.xlsx"
```

Wygenerowane pliki gotowe dla Power BI pojawią się w `data/03_curated/`:
- `shared/dim_calendar.xlsx` (tabela `dim_calendar`) i `.csv`
- `sales-demo/dim_product.xlsx` i `.csv`
- `sales-demo/fact_sales.csv` (`;`, UTF-8 BOM) i `.xlsx`
- `sales-demo/fact_budget.xlsx` (tabela `fact_budget`) i `.csv`
- `sales-demo/_manifest.json`

> **Uwaga:** przed uruchomieniem `pbi run` zamknij w Excelu pliki `.xlsx` z `data/03_curated/` — Windows blokuje otwarte skoroszyty przed nadpisaniem.

<details>
<summary>Alternatywnie: instalacja na macOS / Linux</summary>

```bash
/opt/homebrew/bin/python3 -m venv .venv   # wymagany Python 3.11+ (nie systemowy 3.9)
source .venv/bin/activate
pip install -e ".[postgres,dev]"
cp .env.example .env
```

</details>

## Podgląd wizualny testów i danych w VS Code (Windows)

Po uruchomieniu `.\app\scripts\setup.ps1` i otwarciu folderu `pbi-development` w VS Code możesz instalować, debugować, testować i oglądać wszystko wizualnie — bez zapamiętywania komend:

### 1. Instalacja i debugowanie CLI z debuggera VS Code (`.vscode/launch.json`)
1. Otwórz panel **Run and Debug** (`Ctrl+Shift+D`).
2. Z listy u góry wybierz konfigurację i naciśnij **`F5`**:
   - **`pbi: install / reinstall CLI (postgres + dev)`** — instaluje/odświeża pakiet `pbi` przez `pip install -e ".[postgres,dev]"`,
   - **`pbi: install CLI + SharePoint Graph (...)`** — doinstalowuje też obsługę `pbi auth login`,
   - **`pbi: debug transform external file`**, **`pbi: debug run pipeline`**, **`pbi: debug join`**, **`pbi: debug flow run daily-bi`** — uruchamiają CLI pod debuggerem (możesz stawiać breakpointy w `app/src/pbi_cli/`, `app/extensions/` i `transforms.py`),
   - **`pytest: debug current test file`** / **`pytest: debug all tests`** — debugowanie testów krok po kroku.

### 2. Wizualny panel testów (`pytest`)
1. Zainstaluj polecane rozszerzenia z `.vscode/extensions.json`: kliknij **Install All** w prawym dolnym rogu VS Code (albo naciśnij `Ctrl+Shift+X` → wpisz `@recommended` → kliknij ikonę chmurki *Install Workspace Recommended Extensions*).
2. Wskaż interpreter z `.venv`: naciśnij `Ctrl+Shift+P` → wpisz **Python: Select Interpreter** → wybierz `.\.venv\Scripts\python.exe`.
3. Kliknij ikonę **kolby laboratoryjnej (Testing)** na lewym pasku VS Code:
   - zobaczysz drzewko wszystkich testów z katalogu `app/tests/`,
   - kliknij **▶ (Run Tests)** u góry, aby zobaczyć zielone/czerwone statusy i czasy każdego testu (możesz też odpalać pojedyncze testy kliknięciem).

### 3. Klikalne uruchomienie lokalnego CI/CD i przepływu demo
Naciśnij `Ctrl+Shift+P` → wpisz **`Tasks: Run Task`** i wybierz:
- **`pbi: flow run local-ci (validate + lint + pytest)`** — uruchomi pełną lokalną bramkę CI i wyświetli kolorową tabelę wyników,
- **`pbi: flow run daily-bi (end-to-end automation)`** — uruchomi 7-etapowy przepływ (wygeneruje pliki demo w `data/` — zrób to raz na świeżej kopii Windows, żeby pojawiły się pliki do podglądu poniżej),
- **`pbi: transform external file`** — zapyta o plik i przepis (domyślne wartości zadziałają po wciśnięciu Enter) i pokaże audyt podmiany ID,
- **`pbi: auth login (Microsoft 365 browser + DPAPI)`** — otworzy okno logowania Microsoft i zapisze token w DPAPI.

### 4. Wizualny podgląd wygenerowanych danych (bez blokowania plików w Excelu)
Po uruchomieniu `pbi: flow run daily-bi` (lub `pbi flow run daily-bi`) otwórz pliki w VS Code lub przeglądarce:
- **Raport jakości danych HTML (karty metryk, paski braków, próbka tabel — 100% offline):**
  ```powershell
  start data\02_staging\profile_warehouse.html
  ```
- **Interaktywna baza SQLite (filtrowanie i sortowanie tabel):** kliknij `data/02_staging/warehouse.sqlite` w drzewie plików VS Code (otworzy się w **SQLite Viewer**).
- **Wygenerowane Excele i CSV (podgląd w **Excel Viewer** / **Rainbow CSV** bez blokady zapisu przez MS Excel):**
  - `data/03_curated/sqlite/pbi_model.xlsx` — wieloarkuszowy Excel z tabelami z SQLite (gotowy do podpięcia w Power BI Desktop),
  - `data/03_curated/external-orders/raw_orders_2026_03_clean.xlsx` — zewnętrzny Excel po kaskadowym mapowaniu ID i regułach warunkowych,
  - `data/02_staging/external-orders_unmapped_clients.xlsx` — plik kwarantanny z niezmapowanym klientem (`NEW-999`),
  - `data/03_curated/shared/dim_calendar.xlsx` oraz `data/03_curated/sales-demo/fact_sales.csv`.

## Automatyzacja na Windows (Harmonogram zadań / Task Scheduler)

Zamiast CI/CD w chmurze użyj wrapperów `app\scripts\run-pipeline.ps1` lub `app\scripts\run-flow.ps1`, które uruchamiają `.venv\Scripts\pbi.exe`, wymuszają UTF-8 i zapisują log do `logs\`:

```powershell
# Ręczny test:
.\app\scripts\run-pipeline.ps1 -Pipeline sales-demo
.\app\scripts\run-pipeline.ps1 -All
.\app\scripts\run-flow.ps1 -Flow daily-bi
```

W **Harmonogramie zadań Windows** (*Task Scheduler*) utwórz zadanie z akcją:
- **Program / skrypt:** `powershell.exe`
- **Argumenty:** `-NoProfile -ExecutionPolicy Bypass -File "C:\repos\pbi-development\app\scripts\run-flow.ps1" -Flow daily-bi`
- **Rozpocznij w:** `C:\repos\pbi-development`

## Najważniejsze komendy CLI

| Komenda | Opis |
| :--- | :--- |
| `pbi doctor` | Sprawdza Pythona, `.env`, `SHAREPOINT_SYNC_DIR`, pluginy i zainstalowane dodatki. |
| `pbi list [pipelines\|recipes\|connectors\|transforms\|validators\|writers]` | Wyświetla wykryte pipeline'y, przepisy lub zarejestrowane komponenty. |
| `pbi inspect <plik>` | Szybki podgląd CSV/XLSX/Parquet/SQLite (arkusze, tabele Excela/SQLite, typy, nulle, próbka). |
| `pbi profile <plik>` | Generuje offline'owy raport jakości danych HTML (otwierany w przeglądarce / VS Code). |
| `pbi init <nazwa> [--type report\|recipe] [--source local_file\|sharepoint\|database]` | Tworzy szkielet raportu w `reports/<nazwa>/` lub przepisu w `recipes/<nazwa>.yaml`. |
| `pbi transform <plik> --recipe <przepis> [--output <plik>]` | Przerabia wskazany zewnętrzny plik Excel/CSV (mapowanie ID, reguły, kwarantanna) i pokazuje audyt zmian. |
| `pbi join <lewy> <prawy> --how left\|right\|inner\|full ...` | Łączy dwa źródła (Excel, CSV, Parquet, SQLite), wybiera wskazane kolumny i zapisuje do XLSX/CSV/Parquet/SQLite. |
| `pbi db import\|export\|query\|tables\|drop` | Import plików do lokalnego SQLite, zapytania/widoki SQL i eksport tabel do XLSX/CSV (lub jednego skoroszytu) dla Power BI. |
| `pbi flow list\|init\|run\|watch` | Lokalny odpowiednik CI/CD (`flows/*.yaml`) oraz watcher folderów dla automatycznego uruchamiania przepisów/flow. |
| `pbi auth login\|status\|logout` | Okno logowania Microsoft 365 z szyfrowaniem tokenu przez Windows DPAPI (do plików SharePoint i Teams). |
| `pbi sharepoint list\|download\|sites\|shared` | Przeglądanie/pobieranie plików z SharePoint i Teams (`local_sync` lub `interactive` z cache DPAPI). |
| `pbi diff <przed> <po> [--key kol1,kol2]` | Porównuje dwa pliki (kolumny, wiersze, konkretne zmiany wartości po kluczu). |
| `pbi schema` | Regeneruje `schemas/pipeline.schema.json` dla autouzupełniania YAML w VS Code. |
| `pbi validate <cel> \| --all` | Waliduje pipeline'y i przepisy YAML (wykrywa też duplikaty kluczy), zależności i hooki. |
| `pbi run <cel> \| --all [--dataset X] [--param k=v] [--dry-run]` | Uruchamia ETL, waliduje jakość danych i zapisuje wyjścia atomowo. |

## Git i pliki `.pbix`

Repozytorium Git jest zainicjalizowane na gałęzi `main`. Plik `.gitattributes` oznacza `*.pbix` i `*.xlsx` jako binarne, a `.gitignore` wyklucza `.env`, `*.dpapi`, `.venv/`, `data/` i `logs/`.

Aby włączyć lokalny hook `pre-commit` (automatycznie blokuje przypadkowe zacommitowanie `.env`/danych i uruchamia `pbi validate --all` + `ruff`) oraz zapisać pierwszy commit:

```powershell
git config core.hooksPath .githooks
git status
git add .
git commit -m "chore: initialize pbi-development workspace and CLI"
```

## Jak korzystać ze skilli w Antigravity

Otwórz katalog `pbi-development` jako główny workspace. Antigravity automatycznie wykryje `AGENTS.md` oraz 8 skilli w `.agents/skills/` (w tym dedykowane runbooki `pbi-cli-workflows`, `pbi-joins-and-sqlite` i `git-and-workspace-ops`).

## VS Code + `npm` bez praw administratora

Konfiguracja `.vscode/` poleca rozszerzenia zastępujące aplikacje wymagające uprawnień admina (SQLite Viewer, SQLTools + PostgreSQL, Excel Viewer bez blokowania plików, autouzupełnianie YAML przez `schemas/pipeline.schema.json`, gotowe Tasks). Szczegóły oraz przydatne narzędzia `npx`: [docs/vscode-and-npm-toolkit.md](docs/vscode-and-npm-toolkit.md).

## Jak rozszerzać `pbi` CLI

1. **Logika jednego raportu:** edytuj `app/reports/<nazwa>/pipelines/transforms.py` i użyj `op: python` w `main.yaml`.
2. **Nowy komponent lub komenda CLI:** dodaj plik `.py` w `app/extensions/` (wzór: `app/extensions/pl_helpers.py`).
3. **Współdzielona paczka:** opublikuj pakiet z entry pointem `pbi_cli.plugins`.

Pełny opis architektury: [docs/architecture.md](docs/architecture.md).

## Testy i jakość kodu

```powershell
pytest
ruff check .
```
