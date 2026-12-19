# sales-demo

Przykładowy raport pokazujący łączenie trzech typowych źródeł danych w jednym powtarzalnym pipeline'ie (docelowo bazę SQLite zastępujesz PostgreSQL przez `connection_env: DB_POSTGRES_URL`):

| Dataset | Źródło | Co demonstruje | Wyjście (`data/03_curated/sales-demo/`) |
| :--- | :--- | :--- | :--- |
| `dim_product` | SQLite (`data/samples/sales-demo/catalog.sqlite`) | Parametryzowane zapytanie z pliku `.sql` | `dim_product.xlsx` (tabela), `dim_product.csv` |
| `fact_sales` | CSV glob (`data/samples/sales-demo/sales_*.csv`) | Łączenie plików, `;`, UTF-8 BOM, `\xa0`, `PLN`, różne formaty dat, duplikaty, wiersz `Razem`, rozszerzenie `normalize_nip` / `valid_nip`, join `m:1` w `transforms.py` | `fact_sales.csv`, `fact_sales.xlsx` (tabela) |
| `fact_budget` | Excel (`data/samples/sales-demo/budget_2026.xlsx`) | `skip_rows`, `unmerge_cells`, usuwanie wiersza `Suma`, `unpivot` kolumn miesięcznych | `fact_budget.xlsx` (tabela), `fact_budget.csv` |

Plik raportu `.pbix` docelowo przechowuj w `pbix/`.

## Uruchomienie (Windows / PowerShell)

```powershell
pbi validate sales-demo
pbi run sales-demo
# lub z logowaniem do logs/:
.\app\scripts\run-pipeline.ps1 -Pipeline sales-demo
```

Wynikowy manifest przebiegu znajdziesz w `data/03_curated/sales-demo/_manifest.json`.
