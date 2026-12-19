# Zestaw narzędzi VS Code + `npm`/`npx` (bez praw administratora)

Kiedy dział IT blokuje instalację sterowników ODBC (np. SQLite ODBC) i aplikacji desktopowych (DBeaver, pgAdmin), połączenie **VS Code + rozszerzenia + `npm`/`npx` + Python `.venv`** pozwala obejść niemal wszystkie te ograniczenia bez uprawnień administratora.

## 1. Rozszerzenia VS Code (`.vscode/extensions.json`)

Po otwarciu folderu `pbi-development` w VS Code kliknij **Install All** na powiadomieniu o polecanych rozszerzeniach:

| Rozszerzenie | Co zastępuje / daje bez praw admina |
| :--- | :--- |
| **SQLite Viewer** (`qwtel.sqlite-viewer`) | Natychmiastowy podgląd `data/02_staging/warehouse.sqlite` (filtrowanie, sortowanie, przegląd tabel) bez instalowania DB Browser for SQLite. |
| **SQLTools + PostgreSQL + SQLite drivers** (`mtxr.sqltools*`) | Pełny klient SQL do **PostgreSQL** i lokalnego **SQLite** wprost w VS Code (zastępuje DBeaver / pgAdmin; używa Node.js, bez sterowników ODBC!). |
| **Excel Viewer** (`grapecity.gc-excelviewer`) | Podgląd plików `.xlsx` i `.csv` w VS Code **bez blokowania pliku przez MS Excel** (koniec z błędami `PermissionError` przy `pbi run`!). |
| **Rainbow CSV** (`mechatroner.rainbow-csv`) | Kolorowanie kolumn w plikach `;` CSV i szybkie zapytania RBQL na plikach CSV. |
| **YAML** (`redhat.vscode-yaml`) | Autouzupełnianie i walidacja na żywo w `app/recipes/*.yaml` i `app/reports/*/pipelines/*.yaml` dzięki automatycznie podpiętemu `app/schemas/pipeline.schema.json` (regeneruj przez `pbi schema` po dodaniu pluginu). |
| **Python + Debugpy + Ruff** (`ms-python.python`, `ms-python.debugpy`, `charliermarsh.ruff`) | Automatyczne korzystanie z `.venv`, instalacja i debugowanie CLI przez `F5` (`.vscode/launch.json`), uruchamianie testów i formatowanie kodu. |
| **Markdown Preview Mermaid** (`bierner.markdown-mermaid`) | Podgląd diagramów schematu gwiazdy i przepływu danych w plikach `.md`. |
| **TMDL** (`analysis-services.TMDL`) | Podświetlanie składni modeli semantycznych Power BI (na przyszłość dla `.pbip`). |

## 2. Debugowanie i instalacja CLI z VS Code (`.vscode/launch.json`)

Otwórz panel **Run and Debug** (`Ctrl+Shift+D`), wybierz konfigurację i naciśnij **`F5`**:
- **`pbi: install / reinstall CLI (postgres + dev)`** — uruchamia `pip install -e ".[postgres,dev]"` w zintegrowanym terminalu,
- **`pbi: install CLI + SharePoint Graph (...)`** — doinstalowuje też `msal` i `httpx` pod `pbi auth login`,
- **`pbi: debug run pipeline`**, **`pbi: debug transform external file`**, **`pbi: debug join`**, **`pbi: debug flow run daily-bi`**, **`pbi: debug auth login`** — debugowanie CLI z breakpointami w `app/src/pbi_cli/`, `app/extensions/` i `app/reports/*/pipelines/transforms.py`,
- **`pytest: debug current test file`** / **`pytest: debug all tests`** — debugowanie testów krok po kroku.

## 3. Gotowe zadania w VS Code (`.vscode/tasks.json`)

Naciśnij `Ctrl+Shift+P` → **Tasks: Run Task**, aby kliknięciem uruchomić:
- `pbi: doctor`, `pbi: validate --all`, `pbi: run --all`
- `pbi: transform external file` (z pytaniem o ścieżkę pliku i nazwę przepisu)
- `pbi: db tables (warehouse.sqlite)`
- `pbi: db export ALL to Excel + CSV (for Power BI)`
- `pbi: db export ALL to single multi-sheet Excel workbook` (cały model SQLite do **jednego** pliku `.xlsx`, gdzie każdy arkusz ma nazwaną tabelę Excela dla Power BI!)
- `pbi: regenerate VS Code YAML schema`

## 3. Raporty jakości danych HTML (`pbi profile`) — 100% offline

Zamiast instalować ciężkie narzędzia do profilowania:

```powershell
pbi profile data/samples/external-orders/raw_orders_2026_03.xlsx --skip-rows 2
pbi profile data/02_staging/warehouse.sqlite
```

Wygenerowany plik `.html` (domyślnie w `data/02_staging/profile_*.html`) działa całkowicie offline — otwórz go w Edge/Chrome lub w VS Code (*Simple Browser*) i wyślij np. analitykowi biznesowemu jako raport braków/duplikatów.

## 4. Co dodatkowo otwiera działające `npm` / `npx`

Bez instalacji jako admin możesz uruchamiać jednorazowe narzędzia przez `npx`:

- **Formatowanie plików SQL (PostgreSQL / SQLite):**
  ```powershell
  npx --yes sql-formatter -l postgresql -o reports/my-report/pipelines/sql/main.sql reports/my-report/pipelines/sql/main.sql
  ```
- **Formatowanie YAML / Markdown / JSON:**
  ```powershell
  npx --yes prettier --write "recipes/**/*.yaml" "docs/**/*.md"
  ```
- **Eksport diagramów architektury / schematu gwiazdy (Mermaid → PNG/SVG) do dokumentacji:**
  ```powershell
  npx --yes @mermaid-js/mermaid-cli -i docs/model.mmd -o docs/model.png
  ```
- **Serwery MCP dla agenta AI (przez `npx`, zero instalacji sterowników):**
  - Możesz podpiąć lekki serwer MCP dla **PostgreSQL** (`@modelcontextprotocol/server-postgres` w trybie read-only) lub **SQLite** do konfiguracji MCP agenta, dzięki czemu agent bezpośrednio sprawdzi schemat tabel w bazie i napisze idealne zapytania SQL pod raport Power BI.
- **Własne wizualizacje Power BI (`pbiviz`):** jeśli kiedyś będziesz potrzebować niestandardowej wizualizacji w Power BI, działające `npm` pozwala od razu użyć `npx powerbi-visuals-tools`.
