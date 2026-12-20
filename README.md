# pbi-development

Środowisko i rozszerzalne narzędzie CLI (`pbi`) do powtarzalnego przygotowywania danych wejściowych i raportów **Power BI** (Excel, CSV, SQLite, SharePoint Online przez OneDrive `local_sync`, PostgreSQL) wraz ze skillami, instrukcjami i promptami dla **GitHub Copilot (VS Code)** oraz Antigravity.

**Docelowy stos:** Windows (PowerShell, lokalne CI/CD `pbi flow`) · lokalne pliki Excel/CSV/SQLite (+ opcjonalnie PostgreSQL i SharePoint `local_sync`/DPAPI) · **`.pbip` (TMDL + PBIR) dla agentów → eksport/publikacja z Power BI Desktop (`.pbix`/Service)** · Polars.

> **Interaktywna prezentacja środowiska (11 slajdów ze schematem pracy, 100% offline + GitHub Pages):**
> - Online (GitHub Pages): **https://krzysztofsauermann.github.io/PBI-Development/**
> - Lokalnie: otwórz [`docs/index.html`](docs/index.html) (`start docs\index.html` na Windows lub `open docs/index.html` na macOS).

## Struktura projektu (`app/` vs `data/`)

Architektura rozdziela wyraźnie **część aplikacyjną (`app/`)** od **części danych (`data/`)**:

```text
pbi-development/
├── app/                             # === CZĘŚĆ APLIKACYJNA (kod, definicje, automatyzacja, testy) ===
│   ├── src/pbi_cli/                 # Kod źródłowy narzędzia CLI `pbi`
│   ├── extensions/                  # Automatycznie ładowane pluginy projektu (bez edycji rdzenia CLI)
│   ├── recipes/                     # Przepisy przeróbki zewnętrznych plików (`pbi transform`)
│   ├── reports/<nazwa-raportu>/     # Oddzielny katalog raportu (pbip/ TMDL+PBIR, pbix/, pipelines/, PRD.md, CHANGELOG.md, docs/, opt. tests/)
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
├── docs/                            # Interaktywna prezentacja GitHub Pages (`index.html`), architektura (`architecture.md`) i VS Code/npm (`vscode-and-npm-toolkit.md`)
├── .agents/skills/                  # 15 skilli wyłącznie w projekcie (8 autorskich + 7 z skills.sh — dla GitHub Copilot i Antigravity)
├── .github/                         # GitHub Copilot (cienka delta copilot-instructions.md, instructions/, 6 prompts/, agents/, hooks/pbip-guard.json)
├── .vscode/                         # Polecane rozszerzenia, `search.exclude` (oszczędność tokenów), walidacja YAML, Tasks i `launch.json`
├── .githooks/                       # Lokalny hook `pre-commit` (sekrety + validate + ruff + `pbi pbip diff --strict`)
├── logs/                            # Action log (`actions.jsonl`), stałe statystyki (`tool_stats.json`), zrzuty diagnostyczne (`diagnostics/`) (gitignored)
├── AGENTS.md                        # Jedyne zwięzłe źródło prawdy dla agentów AI (GitHub Copilot i Antigravity; -68% tokenów/turę)
├── skills-lock.json                 # Rejestr źródeł i hashy skilli doinstalowanych z skills.sh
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
2. Wybierz konfigurację z listy i naciśnij **`F5`** (zestawienie wszystkich **14 trybów debuggera** i **20 zadań** znajduje się w sekcji **[Tryby uruchomieniowe — pełna instrukcja](#tryby-uruchomieniowe--pełna-instrukcja)** poniżej).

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

## Tryby uruchomieniowe — pełna instrukcja

W projekcie masz **3 sposoby uruchamiania**:
- **Run and Debug (`.vscode/launch.json`, skrót `Ctrl+Shift+D` → `F5`)** — uruchamia Pythona pod debuggerem (`debugpy`): zatrzymuje się na breakpointach, pozwala podglądać zmienne/DataFrame'y krok po kroku oraz zainstalować CLI bez wpisywania komend.
- **Tasks (`.vscode/tasks.json`, skrót `Ctrl+Shift+P` → `Tasks: Run Task`)** — szybkie uruchamianie codziennych operacji jednym kliknięciem (bez narzutu debuggera).
- **Terminal / Harmonogram zadań Windows** — bezpośrednie komendy `pbi ...` lub skrypty `.\app\scripts\run-flow.ps1` / `run-pipeline.ps1`.

### A. Wszystkie tryby w Run and Debug (`.vscode/launch.json`)

| Tryb w panelu Run and Debug | Co dokładnie uruchamia | Kiedy używać |
| :--- | :--- | :--- |
| **`pbi: run ALL local pipelines (domyślny — offline)`** | `pbi run --all --skip-missing` | **Domyślny tryb pierwszy od góry (`F5`):** uruchamia lokalnie wszystkie gotowe pipeline'y bez zewnętrznych baz/SharePointa i bezpiecznie pomija raporty, do których jeszcze nie wrzucono plików w `data/01_raw/`. |
| **`pbi: launch local Web UI (http://127.0.0.1:8765)`** | `pbi ui` | Uruchamia **100% lokalny panel przeglądarkowy** (tylko `127.0.0.1` + token CSRF): drag & drop plików do `data/01_raw/` i `data/mappings/`, podgląd `inspect`/`profile`, `transform`, kreator `join`, lokalny SQLite, `init`, ustawienia `.env` i SharePoint/DPAPI. |
| `pbi: install / reinstall CLI (postgres + dev)` | `python -m pip install -e ".[postgres,dev]"` | Pierwsza instalacja na świeżym komputerze lub po zmianach w `pyproject.toml` / strukturze pakietu. Instaluje core + PostgreSQL (`psycopg`, `sqlalchemy`) + `pytest` i `ruff`. |
| `pbi: install CLI + SharePoint Graph (postgres + sharepoint + dev)` | `python -m pip install -e ".[postgres,sharepoint,dev]"` | Gdy chcesz dodatkowo korzystać z logowania kontem Microsoft 365 (`pbi auth login`, SharePoint/Teams przez Graph API + Windows DPAPI). |
| `pbi: debug doctor` | `pbi doctor` | Diagnostyka środowiska (wersja Pythona, `.env`, `SHAREPOINT_SYNC_DIR`, załadowane pluginy, zainstalowane dodatki). |
| `pbi: debug run pipeline (wybierz nazwę)` | `pbi run <nazwa>` (pyta o nazwę, domyślnie `sales-demo`) | Debugowanie pipeline'u raportu lub wspólnego wymiaru (np. breakpoint w `app/reports/.../transforms.py` albo `runner.py`). |
| `pbi: debug transform external file (wybierz plik i przepis)` | `pbi transform <plik> --recipe <przepis>` (pyta o ścieżkę i przepis) | Debugowanie przeróbki zewnętrznego Excela/CSV, mapowania ID (`lookup`, `replace_when`) i kwarantanny. |
| `pbi: debug join (CSV + Excel demo)` | `pbi join` na `sales_2026_01.csv` + `products_map.xlsx` (`--how left`, wybór kolumn) | Szybki test i podgląd działania łączenia dwóch różnych źródeł z aliasowaniem kolumn i raportem niedopasowanych kluczy. |
| `pbi: debug flow run daily-bi` | `pbi flow run daily-bi` | Debugowanie całego 7-etapowego lokalnego przepływu BI (walidacja, kalendarz, demo, zewnętrzne zamówienia, join, eksport SQLite, profil HTML). |
| `pbi: debug flow run local-ci` | `pbi flow run local-ci` | Debugowanie lokalnej bramki CI (`validate` → `ruff` → `pytest`). |
| `pbi: debug db tables (warehouse.sqlite)` | `pbi db tables` | Podgląd tabel, widoków, liczby wierszy i indeksów w lokalnej bazie SQLite. |
| `pbi: debug auth login (Microsoft 365 + DPAPI)` | `pbi auth login` | Uruchomienie i debugowanie okna logowania Microsoft 365 oraz zapisu zaszyfrowanego tokenu w Windows DPAPI. |
| `pytest: debug current test file` | `pytest <aktualnie otwarty plik> -v` | Debugowanie tylko tego jednego pliku testowego, który masz właśnie otwarty w edytorze VS Code. |
| `pytest: debug all tests` | `pytest -v` | Uruchomienie i debugowanie całego zestawu testów w `app/tests/`. |

### B. Wszystkie zadania w `Tasks: Run Task` (`.vscode/tasks.json`)

| Zadanie (`Tasks: Run Task`) | Co robi |
| :--- | :--- |
| **`pbi: run --all (domyślny — lokalnie, pomija brakujące pliki)`** | **Zadanie domyślne (`Ctrl+Shift+B`):** uruchamia wszystkie gotowe pipeline'y lokalnie i pomija raporty bez wrzuconych plików w `data/01_raw/`. |
| `pbi: launch local Web UI (http://127.0.0.1:8765)` | Uruchamia lokalny panel operatora w przeglądarce (`pbi ui`, wyłącznie `127.0.0.1`). |
| `pbi: init new report (monorepo + .pbip)` | Pyta o nazwę raportu (np. `b2b-people`) i tworzy cały katalog w `app/reports/<nazwa>/` (z projektem `.pbip`, `pbix/`, `pipelines/` i folderem `data/01_raw/<nazwa>/`). |
| `pbi: doctor` | Sprawdza stan środowiska, `.env`, pluginy i pakiety opcjonalne. |
| `pbi: validate --all` | Waliduje składnię YAML (w tym duplikaty kluczy), zależności, hooki Pythona i projekty `.pbip` (TMDL+PBIR) bez modyfikowania danych. |
| `pbi: run --all (tryb ścisły — błąd przy braku pliku)` | Uruchamia wszystkie pipeline'y i zwraca błąd, jeśli któremukolwiek brakuje pliku wejściowego. |
| `pbi: transform external file` | Pyta o plik wejściowy i przepis z `app/recipes/`, przerabia plik i wypisuje raport zmian ID oraz lokalizację wyjść. |
| `pbi: db tables (warehouse.sqlite)` | Wyświetla tabelę wszystkich obiektów w lokalnym `data/02_staging/warehouse.sqlite`. |
| `pbi: db export ALL to Excel + CSV (for Power BI)` | Eksportuje każdą tabelę/widok z SQLite jako osobne pliki `.xlsx` i `.csv` do `data/03_curated/sqlite/`. |
| `pbi: db export ALL to single multi-sheet Excel workbook` | Eksportuje wszystkie tabele z SQLite do **jednego** pliku `data/03_curated/sqlite/pbi_model.xlsx` (każdy arkusz ma nazwaną tabelę Excela dla Power BI). |
| `pbi: regenerate VS Code YAML schema` | Regeneruje `app/schemas/pipeline.schema.json` (uruchom po dodaniu nowego pluginu w `app/extensions/`, aby odświeżyć podpowiedzi YAML w VS Code). |
| `pbi: flow run local-ci (validate + lint + pytest)` | Odpala lokalną bramkę jakości CI przed commitem. |
| `pbi: flow run daily-bi (end-to-end automation)` | Odpala pełny lokalny obieg BI generujący wszystkie przykładowe dane, bazę SQLite i raport HTML. |
| `pbi: auth login (Microsoft 365 browser + DPAPI)` | Otwiera okno logowania Microsoft 365 i zapisuje token zaszyfrowany przez Windows DPAPI. |
| `pbi: auth status` | Pokazuje status logowania Microsoft 365 i ścieżkę pliku DPAPI (bez wyświetlania sekretów). |
| `pbi: log tail (chronologiczny dziennik akcji)` | Pokazuje ostatnie 30 wywołań CLI/UI/hooków z `logs/actions/actions.jsonl` (bez sekretów). |
| `pbi: log stats (statystyki użycia i nieużywane narzędzia)` | Wyświetla stałe statystyki narzędzi (`tool_stats.json`), trend miesięczny i listę nigdy nieużywanych komend. |
| `pbi: log dump (zrzut diagnostyczny bez sekretów)` | Zapisuje zanonimizowany zrzut diagnostyczny (13-krokowe wymagania Windows, sonda E2E, błędy, logi) do `logs/diagnostics/`. |
| `pbi: e2e probe (opcjonalna diagnostyka Power BI Desktop E2E)` | Bezpieczna, tylko do odczytu sonda gotowości opcjonalnego E2E na Windowsie (`PBIDesktop.exe`, `AdomdClient.dll`, `msmdsrv`, WebView2 CDP). |
| `pytest: run test suite` | Uruchamia wszystkie testy (`pytest -v`; zadanie grupy *Test*). |

### C. Tryby i flagi wykonawcze CLI (terminal / YAML / Harmonogram zadań)

#### 1. Flagi uruchamiania (`pbi run`, `pbi transform`, `pbi flow`)
| Flaga / tryb | Znaczenie |
| :--- | :--- |
| `--skip-missing` | W `pbi run`: bezpiecznie pomija datasety/raporty, dla których użytkownik jeszcze nie wrzucił lokalnych plików wejściowych (zamiast przerywać cały przebieg błędem). |
| `--dry-run` | Pokazuje plan wykonania (jakie kroki/datasety i pliki wyjściowe powstaną) **bez czytania ani zapisywania danych**. |
| `--json` | Zwraca ustrukturyzowany JSON (`run`, `transform`, `inspect`, `pbip inspect`, `pbip diff`, `doctor`, `e2e`, `log`). Dla aktora `agent` JSON automatycznie minifikuje się w jedną linię (**-29% do -65% tokenów**). |
| `--compact` / `--pretty` / `--actor` | Globalne flagi CLI (`pbi --actor github-copilot ...`, `pbi --compact ...`): tagują wywołania w action logu i sterują minifikacją JSON. |
| `--param klucz=wartosc` (`-p`) | Nadpisuje parametry szablonów `{{klucz}}` w YAML bez edycji pliku (np. `--param end_date=2028-12-31`). |
| `--dataset nazwa` (`-d`) | W `pbi run`: uruchamia tylko wskazany dataset plus jego wymagane zależności (`depends_on`). |
| `--fail-fast` | W `pbi run`: zatrzymuje pipeline natychmiast na pierwszym błędzie zamiast kontynuować pozostałe niezależne datasety. |
| `--only id1,id2` | W `pbi flow run`: uruchamia wyłącznie wskazane kroki przepływu. |
| `--from-step id` | W `pbi flow run`: wznawia przerwany przepływ od konkretnego kroku (pomija wcześniejsze). |
| `pbi flow watch <folder>` | Tryb ciągłego nasłuchu folderu (np. zsynchronizowanego z OneDrive) — automatycznie odpala `--recipe` lub `--flow` po pojawieniu się nowego/zmienionego pliku. Dodanie `--once` wykonuje pojedynczy skan i kończy działanie (pod Harmonogram zadań), a `--process-existing` przetwarza też pliki już obecne w folderze. |

#### 2. Tryby logowania SharePoint i Microsoft Teams (`--auth` / `auth:`)
| Tryb | Jak działa | Kiedy wybrać |
| :--- | :--- | :--- |
| `local_sync` *(domyślny)* | Czyta pliki z folderu zsynchronizowanego lokalnie przez OneDrive (`SHAREPOINT_SYNC_DIR`). | Gdy nie masz rejestracji aplikacji w Entra ID lub chcesz działać od razu bez zgody IT (działa też dla plików z kanałów Teams po kliknięciu *Synchronizuj*). |
| `interactive` | Otwiera okno logowania Microsoft w przeglądarce (`pbi auth login`), szyfruje token w **Windows DPAPI** i później odświeża go cicho w tle. | Gdy masz dostęp do chmurowych plików SharePoint/Teams przypisanych do Twojego konta firmowego i skonfigurowane `SHAREPOINT_TENANT_ID` + `SHAREPOINT_CLIENT_ID`. |
| `device_code` | Logowanie delegowane kodem na `microsoft.com/devicelogin` (również zapis w Windows DPAPI). | Gdy przeglądarka lub lokalny port `http://localhost` są zablokowane. |
| `client_credentials` | Logowanie aplikacyjne bez okna przeglądarki (`SHAREPOINT_CLIENT_SECRET` + `Sites.Selected`). | Tylko dla dedykowanych kont serwisowych / serwerów bez interakcji użytkownika. |

#### 3. Tryby łączenia (`pbi join` / `op: join` — `--how` / `how:`)
| Tryb (`how`) | Wynik |
| :--- | :--- |
| `left` *(domyślny)* | Wszystkie wiersze z lewego źródła + dopasowane kolumny z prawego (`null` tam, gdzie brak dopasowania). |
| `right` | Wszystkie wiersze z prawego źródła + dopasowane z lewego (wspólny klucz jest automatycznie uzupełniany z prawej). |
| `inner` | Tylko wiersze obecne w **obu** źródłach jednocześnie. |
| `full` *(alias `outer`)* | Wszystkie wiersze z obu źródeł (dopasowane i niedopasowane z obu stron). |
| `semi` | Filtruje lewe źródło do wierszy, które **mają** dopasowanie w prawym (lista dozwolonych / *include filter*, bez doklejania kolumn). |
| `anti` | Filtruje lewe źródło do wierszy, które **nie mają** dopasowania w prawym (lista wykluczeń / *exclude filter* lub szukanie braków). |
| `cross` | Iloczyn kartezjański (każdy wiersz lewy z każdym prawym — bez klucza `--on`). |

#### 4. Tryby zapisu SQLite i obsługi mapowań (`lookup`)
- **SQLite `--if-exists` / `if_exists:`:** `replace` (nadpisuje tabelę transakcyjnie, nie ruszając pozostałych tabel w pliku), `append` (dopisuje nowe wiersze, np. kolejny miesiąc), `fail` (zatrzymuje błędem, jeśli tabela już istnieje).
- **Brak dopasowania w `lookup` (`on_missing:`):** `keep` (zostawia oryginalną wartość kolumny), `null` (wpisuje puste `null`), `default` (wpisuje `default_value`), `error` (przerywa błędem po ewentualnym zapisaniu `unmapped_output`).
- **Duplikaty kluczy w słowniku `lookup` (`on_duplicate:`):** `error` *(domyślny — chroni przed przypadkowym rozmnożeniem wierszy!)*, `first` (bierze pierwszy wpis), `last` (bierze ostatni wpis).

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
| `pbi doctor [--json]` | Krok po kroku sprawdza 13 wymagań środowiska i Windows (`.venv`, **rozszerzenia VS Code**, ustawienia Copilota, `.githooks`, PowerShell ExecutionPolicy/LanguageMode, długie ścieżki Windows, zapis + SQLite, loopback `127.0.0.1`, `.env`/`SHAREPOINT_SYNC_DIR`, DPAPI, proxy i walidację YAML/`.pbip`) — brakujące kroki zgłasza jako **nieblokujące ostrzeżenia (`WARN`) z instrukcją jak naprawić**. |
| `pbi list [pipelines\|recipes\|connectors\|transforms\|validators\|writers]` | Wyświetla wykryte pipeline'y, przepisy lub zarejestrowane komponenty. |
| `pbi inspect <plik> [--json]` | Szybki podgląd CSV/XLSX/Parquet/SQLite (arkusze, tabele Excela/SQLite, typy, nulle, próbka); tryb `--json` oszczędza ~65% tokenów u agentów. |
| `pbi profile <plik>` | Generuje offline'owy raport jakości danych HTML (otwierany w przeglądarce / VS Code). |
| `pbi ui [--port 8765] [--no-browser]` | Uruchamia 100% lokalny panel przeglądarkowy (`127.0.0.1`) z 6 zakładkami: pulpitem z paskiem wymagań środowiska i checklistą, drag & drop plików + `transform`, join/SQLite, nowym/adoptowanym raportem + uploadem pliku wymagań (PRD), `.env`/SharePoint/DPAPI oraz Dziennikiem akcji + **🩺 Zrzutem diagnostycznym**. |
| `pbi log tail\|stats\|dump\|clear` | Chronologiczny, lokalny action log (`logs/actions/actions.jsonl`, bez sekretów), stałe statystyki używanych i **nieużywanych** narzędzi (`tool_stats.json`) oraz **zrzut diagnostyczny (`pbi log dump`)** z 13-krokowym checkiem Windows, sondą E2E i zanonimizowanymi błędami/ścieżkami (`pbi log dump --stdout \| Set-Clipboard`). |
| `pbi e2e probe\|init\|launch\|dax\|ui\|checklist` | **Opcjonalne, nieblokujące** testy E2E dla lokalnego Power BI Desktop (Windows): sonda środowiska (`probe`), żywe testy miar DAX na otwartym `msmdsrv.exe` (`dax`, bez admina/ODBC), opcjonalny Playwright WebView2 CDP / `pywinauto` + diff screenshotów (`ui`, extra `.[e2e-playwright]` / `.[e2e-win]`) oraz zawsze dostępna offline ręczna checklista (`checklist`). |
| `pbi init <nazwa> [--from <path>] [--prd <plik>] [--requirements "..."]` | Tworzy nowy raport w `app/reports/<nazwa>/` (`.pbip`, `pbix/`, `pipelines/`, opcjonalne `PRD.md`, `CHANGELOG.md`, `docs/`, `data/01_raw/<nazwa>/`), **adoptuje istniejący raport (`--from`) z zachowaniem `lineageTag`/miar/stron** albo tworzy przepis (`--type recipe`). |
| `pbi pbip init\|inspect\|validate\|diff\|set-param\|add-table` | Obsługa projektów `.pbip` (TMDL + PBIR): podgląd tabel/miar/stron (`inspect --json`), walidacja TAB/JSON, **semantyczny diff i wykrywacz regresji (`diff`: `lineageTag`, zerwane wiązania wizuali, duplikaty DAX)**, zmiana `pDataRoot`, generowanie tabel TMDL. |
| `pbi transform <plik> --recipe <przepis> [--output <plik>] [--json]` | Przerabia wskazany zewnętrzny plik Excel/CSV (mapowanie ID, reguły, kwarantanna) i pokazuje raport zmian. |
| `pbi join <lewy> <prawy> --how left\|right\|inner\|full ...` | Łączy dwa źródła (Excel, CSV, Parquet, SQLite), wybiera wskazane kolumny i zapisuje do XLSX/CSV/Parquet/SQLite. |
| `pbi db import\|export\|query\|tables\|drop` | Import plików do lokalnego SQLite, zapytania/widoki SQL i eksport tabel do XLSX/CSV (lub jednego skoroszytu) dla Power BI. |
| `pbi flow list\|init\|run\|watch` | Lokalny odpowiednik CI/CD (`app/flows/*.yaml`) oraz watcher folderów dla automatycznego uruchamiania przepisów/flow. |
| `pbi auth login\|status\|logout` | Okno logowania Microsoft 365 z szyfrowaniem tokenu przez Windows DPAPI (do plików SharePoint i Teams). |
| `pbi sharepoint list\|download\|sites\|shared` | Przeglądanie/pobieranie plików z SharePoint i Teams (`local_sync` lub `interactive` z cache DPAPI). |
| `pbi diff <przed> <po> [--key kol1,kol2]` | Porównuje dwa pliki (kolumny, wiersze, konkretne zmiany wartości po kluczu). |
| `pbi schema` | Regeneruje `app/schemas/pipeline.schema.json` dla autouzupełniania YAML w VS Code. |
| `pbi validate <cel> \| --all` | Waliduje pipeline'y i przepisy YAML (wykrywa też duplikaty kluczy), zależności i hooki. |
| `pbi run <cel> \| --all [--dataset X] [--param k=v] [--dry-run] [--json]` | Uruchamia ETL, waliduje jakość danych i zapisuje wyjścia atomowo. |

## Git i pliki `.pbix`

Repozytorium Git jest zainicjalizowane na gałęzi `main`. Plik `.gitattributes` oznacza `*.pbix` i `*.xlsx` jako binarne, a `.gitignore` wyklucza `.env`, `*.dpapi`, `.venv/`, `data/` i `logs/`.

Aby włączyć lokalny hook `pre-commit` (automatycznie blokuje przypadkowe zacommitowanie `.env`/danych i uruchamia `pbi validate --all` + `ruff`) oraz zapisać pierwszy commit:

```powershell
git config core.hooksPath .githooks
git status
git add .
git commit -m "chore: initialize pbi-development workspace and CLI"
```

## Praca z GitHub Copilot w VS Code (Windows) i Antigravity

Środowisko agentowe jest skonfigurowane **wyłącznie w obrębie tego repozytorium** (bez globalnych instalacji w `~/` i bez symlinków, więc bezproblemowo klonuje się na firmowym Windowsie bez praw administratora):

- **Instrukcje główne (zoptymalizowane: -68% tokenów/turę):** [`AGENTS.md`](AGENTS.md) jako jedyne zwięzłe źródło prawdy + cienka delta [`.github/copilot-instructions.md`](.github/copilot-instructions.md) (bez duplikowania treści; `search.exclude` w `.vscode/settings.json` chroni kontekst przed indeksowaniem `docs/index.html`, `data/` i `logs/`).
- **Kluczowe zasady pracy agentów (w `AGENTS.md`):**
  - **Focus & zwięzłość:** idź prosto do celu bez zbędnych ulepszeń, o które użytkownik nie prosił; zwięzły język bez gadulstwa.
  - **UI/UX i styl wizualny:** jeśli raport ma już dostarczony **theme JSON i/lub background image** (w `StaticResources/` lub `docs/`) albo ma istniejący styl — agent korzysta z nich bez pytania; o styl pyta wyłącznie, gdy brakuje motywu.
  - **Higiena DAX:** zero duplikatów miarek, minimalna liczba miarek, dopasowanie nazewnictwa do raportu (lub pytanie z przykładami z innych raportów).
  - **Ciągłość sesji (`PRD.md` + `CHANGELOG.md`):** opcjonalne i nieblokujące — agent nie wymaga pełnego PRD przed startem, aktualizuje `PRD.md` w locie przy zmianie wymagań w trakcie prac i dopisuje zwięzłą historię sesji w `CHANGELOG.md`.
  - **Uczenie się:** pytanie o zapis wniosków jako skill wyłącznie po ukończeniu raportu lub dużej zmianie.
- **Instrukcje automatyczne wg edytowanych plików (`.github/instructions/`):**
  - `pbip-tmdl-pbir.instructions.md` — włącza się przy edycji `app/reports/**/pbip/**` (wcięcia TAB w TMDL, stabilne `lineageTag`, schemat gwiazdy, `pbi pbip validate`),
  - `pipelines-yaml.instructions.md` — przy plikach YAML (`app/{recipes,reports,shared,flows}/**/*.yaml`),
  - `python-cli.instructions.md` — przy kodzie Pythona w `app/**/*.py`.
- **6 gotowych komend `/` w czacie GitHub Copilot (`.github/prompts/`):**
  - `/new-report` — tworzy nowy raport (`pbi init`), wykorzystuje dostarczony brief/theme JSON lub dopytuje tylko o brakujące rzeczy, buduje pipeline i `.pbip`,
  - `/adopt-report` — adoptuje **istniejący, działający raport** (`.pbip` lub `.pbix`) przez `pbi init --from`, zapisuje czysty commit bazowy i pilnuje dotychczasowego stylu oraz `lineageTag`,
  - `/continue-report` — wznawia pracę nad raportem w kolejnej sesji z `PRD.md` + `CHANGELOG.md` (bez powtarzania zadanych pytań, elastycznie aktualizując wymagania w trakcie prac),
  - `/prepare-data` — analizuje zewnętrzne pliki Excel/CSV (`pbi inspect --json`) i przygotowuje powtarzalny `pbi transform` / `pbi join` / SQLite z audytem ID i kwarantanną,
  - `/review-pbip` — przeprowadza pełny audyt modelu `.pbip` (TMDL, DAX, układ stron PBIR),
  - `/local-checkpoint` — uruchamia `pbi flow run local-ci`, sprawdza `git status` pod kątem sekretów i robi lokalny commit.
- **Dedykowany profil agenta (`.github/agents/powerbi-dev.agent.md`):** w panelu Copilot Chat możesz wybrać agenta **Power BI Developer**.
- **Beztokenowe hooki strażnika `.pbip` (`.github/hooks/pbip-guard.json`):** `PostToolUse` i `Stop` automatycznie logują każdą edycję agenta w `app/reports/*/pbip/` i sprawdzają regresje (`lineageTag`, zerwane wiązania `visual.json` ↔ TMDL, TAB/JSON) do `logs/actions/actions.jsonl` i stałego `tool_stats.json` — **0 zużytych tokenów**, gdy nie ma błędów.
- **15 skilli w `.agents/skills/`** (odchudzone, rozłączne frontmattery `-49%` tokenów; automatycznie wykrywane przez GitHub Copilot i Antigravity):
  - **8 autorskich skilli projektu:** `power-bi-development`, `pbi-cli-workflows`, `pbi-joins-and-sqlite`, `excel-data-prep`, `python-data-engineering`, `sharepoint-integration`, `power-automate-flows`, `git-and-workspace-ops`,
  - **7 przeaudytowanych skilli z `skills.sh` (tryb `--copy`, zero symlinków, śledzone w `skills-lock.json`):** `powerbi-modeling`, `power-bi-dax-optimization`, `power-bi-model-design-review`, `power-bi-report-design-consultation` (`github/awesome-copilot`), `xlsx` (`anthropics/skills`, bez linuksowych skryptów LibreOffice), `verification-before-completion` i `systematic-debugging` (`obra/superpowers`).

**Szybka weryfikacja w VS Code na Windows:** uruchom `pbi doctor` (sprawdza 13 kroków gotowości; wbudowane rozszerzenia `github.copilot*` nie są zgłaszane jako brak), a w palecie poleceń (`Ctrl+Shift+P`) otwórz **`Chat: Open Customizations`** — zobaczysz tam `AGENTS.md`, 6 promptów `/`, agenta i 15 skilli z projektu. Pełny wizualny schemat pracy znajdziesz na slajdzie 2 w [`docs/index.html`](docs/index.html#slajd-2-workflow).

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
