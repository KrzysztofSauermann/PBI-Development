"""Power BI Project (`.pbip` — TMDL + PBIR) scaffold, inspector, validator, and table sync."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

import polars as pl

from pbi_cli.config import resolve_app_subdir
from pbi_cli.connectors.local_file import read_single_file
from pbi_cli.context import ConfigError
from pbi_cli.io_utils import atomic_write_path

_TMDL_UNQUOTED_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _tmdl_ident(name: str) -> str:
    if _TMDL_UNQUOTED_RE.fullmatch(name):
        return name
    return "'" + name.replace("'", "''") + "'"


def _unquote_tmdl(raw: str) -> str:
    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] == "'" and cleaned[-1] == "'":
        return cleaned[1:-1].replace("''", "'")
    return cleaned


def _new_guid() -> str:
    return str(uuid.uuid4())


def resolve_pbip_dir(target: str | Path, project_root: Path) -> Path:
    """Resolve a report slug, `.pbip` file path, or directory into the `.pbip` folder."""
    raw = Path(target).expanduser()
    candidates = [
        raw,
        project_root / raw,
        resolve_app_subdir(project_root, "reports") / str(target) / "pbip",
    ]
    for cand in candidates:
        if cand.is_file() and cand.suffix.lower() == ".pbip":
            return cand.parent.resolve()
        if cand.is_dir():
            if list(cand.glob("*.pbip")):
                return cand.resolve()
            nested = cand / "pbip"
            if nested.is_dir() and list(nested.glob("*.pbip")):
                return nested.resolve()
    raise ConfigError(
        f"Nie znaleziono projektu `.pbip` dla '{target}'. "
        "Utwórz go przez `pbi init <nazwa>` lub `pbi pbip init <nazwa>`."
    )


def _find_pbip_parts(pbip_dir: Path) -> tuple[Path, Path, Path]:
    pbip_files = sorted(pbip_dir.glob("*.pbip"))
    if not pbip_files:
        raise ConfigError(f"Brak pliku `*.pbip` w katalogu: {pbip_dir}")
    pbip_file = pbip_files[0]
    data = json.loads(pbip_file.read_text(encoding="utf-8"))
    artifacts = data.get("artifacts") or []
    report_rel = ""
    for art in artifacts:
        if isinstance(art, dict) and isinstance(art.get("report"), dict):
            report_rel = str(art["report"].get("path", ""))
            break
    if not report_rel:
        raise ConfigError(f"Plik {pbip_file.name} nie wskazuje folderu raportu w `artifacts`.")
    report_dir = (pbip_dir / report_rel).resolve()

    pbir_file = report_dir / "definition.pbir"
    if not pbir_file.is_file():
        raise ConfigError(f"Brak pliku `definition.pbir` w {report_dir}")
    pbir = json.loads(pbir_file.read_text(encoding="utf-8"))
    ds_ref = pbir.get("datasetReference") or pbir
    by_path = ds_ref.get("byPath") or {}
    model_rel = str(by_path.get("path", ""))
    if not model_rel:
        raise ConfigError(f"Plik {pbir_file} nie zawiera lokalnej ścieżki `byPath.path`.")
    model_dir = (report_dir / model_rel).resolve()
    return pbip_file, report_dir, model_dir


def _clone_pbip_template(
    template_dir: Path, pbip_dir: Path, report_name: str, data_root: str
) -> Path:
    src_pbip, src_report, src_model = _find_pbip_parts(template_dir)
    pbip_dir.mkdir(parents=True, exist_ok=True)
    dst_report = pbip_dir / f"{report_name}.Report"
    dst_model = pbip_dir / f"{report_name}.SemanticModel"
    shutil.copytree(src_report, dst_report, dirs_exist_ok=True)
    shutil.copytree(src_model, dst_model, dirs_exist_ok=True)

    pbip_payload = json.loads(src_pbip.read_text(encoding="utf-8"))
    pbip_payload["artifacts"] = [{"report": {"path": f"{report_name}.Report"}}]
    dst_pbip = pbip_dir / f"{report_name}.pbip"
    dst_pbip.write_text(json.dumps(pbip_payload, indent=2) + "\n", encoding="utf-8")

    pbir_path = dst_report / "definition.pbir"
    pbir_payload = json.loads(pbir_path.read_text(encoding="utf-8"))
    if "datasetReference" in pbir_payload:
        pbir_payload["datasetReference"] = {"byPath": {"path": f"../{report_name}.SemanticModel"}}
    else:
        pbir_payload["byPath"] = {"path": f"../{report_name}.SemanticModel"}
    pbir_path.write_text(json.dumps(pbir_payload, indent=2) + "\n", encoding="utf-8")

    set_pbip_parameter(pbip_dir, "pDataRoot", data_root)
    return dst_pbip


def scaffold_pbip(
    pbip_dir: Path,
    report_name: str,
    *,
    data_root: str = r"C:\repos\pbi-development\data\03_curated",
    template_dir: Path | None = None,
    force: bool = False,
) -> Path:
    """Create a Power BI Project (`.pbip` — TMDL + PBIR) ready for agent & Desktop editing."""
    if pbip_dir.exists() and list(pbip_dir.glob("*.pbip")) and not force:
        raise ConfigError(
            f"Projekt `.pbip` już istnieje w {pbip_dir} (użyj --force, aby nadpisać)."
        )

    if template_dir is not None and template_dir.is_dir() and list(template_dir.glob("*.pbip")):
        return _clone_pbip_template(template_dir, pbip_dir, report_name, data_root)

    report_dir = pbip_dir / f"{report_name}.Report"
    model_dir = pbip_dir / f"{report_name}.SemanticModel"
    tables_dir = model_dir / "definition" / "tables"
    overview_dir = report_dir / "definition" / "pages" / "Overview"

    tables_dir.mkdir(parents=True, exist_ok=True)
    overview_dir.mkdir(parents=True, exist_ok=True)

    pbip_file = pbip_dir / f"{report_name}.pbip"
    pbip_file.write_text(
        json.dumps(
            {
                "version": "1.0",
                "artifacts": [{"report": {"path": f"{report_name}.Report"}}],
                "settings": {"enableAutoRecovery": True},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # SemanticModel (TMDL)
    (model_dir / "definition.pbism").write_text(
        json.dumps(
            {
                "$schema": (
                    "https://developer.microsoft.com/json-schemas/fabric/item/"
                    "semanticModel/definitionProperties/1.0.0/schema.json"
                ),
                "version": "4.2",
                "settings": {},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (model_dir / "definition" / "database.tmdl").write_text(
        "database\n\tcompatibilityLevel: 1567\n",
        encoding="utf-8",
    )

    (model_dir / "definition" / "model.tmdl").write_text(
        "model Model\n"
        "\tculture: pl-PL\n"
        "\tdefaultPowerBIDataSourceVersion: powerBI_V3\n"
        "\tsourceQueryCulture: pl-PL\n"
        "\tdataAccessOptions\n"
        "\t\tlegacyRedirects\n"
        "\t\treturnErrorValuesAsNull\n\n"
        "ref table _Measures\n",
        encoding="utf-8",
    )

    escaped_root = data_root.replace('"', '""')
    (model_dir / "definition" / "expressions.tmdl").write_text(
        f'expression pDataRoot = "{escaped_root}" '
        'meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]\n'
        f"\tlineageTag: {_new_guid()}\n",
        encoding="utf-8",
    )

    (model_dir / "definition" / "relationships.tmdl").write_text(
        "/// Define relationships here (prefer 1:* single-direction dim -> fact).\n",
        encoding="utf-8",
    )

    (tables_dir / "_Measures.tmdl").write_text(
        "table _Measures\n"
        f"\tlineageTag: {_new_guid()}\n\n"
        "\tmeasure 'Example KPI' = 0\n"
        "\t\tformatString: #,0\n"
        "\t\tdisplayFolder: General\n"
        f"\t\tlineageTag: {_new_guid()}\n\n"
        "\tpartition _Measures = m\n"
        "\t\tmode: import\n"
        "\t\tsource =\n"
        "\t\t\t\tlet\n"
        '\t\t\t\t\tSource = Table.FromRows(Json.Document(Binary.Decompress('
        'Binary.FromText("i44FAA==", BinaryEncoding.Base64), Compression.Deflate)), '
        "let _t = ((type nullable text) meta [Serialized.Text = true]) "
        "in type table [Column1 = _t]),\n"
        '\t\t\t\t\tRemoved = Table.RemoveColumns(Source,{"Column1"})\n'
        "\t\t\t\tin\n"
        "\t\t\t\t\tRemoved\n",
        encoding="utf-8",
    )

    # Report (PBIR)
    (report_dir / "definition.pbir").write_text(
        json.dumps(
            {
                "$schema": (
                    "https://developer.microsoft.com/json-schemas/fabric/item/"
                    "report/definitionProperties/2.0.0/schema.json"
                ),
                "version": "4.0",
                "datasetReference": {"byPath": {"path": f"../{report_name}.SemanticModel"}},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (report_dir / "definition" / "version.json").write_text(
        json.dumps(
            {
                "$schema": (
                    "https://developer.microsoft.com/json-schemas/fabric/item/"
                    "report/definition/versionMetadata/1.0.0/schema.json"
                ),
                "version": "2.0.0",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (report_dir / "definition" / "report.json").write_text(
        json.dumps(
            {
                "$schema": (
                    "https://developer.microsoft.com/json-schemas/fabric/item/"
                    "report/definition/report/3.1.0/schema.json"
                ),
                "themeCollection": {
                    "baseTheme": {"name": "CY24SU10", "type": "SharedResources"}
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (report_dir / "definition" / "pages" / "pages.json").write_text(
        json.dumps(
            {
                "$schema": (
                    "https://developer.microsoft.com/json-schemas/fabric/item/"
                    "report/definition/pagesMetadata/1.0.0/schema.json"
                ),
                "pageOrder": ["Overview"],
                "activePageName": "Overview",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (overview_dir / "page.json").write_text(
        json.dumps(
            {
                "$schema": (
                    "https://developer.microsoft.com/json-schemas/fabric/item/"
                    "report/definition/page/2.0.0/schema.json"
                ),
                "name": "Overview",
                "displayName": "Overview",
                "displayOption": "FitToPage",
                "width": 1280,
                "height": 720,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    return pbip_file


def inspect_pbip(pbip_dir: Path) -> dict[str, Any]:
    """Parse `.pbip` TMDL + PBIR files into a structured summary for users and agents."""
    pbip_file, report_dir, model_dir = _find_pbip_parts(pbip_dir)
    def_dir = model_dir / "definition"

    # Parameters from expressions.tmdl
    parameters: list[dict[str, str]] = []
    expr_file = def_dir / "expressions.tmdl"
    if expr_file.is_file():
        for line in expr_file.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^expression\s+('[^']+'|[A-Za-z0-9_]+)\s*=\s*(.+)$", line)
            if m:
                val = m.group(2).split(" meta ")[0].strip()
                parameters.append({"name": _unquote_tmdl(m.group(1)), "value": val})

    # Tables, columns, measures from tables/*.tmdl
    tables: list[dict[str, Any]] = []
    tables_dir = def_dir / "tables"
    if tables_dir.is_dir():
        for tmdl_path in sorted(tables_dir.glob("*.tmdl")):
            text = tmdl_path.read_text(encoding="utf-8")
            tbl_name = tmdl_path.stem
            cols: list[str] = []
            measures: list[str] = []
            for line in text.splitlines():
                m_tbl = re.match(r"^table\s+('[^']+'|[A-Za-z0-9_]+)", line)
                if m_tbl:
                    tbl_name = _unquote_tmdl(m_tbl.group(1))
                    continue
                m_col = re.match(r"^\tcolumn\s+('[^']+'|[A-Za-z0-9_]+)", line)
                if m_col:
                    cols.append(_unquote_tmdl(m_col.group(1)))
                    continue
                m_meas = re.match(r"^\tmeasure\s+('[^']+'|[A-Za-z0-9_]+)", line)
                if m_meas:
                    measures.append(_unquote_tmdl(m_meas.group(1)))
            tables.append(
                {
                    "name": tbl_name,
                    "file": tmdl_path.name,
                    "columns": cols,
                    "measures": measures,
                }
            )

    # Relationships
    relationships: list[dict[str, str]] = []
    rel_file = def_dir / "relationships.tmdl"
    if rel_file.is_file():
        cur_rel: dict[str, str] | None = None
        for line in rel_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("relationship "):
                if cur_rel:
                    relationships.append(cur_rel)
                cur_rel = {"id": line.split(None, 1)[1].strip(), "from": "", "to": ""}
            elif cur_rel and line.startswith("\tfromColumn:"):
                cur_rel["from"] = line.split(":", 1)[1].strip()
            elif cur_rel and line.startswith("\ttoColumn:"):
                cur_rel["to"] = line.split(":", 1)[1].strip()
        if cur_rel:
            relationships.append(cur_rel)

    # PBIR Pages & visuals
    pages: list[dict[str, Any]] = []
    pages_dir = report_dir / "definition" / "pages"
    if pages_dir.is_dir():
        order: list[str] = []
        pages_meta = pages_dir / "pages.json"
        if pages_meta.is_file():
            order = list(json.loads(pages_meta.read_text(encoding="utf-8")).get("pageOrder") or [])
        seen_dirs: list[Path] = []
        for pid in order:
            pdir = pages_dir / pid
            if pdir.is_dir():
                seen_dirs.append(pdir)
        for pdir in sorted(d for d in pages_dir.iterdir() if d.is_dir()):
            if pdir not in seen_dirs:
                seen_dirs.append(pdir)

        for pdir in seen_dirs:
            pjson = pdir / "page.json"
            display_name = pdir.name
            if pjson.is_file():
                pdata = json.loads(pjson.read_text(encoding="utf-8"))
                display_name = str(pdata.get("displayName") or pdir.name)
            visuals: list[dict[str, str]] = []
            vis_dir = pdir / "visuals"
            if vis_dir.is_dir():
                for vfile in sorted(vis_dir.glob("*/visual.json")):
                    vdata = json.loads(vfile.read_text(encoding="utf-8"))
                    vtype = str((vdata.get("visual") or {}).get("visualType", "unknown"))
                    visuals.append({"name": vfile.parent.name, "type": vtype})
            pages.append({"id": pdir.name, "displayName": display_name, "visuals": visuals})

    return {
        "pbip_file": str(pbip_file),
        "report_dir": str(report_dir),
        "semantic_model_dir": str(model_dir),
        "parameters": parameters,
        "tables": tables,
        "relationships": relationships,
        "pages": pages,
    }


def validate_pbip(pbip_dir: Path) -> tuple[list[str], list[str]]:
    """Validate `.pbip` wiring, JSON syntax, TMDL tab indentation, and table/page references."""
    errors: list[str] = []
    warnings: list[str] = []

    try:
        _, report_dir, model_dir = _find_pbip_parts(pbip_dir)
    except (ConfigError, json.JSONDecodeError) as exc:
        return [str(exc)], warnings

    if not report_dir.is_dir():
        errors.append(f"Brak katalogu raportu: {report_dir}")
    if not model_dir.is_dir():
        errors.append(f"Brak katalogu modelu semantycznego: {model_dir}")
    if errors:
        return errors, warnings

    if not (model_dir / "definition.pbism").is_file():
        errors.append(f"Brak pliku definition.pbism w {model_dir}")
    else:
        try:
            json.loads((model_dir / "definition.pbism").read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Nieprawidłowy JSON w definition.pbism: {exc}")

    # Validate all JSON files under .Report
    for jpath in sorted(report_dir.rglob("*.json")):
        try:
            json.loads(jpath.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Nieprawidłowy JSON w {jpath.relative_to(pbip_dir)}: {exc}")

    # Validate PBIR pages order
    pages_dir = report_dir / "definition" / "pages"
    pages_meta = pages_dir / "pages.json"
    if pages_meta.is_file():
        try:
            order = json.loads(pages_meta.read_text(encoding="utf-8")).get("pageOrder") or []
            for pid in order:
                if not (pages_dir / str(pid) / "page.json").is_file():
                    errors.append(f"pages.json wskazuje brakującą stronę: '{pid}'")
        except json.JSONDecodeError:
            pass

    # Validate TMDL required files & TAB indentation
    def_dir = model_dir / "definition"
    for req in ("database.tmdl", "model.tmdl"):
        if not (def_dir / req).is_file():
            errors.append(f"Brak wymaganego pliku TMDL: definition/{req}")

    for tmdl_path in sorted(def_dir.rglob("*.tmdl")):
        for lineno, line in enumerate(tmdl_path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.startswith(" ") and line.strip() != "":
                errors.append(
                    f"{tmdl_path.relative_to(pbip_dir)}:{lineno} używa spacji zamiast TAB "
                    "(TMDL wymaga wcięć tabulatorami)."
                )
                break

    # Cross-check model.tmdl `ref table` vs tables/*.tmdl
    model_file = def_dir / "model.tmdl"
    tables_dir = def_dir / "tables"
    if model_file.is_file() and tables_dir.is_dir():
        ref_tables: set[str] = set()
        for line in model_file.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^ref\s+table\s+('[^']+'|[A-Za-z0-9_]+)", line)
            if m:
                ref_tables.add(_unquote_tmdl(m.group(1)))

        disk_tables: set[str] = set()
        for tpath in tables_dir.glob("*.tmdl"):
            t_lines = tpath.read_text(encoding="utf-8").splitlines()
            first = next((ln for ln in t_lines if ln.startswith("table ")), "")
            m = re.match(r"^table\s+('[^']+'|[A-Za-z0-9_]+)", first)
            disk_tables.add(_unquote_tmdl(m.group(1)) if m else tpath.stem)

        for missing_tbl in sorted(ref_tables - disk_tables):
            errors.append(f"model.tmdl ma `ref table {missing_tbl}`, ale brak pliku w tables/.")
        for orphan_tbl in sorted(disk_tables - ref_tables):
            warnings.append(
                f"Tabela '{orphan_tbl}' w tables/ nie jest podpięta przez `ref table` w model.tmdl."
            )

    return errors, warnings


def set_pbip_parameter(pbip_dir: Path, param_name: str, new_value: str) -> Path:
    """Update (or create) a Power Query text parameter in `expressions.tmdl`."""
    _, _, model_dir = _find_pbip_parts(pbip_dir)
    expr_file = model_dir / "definition" / "expressions.tmdl"
    expr_file.parent.mkdir(parents=True, exist_ok=True)
    escaped = new_value.replace('"', '""')
    ident = _tmdl_ident(param_name)
    new_header = (
        f'expression {ident} = "{escaped}" '
        'meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]'
    )

    lines = expr_file.read_text(encoding="utf-8").splitlines() if expr_file.is_file() else []
    escaped_name = re.escape(param_name)
    pattern = re.compile(rf"^expression\s+(?:'{escaped_name}'|{escaped_name})\s*=")
    replaced = False
    for idx, line in enumerate(lines):
        if pattern.match(line):
            lines[idx] = new_header
            replaced = True
            break

    if not replaced:
        if lines and lines[-1].strip() != "":
            lines.append("")
        lines.extend([new_header, f"\tlineageTag: {_new_guid()}"])

    with atomic_write_path(expr_file) as tmp:
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return expr_file


def _polars_to_tmdl_type(dtype: pl.DataType) -> tuple[str, str, str, bool]:
    """Return `(tmdl_type, format_string, pq_m_type, is_date_only)` for a Polars dtype."""
    if dtype.is_integer():
        return "int64", "0", "Int64.Type", False
    if dtype.is_float() or isinstance(dtype, pl.Decimal):
        return "double", "#,0.00", "type number", False
    if dtype == pl.Boolean:
        return "boolean", "", "type logical", False
    if dtype == pl.Date:
        return "dateTime", "yyyy-mm-dd", "type date", True
    if isinstance(dtype, pl.Datetime):
        return "dateTime", "General Date", "type datetime", False
    return "string", "", "type text", False


def _build_m_partition(
    rel_win_path: str,
    suffix: str,
    table_name: str,
    columns: list[tuple[str, str]],
    *,
    excel_table: str | None,
    separator: str,
) -> list[str]:
    m_types = ", ".join(f'{{"{col}", {m_t}}}' for col, m_t in columns)
    if suffix in {".xlsx", ".xlsm"}:
        item = excel_table or table_name
        return [
            "let",
            '\tRoot = Text.TrimEnd(pDataRoot, "\\"),',
            f'\tSource = Excel.Workbook(File.Contents(Root & "\\{rel_win_path}"), null, true),',
            f'\tTbl = Source{{[Item = "{item}", Kind = "Table"]}}[Data],',
            f"\tTyped = Table.TransformColumnTypes(Tbl, {{{m_types}}})",
            "in",
            "\tTyped",
        ]
    if suffix == ".parquet":
        return [
            "let",
            '\tRoot = Text.TrimEnd(pDataRoot, "\\"),',
            f'\tSource = Parquet.Document(File.Contents(Root & "\\{rel_win_path}"))',
            "in",
            "\tSource",
        ]
    return [
        "let",
        '\tRoot = Text.TrimEnd(pDataRoot, "\\"),',
        f'\tSource = Csv.Document(File.Contents(Root & "\\{rel_win_path}"), '
        f'[Delimiter = "{separator}", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]),',
        "\tHeaders = Table.PromoteHeaders(Source, [PromoteAllScalars = false]),",
        f'\tTyped = Table.TransformColumnTypes(Headers, {{{m_types}}}, "en-US")',
        "in",
        "\tTyped",
    ]


def add_table_from_file(
    pbip_dir: Path,
    source_file: Path,
    project_root: Path,
    *,
    table_name: str | None = None,
    sheet_name: str | None = None,
    excel_table: str | None = None,
    separator: str = ";",
    force: bool = False,
) -> tuple[Path, int]:
    """Inspect a curated XLSX/CSV/Parquet file and generate a valid TMDL table + M partition."""
    _, _, model_dir = _find_pbip_parts(pbip_dir)
    def_dir = model_dir / "definition"
    tables_dir = def_dir / "tables"
    tables_dir.mkdir(parents=True, exist_ok=True)

    suffix = source_file.suffix.lower()
    read_opts: dict[str, Any] = {}
    if suffix in {".xlsx", ".xlsm"}:
        if excel_table:
            read_opts["table_name"] = excel_table
        elif sheet_name is not None:
            read_opts["sheet_name"] = int(sheet_name) if sheet_name.isdigit() else sheet_name
    elif suffix in {".csv", ".tsv"}:
        read_opts["separator"] = "\t" if suffix == ".tsv" and separator == ";" else separator
        read_opts["encoding"] = "utf-8-sig"

    df = read_single_file(source_file, **read_opts)
    tbl_name = table_name or source_file.stem
    tmdl_path = tables_dir / f"{tbl_name}.tmdl"
    if tmdl_path.exists() and not force:
        raise ConfigError(
            f"Tabela TMDL już istnieje: {tmdl_path} (użyj --force, aby nadpisać)."
        )

    curated_root = (project_root / "data" / "03_curated").resolve()
    try:
        rel_path = source_file.resolve().relative_to(curated_root)
        rel_win = str(rel_path).replace("/", "\\")
    except ValueError:
        rel_win = source_file.name

    lines: list[str] = [
        f"table {_tmdl_ident(tbl_name)}",
        f"\tlineageTag: {_new_guid()}",
        "",
    ]

    m_cols: list[tuple[str, str]] = []
    for col, dtype in zip(df.columns, df.dtypes, strict=True):
        tmdl_type, fmt, m_type, is_date_only = _polars_to_tmdl_type(dtype)
        m_cols.append((col, m_type))
        lines.append(f"\tcolumn {_tmdl_ident(col)}")
        lines.append(f"\t\tdataType: {tmdl_type}")
        if fmt:
            lines.append(f"\t\tformatString: {fmt}")
        lines.append(f"\t\tlineageTag: {_new_guid()}")
        lines.append("\t\tsummarizeBy: none")
        lines.append(f"\t\tsourceColumn: {col}")
        if is_date_only:
            lines.append("\t\tannotation UnderlyingDateTimeDataType = Date")
        lines.append("")

    m_lines = _build_m_partition(
        rel_win,
        suffix,
        tbl_name,
        m_cols,
        excel_table=excel_table,
        separator=separator,
    )
    lines.append(f"\tpartition {_tmdl_ident(tbl_name)} = m")
    lines.append("\t\tmode: import")
    lines.append("\t\tsource =")
    for m_ln in m_lines:
        lines.append(f"\t\t\t\t{m_ln}")

    with atomic_write_path(tmdl_path) as tmp:
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Ensure `ref table <tbl_name>` is registered in model.tmdl
    model_file = def_dir / "model.tmdl"
    if model_file.is_file():
        model_text = model_file.read_text(encoding="utf-8")
        ref_line = f"ref table {_tmdl_ident(tbl_name)}"
        if ref_line not in model_text.splitlines():
            sep = "" if model_text.endswith("\n") else "\n"
            with atomic_write_path(model_file) as tmp:
                tmp.write_text(model_text + sep + ref_line + "\n", encoding="utf-8")

    return tmdl_path, len(df.columns)
