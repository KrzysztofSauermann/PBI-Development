# Cheatsheet: Joins, ID Remapping & SQLite Export

## 1. Declarative `op: join` in YAML (`recipes/*.yaml` or `pipelines/main.yaml`)

```yaml
- op: join
  how: left                    # left | right | inner | full | outer | semi | anti | cross
  from_file: mappings/products_map.xlsx
  sheet_name: Products         # or table_name: tbl_products / separator: ";" for CSV
  as_strings: true
  # Alternative sources:
  # from_dataset: dim_product  # requires depends_on: [dim_product]
  # from_database:
  #   connection_env: DB_POSTGRES_URL
  #   query_file: sql/products.sql
  left_on: [sku]               # or `on: [sku]` when names match
  right_on: [vendor_code]
  left_columns:
    order_id: order_id
    sku: vendor_sku
    net_amount: net_amount_pln
  right_columns:
    canonical_sku: canonical_sku
    product_category: category
  normalize_keys: true         # trims + lowercases join keys without altering values
  strip_accents: false         # set true for Polish text keys (Łódź == Lodz)
  coalesce_keys: true          # fills left key from right key on right/full joins
  validate: "m:1"              # catches duplicate keys on right side!
```

## 2. Cascading ID Replacement + Quarantine Pattern

```yaml
# Step 1: exact external ID lookup
- op: lookup
  from_file: mappings/clients_map.xlsx
  sheet_name: ByExternalId
  left_on: [ext_client_id]
  right_on: [ext_client_id]
  columns:
    canonical_client_id: client_id
    client_group: client_group
  normalize_keys: true
  on_missing: null
  on_duplicate: error
  match_column: _client_match
  match_label: by_ext_id

# Step 2: fallback lookup by (customer_name, city) only where still missing
- op: lookup
  from_file: mappings/clients_map.xlsx
  sheet_name: ByNameCity
  left_on: [customer_name, city]
  right_on: [customer_name, city]
  columns:
    canonical_client_id: client_id
    client_group: client_group
  normalize_keys: true
  strip_accents: true
  only_if_null: true
  match_column: _client_match
  match_label: by_name_city

# Step 3: multi-criteria rule fallback (`all` = AND, `any` = OR, `not`)
- op: replace_when
  target: client_id
  only_if_null: true
  rule_column: _client_match
  rules:
    - label: vip_rule
      when:
        all:
          - column: country
            operator: ieq
            value: PL
          - column: net_amount
            operator: gte
            value: 10000
      then: CLI-VIP-001

# Step 4: export unmapped rows so business/dev can add them to mappings/clients_map.xlsx
- op: quarantine
  when:
    column: client_id
    operator: is_null
  output: data/02_staging/unmapped_clients.xlsx
  reason: Missing client_id mapping
  columns: [ext_client_id, customer_name, city, country]
  deduplicate: true
  drop_from_main: false
```

## 3. Writing to SQLite in YAML Outputs (`format: sqlite`)

```yaml
outputs:
  - format: sqlite
    path: data/02_staging/warehouse.sqlite
    table: fact_sales
    if_exists: replace         # replace | append | fail
    indexes: [order_date, client_id]
  - format: xlsx
    path: data/03_curated/sales/fact_sales.xlsx
    sheet_name: fact_sales
    table_name: fact_sales
```

## 4. End-to-End SQLite Warehouse CLI Session (PowerShell / Bash)

```powershell
# 1. Load an Excel workbook (each sheet -> its own SQLite table) + a CSV batch
pbi db import mappings/clients_map.xlsx --all-sheets-to-tables --table ref --as-strings
pbi db import "samples/sales-demo/sales_*.csv" --table raw_sales --sep ";" --as-strings --index sku

# 2. Check loaded tables
pbi db tables

# 3. Create a SQL join view inside SQLite
pbi db query --create-view v_sales_clean --sql "SELECT nr_zamowienia AS order_id, sku, kwota_netto FROM raw_sales WHERE nr_zamowienia <> 'Razem'"

# 4. Export everything for Power BI (single multi-sheet Excel workbook OR separate XLSX+CSV files)
pbi db export --table "v_sales_clean,ref_byexternalid" --single-workbook data/03_curated/pbi_bundle.xlsx
pbi db export --table v_sales_clean --format both --output data/03_curated/sales
```
