# Architektura środowiska `pbi-development`

Dokument opisuje docelową konfigurację środowiska dla raportów **Power BI** na **Windows (bez CI/CD)** z bazą **PostgreSQL**, **SharePointem przez lokalną synchronizację OneDrive**, plikami **`.pbix` w Git**, wyjściami **`xlsx`/`csv`** oraz silnikiem **Polars**.

## 1. Podział architektury: `app/` (część aplikacyjna) vs `data/` (część danych)

Repozytorium jest wyraźnie rozdzielone na dwa główne katalogi:
- **`app/` (część aplikacyjna):** cały kod CLI (`app/src/pbi_cli/`), pluginy (`app/extensions/`), przepisy (`app/recipes/`), definicje raportów i `.pbix` (`app/reports/`), wspólne wymiary (`app/shared/`), lokalne CI/CD (`app/flows/`), Power Automate (`app/automations/`), skrypty PowerShell (`app/scripts/`), schemat YAML (`app/schemas/`) i testy (`app/tests/`).
- **`data/` (część danych):** wszystkie pliki danych w jednym miejscu — warstwy Medallion (`data/01_raw/`, `data/02_staging/`, `data/03_curated/` — gitignored) oraz wersjonowane słowniki (`data/mappings/`) i syntetyczne próbki (`data/samples/`).

## 2. Podział odpowiedzialności

| Warstwa | Narzędzie | Za co odpowiada |
| :--- | :--- | :--- |
| **Odbiór plików M365** | Power Automate + OneDrive (local sync) | Zbieranie załączników z maila i plików na SharePoint do `00_inbox/`, archiwizacja do `01_archive/`, automatyczna synchronizacja na dysk Windows. |
| **Uruchamianie** | Ręcznie (PowerShell), VS Code (`launch.json` / `tasks.json`), `pbi flow` lub **Harmonogram zadań Windows** (`app/scripts/run-flow.ps1`) | Powtarzalne odpalanie pipeline'ów i lokalnych przepływów CI/CD z zapisem logów do `logs/` (oraz `pbi flow watch`). |
| **Pobieranie i transformacja (ETL)** | `pbi` CLI (Python + **Polars** + YAML) | Czyszczenie „brudnych” Exceli/CSV, pobieranie z PostgreSQL, normalizacja polskich formatów, łączenie źródeł, walidacja jakości danych, atomowy zapis. |
| **Warstwy danych** | Medallion (`01_raw` → `02_staging` → `03_curated`) | Oddzielenie surowych plików od gotowych tabel `xlsx`/`csv` dla Power BI. |
| **Raport i model** | Power BI Desktop (**`.pbix`** w Git jako plik binarny) | Lekkie Power Query (parametr `pDataRoot`), schemat gwiazdy (`dim_*` / `fact_*`), jawne miary DAX, wizualizacje. |

## 2. Przepływ danych (Medallion)

```text
[Excel / CSV]             ──┐
[SharePoint (OneDrive)]   ──┼──► data/01_raw/ (surowe kopie, niemodyfikowane)
[PostgreSQL]              ──┘         │
                                      ▼  pbi run <raport> (lub scripts\run-pipeline.ps1)
                                data/02_staging/ (opcjonalne pośrednie)
                                      │
                                      ▼  checks (bramka jakości danych)
                                data/03_curated/<raport>/
                                  ├── dim_*.xlsx   (nazwana tabela Excela)
                                  ├── fact_*.csv   (UTF-8 BOM, separator `;`)
                                  ├── fact_*.xlsx  (opcjonalnie)
                                  └── _manifest.json (audyt: wiersze, typy, czas, testy)
                                      │
                                      ▼  Power BI Desktop / Gateway / OneDrive sync
                                reports/<raport>/pbix/<raport>.pbix
```

Jeśli którykolwiek test jakości o `severity: error` nie przejdzie, `pbi run` **przerywa zapis** — poprzedni poprawny plik w `03_curated/` pozostaje nienaruszony (zapis odbywa się atomowo przez plik `.tmp` + `os.replace`). Jeśli plik `.xlsx` jest akurat otwarty w Excelu, Windows go blokuje — CLI wyświetli czytelny komunikat bez psucia oryginału.

## 3. Wybór formatu wyjściowego (`xlsx` vs `csv`)

- **`xlsx` (nazwana tabela Excela, `table_name`)** — domyślny wybór dla wymiarów (`dim_*`) i mniejszych/średnich tabel faktów (do ~100–200 tys. wierszy; twardy limit Excela to 1 048 576 wierszy). Zachowuje typy dat/liczb i wygodnie otwiera się w Excelu. W Power Query łącz się zawsze przez `Kind = "Table"`.
- **`csv` (`separator: ";"`, `encoding: utf-8-sig`)** — domyślny wybór dla większych tabel faktów i eksportów z PostgreSQL. Otwiera się z polskimi znakami w polskim Excelu. **Uwaga dla Power Query:** Polars zapisuje kropkę `.` jako separator dziesiętny, więc w kroku `Table.TransformColumnTypes` przekazuj kulturę `"en-US"` oraz `Encoding = 65001` (gotowy snippet w `.agents/skills/power-bi-development/references/m-and-dax-patterns.md`).
- **`parquet`** — pozostaje w pełni obsługiwany jako opcja, gdy któraś tabela urośnie powyżej kilkuset tysięcy / milionów wierszy.

## 4. Scenariusze w praktyce

### A. Zewnętrzne pliki Excel / CSV, podmiana ID i przepisy (`pbi transform` + `recipes/`)
To najczęstszy scenariusz: dostajesz zewnętrzny Excel od dostawcy/partnera, który przed wpięciem do raportu Power BI wymaga oczyszczenia i zmapowania ID:
- **Słowniki mapowań** trzymaj w `mappings/*.xlsx` (lub bezpośrednio w PostgreSQL — `lookup` obsługuje oba źródła!).
- **Przepisy przeróbki plików** trzymaj w `recipes/*.yaml` (np. `recipes/external-orders.yaml`) i uruchamiaj na dowolnym nowym pliku jedną komendą:
  `pbi transform "C:\Downloads\zamowienia_03.xlsx" --recipe external-orders --output "data\03_curated\orders_03.xlsx"`
- **Kaskadowe mapowanie ID bez pisania kodu:**
  1. `normalize_text` / `replace_text` — czyszczenie kluczy (prefiksy, spacje, polskie znaki, dopełnianie zerami `pad_left`).
  2. `lookup` (krok 1) — dopasowanie po zewnętrznym ID z `mappings/*.xlsx` lub PostgreSQL (`normalize_keys: true`, ochrona `on_duplicate: error`, kolumna audytu `_client_match`).
  3. `lookup` (krok 2, `only_if_null: true`) — fallback po złożonych kolumnach np. `(customer_name, city)` z ignorowaniem polskich znaków (`strip_accents: true`).
  4. `replace_when` (`only_if_null: true`) — wielokryterialne reguły warunkowe (`all` = AND, `any` = OR, `not`, `icontains`, `istarts_with`, `regex`, `gte`/`between`, `then` lub `then_column`).
  5. `quarantine` — automatyczny eksport niezmapowanych rekordów (z licznikiem wystąpień `occurrence_count`) do `data/02_staging/*_unmapped.xlsx`, żeby dopisać brakujące pozycje do słownika i ponowić uruchomienie.
  6. `surrogate_key` — generowanie deterministycznego ID (`SHA-256`), gdy plik zewnętrzny nie ma klucza głównego.
- **Weryfikacja zmian:** `pbi diff przed.xlsx po.xlsx --key nr_zam` pokazuje dokładnie dodane/usunięte kolumny i zmienione wartości ID wiersz po wierszu.
- **Przed budową przepisu:** `pbi inspect plik.xlsx` pokazuje arkusze, nazwane tabele Excela, typy i nulle. Konektor `local_file` obsługuje glob (`sales_*.csv`), `cp1250`/`utf-8-sig`, `table_name`, `unmerge_cells: true`, `sheet_name: "*"` oraz `as_strings: true`.

### B. SharePoint Online (`local_sync` — domyślny)
- Zsynchronizuj bibliotekę dokumentów przez OneDrive na Windows i wpisz ścieżkę w `.env` jako `SHAREPOINT_SYNC_DIR` (np. `C:/Users/jan/Firma/BI - Dokumenty`).
- Zalecana struktura biblioteki na SharePoint:
  - `00_inbox/<raport>/` — tu biznes lub Power Automate wrzuca nowe pliki (włącz *Zawsze zachowuj na tym urządzeniu* w OneDrive, jeśli potrzebujesz pewności offline),
  - `01_archive/<raport>/YYYY/MM/` — kopie archiwalne ze znacznikiem czasu,
  - `02_curated_for_pbi/<raport>/` — opcjonalny cel wyjściowy (`path: "${SHAREPOINT_SYNC_DIR}/02_curated_for_pbi/..."`), gdy Power BI Service ma odświeżać się z chmury zamiast z dysku lokalnego,
  - `99_rejected/<raport>/` — pliki odrzucone.
- Konektor `sharepoint` i `pbi sharepoint list|download` używają `auth: local_sync` domyślnie (z opcjonalnym backupem do `data/01_raw/` przez `save_raw: true`). Jeśli w przyszłości firma udostępni aplikację Entra ID, wystarczy przełączyć `auth` na `device_code` lub `client_credentials` i doinstalować `.[sharepoint]`.

### C. Bazy danych: PostgreSQL oraz lokalna baza plikowa SQLite (bez instalacji serwera!)
- **PostgreSQL (zdalna baza):** connection string przechowuj w `.env` jako `DB_POSTGRES_URL=postgresql+psycopg://user:haslo@host:5432/baza`, a zapytania SQL w `reports/<raport>/pipelines/sql/*.sql` (`query_file`, parametry `:param_name`).
- **SQLite jako lokalny magazyn plikowy (`data/02_staging/warehouse.sqlite`):**
  - Nie wymaga instalacji żadnego serwera ani uprawnień administratora (`sqlite3` jest wbudowane w Pythona).
  - Writer `format: sqlite` zapisuje wiele tabel z Excela, CSV i PostgreSQL do **jednego pliku `.sqlite`** (z trybem `replace`/`append`/`fail` oraz indeksami `indexes: [...]`).
  - Następne kroki mogą wykonywać na tym pliku pełne zapytania SQL (`JOIN`, `GROUP BY`, agregacje) przez konektor `database` (`sqlite:///data/02_staging/warehouse.sqlite`) albo `pbi join` / `pbi inspect`.
  - **Zasilanie Power BI z SQLite:** Power BI Desktop nie ma wbudowanego natywnego konektora SQLite — bezpośrednie połączenie wymaga instalacji `SQLite3 ODBC Driver` (co może być zablokowane bez praw admina). Dlatego najbezpieczniejszy wzorzec na zablokowanym Windows to: **SQLite jako lokalny staging/hurtownia plikowa → eksport czystych tabel `xlsx`/`csv` (lub `parquet`) dla Power BI**. Jeśli jednak IT pozwala na sterownik ODBC, możesz też podpiąć Power BI Desktop bezpośrednio przez `Get Data → ODBC`.
- **Łączenie dwóch różnych źródeł (`pbi join` i transformacja `join`):** obsługuje `left`, `right`, `inner`, `full`/`outer`, `semi`, `anti`, `cross` pomiędzy Excel, CSV, Parquet, SQLite i PostgreSQL, z wyborem i zmianą nazw kolumn z obu stron (`left_columns` / `right_columns`).

### D. Praca z `.pbix` w Git
- Każdy raport ma własny katalog `reports/<nazwa>/pbix/<nazwa>.pbix`.
- Plik `.gitattributes` oznacza `*.pbix`, `*.xlsx` i `*.sqlite` jako `binary`, aby Git nigdy nie próbował scalać ich jako tekstu.
- **Zasada zespołowa:** jeden `.pbix` edytuje w danym momencie tylko jedna osoba. Zawsze rób `git pull` przed otwarciem raportu i pisz konkretny opis zmian w commicie (model, miary, wizualizacje).

### E. Wspólne wymiary (`shared/`)
- `shared/pipelines/dim_calendar.yaml` generuje wspólny polski kalendarz (`xlsx` + `csv`) ze świętami (w tym ruchomymi i Wigilią od 2025 r.).

## 5. Rozszerzalność CLI (bez edycji `app/src/pbi_cli/`)

1. **Hook raportu:** funkcja `(df, ctx, **kwargs) -> pl.DataFrame` w `app/reports/<raport>/pipelines/transforms.py`.
2. **Plugin projektu w `app/extensions/*.py`:** automatycznie ładowany przy starcie `pbi`. Dekoratory `@register_connector`, `@register_transform`, `@register_validator`, `@register_writer` oraz `register(app: typer.Typer)` dla nowych komend (np. `pbi nbp`, `pbi refresh`). Przykład: `app/extensions/pl_helpers.py`.
3. **Zewnętrzna paczka Pythona:** `entry_points` w grupie `pbi_cli.plugins`.

## 6. Proponowany plan startu

1. **Tydzień 1:** uruchomienie `.\scripts\setup.ps1` na Windows, uzupełnienie `.env` (`SHAREPOINT_SYNC_DIR`, `DB_POSTGRES_URL`), test `sales-demo` i `dim_calendar`, przeniesienie 1–2 uciążliwych raportów na `pbi init`.
2. **Tydzień 2:** dodanie zadań w **Harmonogramie zadań Windows** wywołujących `.\scripts\run-pipeline.ps1`, wdrożenie pierwszego flow Power Automate (załączniki z maila → `00_inbox/`).
3. **Opcjonalnie później:** `pbi refresh` (Power BI REST API), migracja wybranych raportów na `.pbip`, albo przełączenie SharePointa na Graph API (`Sites.Selected`).
