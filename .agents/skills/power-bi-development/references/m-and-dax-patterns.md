# Power Query M & DAX Patterns

## Parameterized Power Query M Loaders (Windows)

### Load a Curated Excel Table (Default for `dim_*` & small/medium `fact_*`)

```powerquery
// Parameter: pDataRoot = "C:\repos\pbi-development\data\03_curated"
let
    Root   = Text.TrimEnd(pDataRoot, "\"),
    Source = Excel.Workbook(File.Contents(Root & "\sales-demo\fact_budget.xlsx"), null, true),
    Tbl    = Source{[Item = "fact_budget", Kind = "Table"]}[Data],
    Typed  = Table.TransformColumnTypes(Tbl, {
        {"month_start", type date},
        {"category", type text},
        {"budget_pln", Currency.Type}
    })
in
    Typed
```

### Load a Curated CSV (`;` + UTF-8 BOM, Default for larger `fact_*`)

```powerquery
// Parameter: pDataRoot = "C:\repos\pbi-development\data\03_curated"
let
    Root     = Text.TrimEnd(pDataRoot, "\"),
    Source   = Csv.Document(
        File.Contents(Root & "\sales-demo\fact_sales.csv"),
        [Delimiter = ";", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]
    ),
    Headers  = Table.PromoteHeaders(Source, [PromoteAllScalars = false]),
    // Note: Polars writes `.` as the decimal separator in CSV, so pass "en-US" for decimal parsing.
    Typed    = Table.TransformColumnTypes(Headers, {
        {"order_id", type text},
        {"order_date", type date},
        {"sku", type text},
        {"customer_nip", type text},
        {"quantity", Int64.Type},
        {"net_amount_pln", Currency.Type},
        {"gross_margin_pln", Currency.Type}
    }, "en-US")
in
    Typed
```

### Direct PostgreSQL Connection (Parameterized)

```powerquery
// Parameters: pPgServer = "localhost:5432", pPgDatabase = "analytics"
let
    Source = PostgreSQL.Database(pPgServer, pPgDatabase),
    Tbl    = Source{[Schema = "public", Item = "v_orders"]}[Data]
in
    Tbl
```

### Table-Driven Dynamic Filter in Power Query (No `.pbix` Edits on Filter Changes)

```powerquery
// 1) Staging query `cfg_excluded_clients` (Enable load = OFF)
let
    Root   = Text.TrimEnd(pDataRoot, "\"),
    Source = Excel.Workbook(File.Contents(Root & "\..\mappings\filters.xlsx"), null, true),
    Tbl    = Source{[Item = "excluded_clients", Kind = "Table"]}[Data],
    IdList = List.Buffer(List.Transform(Tbl[client_id], Text.From))
in
    IdList

// 2) Inside `fact_sales` query — dynamically excludes IDs from `cfg_excluded_clients`
//    and filters by Power Query parameter `pStartDate`
Filtered = Table.SelectRows(
    Typed,
    each [order_date] >= pStartDate and not List.Contains(cfg_excluded_clients, [client_id])
)
```

### Optional: Load a Curated Parquet File (for very large tables)

```powerquery
let
    Root      = Text.TrimEnd(pDataRoot, "\"),
    FilePath  = Root & "\sales-demo\fact_sales.parquet",
    Source    = Parquet.Document(File.Contents(FilePath))
in
    Source
```

## Standard DAX Measures

```dax
// Base measure (Display Folder: Sales)
Sales PLN =
SUM ( fact_sales[net_amount_pln] )

// Prior Year (requires dim_calendar marked as Date Table)
Sales PY =
CALCULATE (
    [Sales PLN],
    SAMEPERIODLASTYEAR ( dim_calendar[date] )
)

// YoY % (Display Folder: Sales\YoY, Format: 0.0%;-0.0%;0.0%)
Sales YoY % =
VAR CurrentVal = [Sales PLN]
VAR PriorVal   = [Sales PY]
RETURN
    IF (
        NOT ISBLANK ( CurrentVal ) && NOT ISBLANK ( PriorVal ),
        DIVIDE ( CurrentVal - PriorVal, PriorVal )
    )

// Year-to-Date
Sales YTD =
TOTALYTD ( [Sales PLN], dim_calendar[date] )

// Budget Variance (Display Folder: Budget)
Budget PLN =
SUM ( fact_budget[budget_pln] )

Budget Var % =
DIVIDE ( [Sales PLN] - [Budget PLN], [Budget PLN] )

// Inactive relationship example
Sales by Ship Date =
CALCULATE (
    [Sales PLN],
    USERELATIONSHIP ( dim_calendar[date], fact_sales[ship_date] )
)
```
