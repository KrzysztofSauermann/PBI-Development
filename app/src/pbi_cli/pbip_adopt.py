"""Adopt an existing working Power BI report (`.pbip` or `.pbix`) into `app/reports/<name>/`."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

from pbi_cli.config import resolve_app_subdir
from pbi_cli.context import ConfigError
from pbi_cli.pbip import _find_pbip_parts, inspect_pbip, validate_pbip
from pbi_cli.report_docs import scaffold_report_docs


def _ignore_pbi_cache(directory: str, names: list[str]) -> set[str]:
    """Skip volatile Power BI Desktop cache/localSettings files when copying `.pbip`."""
    ignored: set[str] = set()
    dir_norm = directory.replace("\\", "/")
    if dir_norm.endswith("/.pbi") or Path(directory).name == ".pbi":
        for n in names:
            if n in {"cache.abf", "localSettings.json"} or n.endswith(".abf"):
                ignored.add(n)
    return ignored


def inspect_pbix_readonly(pbix_path: Path) -> dict[str, Any]:
    """Safely inspect metadata inside a binary `.pbix` ZIP without modifying the file."""
    info: dict[str, Any] = {
        "file": pbix_path.name,
        "size_kb": round(pbix_path.stat().st_size / 1024, 1),
        "has_data_model": False,
        "pages": [],
        "total_visuals": 0,
        "has_connections": False,
    }
    try:
        with zipfile.ZipFile(pbix_path, "r") as zf:
            names = set(zf.namelist())
            info["has_data_model"] = any(
                n in names for n in ("DataModel", "DataModelSchema")
            )
            info["has_connections"] = "Connections" in names

            if "Report/Layout" in names:
                raw = zf.read("Report/Layout")
                layout_text = ""
                for enc in ("utf-16-le", "utf-8-sig", "utf-8"):
                    try:
                        decoded = raw.decode(enc)
                        if decoded.lstrip("\ufeff").strip().startswith("{"):
                            layout_text = decoded.lstrip("\ufeff")
                            break
                    except UnicodeDecodeError:
                        continue
                if layout_text:
                    layout = json.loads(layout_text)
                    sections = layout.get("sections") or []
                    for sec in sections:
                        if not isinstance(sec, dict):
                            continue
                        vis = sec.get("visualContainers") or []
                        info["pages"].append(
                            {
                                "name": str(sec.get("displayName") or sec.get("name") or "Page"),
                                "visuals": len(vis),
                            }
                        )
                        info["total_visuals"] += len(vis)
    except (zipfile.BadZipFile, OSError, json.JSONDecodeError) as exc:
        info["inspect_warning"] = f"Nie udało się odczytać podglądu metadanych `.pbix`: {exc}"
    return info


def _resolve_source_pbip(source: Path) -> Path:
    if source.is_file() and source.suffix.lower() == ".pbip":
        return source.parent.resolve()
    if source.is_dir():
        if list(source.glob("*.pbip")):
            return source.resolve()
        nested = source / "pbip"
        if nested.is_dir() and list(nested.glob("*.pbip")):
            return nested.resolve()
    raise ConfigError(
        f"Nie znaleziono pliku `*.pbip` ani `.pbix` w podanej ścieżce: {source}"
    )


def _detect_pbip_format(pbip_dir: Path) -> dict[str, Any]:
    pbip_file, report_dir, model_dir = _find_pbip_parts(pbip_dir)
    tmdl_dir = model_dir / "definition"
    has_tmdl = (tmdl_dir / "model.tmdl").is_file() or bool(
        list((tmdl_dir / "tables").glob("*.tmdl")) if (tmdl_dir / "tables").is_dir() else []
    )
    has_legacy_bim = (model_dir / "model.bim").is_file()

    has_pbir = (report_dir / "definition" / "report.json").is_file() or (
        report_dir / "definition" / "pages"
    ).is_dir()
    has_legacy_report = (report_dir / "report.json").is_file() and not has_pbir

    return {
        "pbip_file": pbip_file,
        "report_dir": report_dir,
        "model_dir": model_dir,
        "tmdl_ready": has_tmdl,
        "pbir_ready": has_pbir,
        "legacy_bim": has_legacy_bim and not has_tmdl,
        "legacy_report": has_legacy_report,
    }


def _build_adopted_readme(
    *,
    name: str,
    mode: str,
    source_label: str,
    pbip_meta: dict[str, Any] | None = None,
    pbix_meta: dict[str, Any] | None = None,
    format_info: dict[str, Any] | None = None,
) -> str:
    lines = [
        f"# {name}",
        "",
        "## Informacje ogólne (raport zaadoptowany)",
        "",
        f"- **Źródło adopcji:** `{source_label}` (`{mode}`)",
        f"- **Katalog raportu (`.pbip`):** `app/reports/{name}/pbip/`",
        f"- **Kopia bazowa / eksport `.pbix`:** `app/reports/{name}/pbix/`",
        f"- **Surowe pliki wejściowe:** `data/01_raw/{name}/`",
        "",
    ]

    if mode == "pbip" and format_info is not None:
        tmdl_ok = format_info["tmdl_ready"]
        pbir_ok = format_info["pbir_ready"]
        tmdl_status = (
            "TAK (gotowy)"
            if tmdl_ok
            else "NIE (wykryto starszy model.bim — skonwertuj w Power BI Desktop)"
        )
        pbir_status = (
            "TAK (gotowy)"
            if pbir_ok
            else "NIE (wykryto starszy report.json — włącz PBIR w Power BI Desktop)"
        )
        lines.append("## Status formatu dla agentów AI")
        lines.append("")
        lines.append(f"- **Model semantyczny TMDL:** {tmdl_status}")
        lines.append(f"- **Raport PBIR (JSON):** {pbir_status}")
        lines.append("")

        if pbip_meta:
            tables = pbip_meta.get("tables") or []
            pages = pbip_meta.get("pages") or []
            all_measures = [
                f"`{t['name']}[{m}]`" for t in tables for m in (t.get("measures") or [])
            ]
            tables_txt = ", ".join(f"`{t['name']}`" for t in tables) or "brak"
            measures_txt = ", ".join(all_measures[:25]) or "brak"
            pages_txt = ", ".join(f"`{p['displayName']}`" for p in pages) or "brak"
            lines.append("## Inwentaryzacja bazowa (zachowaj istniejący styl i `lineageTag`!)")
            lines.append("")
            lines.append(f"- **Tabele ({len(tables)}):** {tables_txt}")
            lines.append(f"- **Istniejące miary DAX ({len(all_measures)}):** {measures_txt}")
            lines.append(f"- **Strony raportu ({len(pages)}):** {pages_txt}")
            lines.append("")

        lines.extend(
            [
                "## Obieg pracy nad zmianami",
                "",
                (
                    "1. **Zrób lokalny commit bazowy PRZED pierwszą zmianą agenta** "
                    f'(`git add . && git commit -m "chore: adopt existing report {name}"`), '
                    f"dzięki czemu `pbi pbip diff {name}` oraz hooki Copilota będą wykrywać "
                    "każdą regresję względem działającego oryginału."
                ),
                (
                    f"2. Pracuj z GitHub Copilot na plikach w `app/reports/{name}/pbip/` "
                    "(agent zachowa obecne nazewnictwo miarek, styl UI/UX i stabilne `lineageTag`)."
                ),
                f"3. Po zmianach uruchom `pbi pbip diff {name}` oraz `pbi flow run local-ci`.",
                (
                    f"4. Otwórz `app/reports/{name}/pbip/*.pbip` w **Power BI Desktop (Windows)** "
                    "→ **Refresh** → **Publish** (lub *Zapisz jako `.pbix`* do `pbix/`)."
                ),
                "",
            ]
        )
    elif mode == "pbix" and pbix_meta is not None:
        pages = pbix_meta.get("pages") or []
        pages_desc = (
            ", ".join(f"`{p['name']}` ({p['visuals']})" for p in pages)
            or "brak odczytanych stron"
        )
        lines.extend(
            [
                "## Podgląd zaimportowanego `.pbix` (tylko do odczytu)",
                "",
                (
                    f"- **Plik bazowy (backup):** `app/reports/{name}/pbix/{pbix_meta['file']}` "
                    f"({pbix_meta['size_kb']} KB)"
                ),
                f"- **Strony ({len(pages)}), wizualizacje ({pbix_meta['total_visuals']}):** "
                + pages_desc,
                "",
                "## Wymagany jednorazowy krok w Power BI Desktop (Windows)",
                "",
                (
                    "Binarnego `.pbix` nie wolno edytować z zewnątrz. Aby agenci AI "
                    "(GitHub Copilot) mogli bezpiecznie rozwijać ten raport:"
                ),
                "",
                f"1. Otwórz `app/reports/{name}/pbix/{pbix_meta['file']}` w **Power BI Desktop**.",
                (
                    "2. Włącz jednorazowo w *File → Options and settings → Options → "
                    "Preview features*: **Store semantic model using TMDL format** oraz "
                    "**Store reports using enhanced metadata format (PBIR)**."
                ),
                (
                    "3. Kliknij **File → Save As → Power BI Project (`.pbip`)** i zapisz "
                    f"wprost do folderu `app/reports/{name}/pbip/`."
                ),
                (
                    f"4. Wróć do VS Code, sprawdź `pbi pbip inspect {name}` i "
                    f"`pbi pbip validate {name}`, a następnie zapisz lokalny commit bazowy "
                    "przed pierwszymi zmianami agenta."
                ),
                "",
            ]
        )

    return "\n".join(lines)


def adopt_existing_report(
    *,
    name: str,
    source_path: Path,
    project_root: Path,
    pipeline_template: str,
    transforms_template: str,
    source_type: str = "local_file",
    requirements_text: str | None = None,
    prd_file: Path | None = None,
    prd_filename: str | None = None,
    prd_bytes: bytes | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Import an existing `.pbip` folder/file or `.pbix` file into `app/reports/<name>/`."""
    src = source_path.expanduser().resolve()
    if not src.exists():
        raise ConfigError(f"Nie znaleziono wskazanego raportu źródłowego: {source_path}")

    report_dir = resolve_app_subdir(project_root, "reports") / name
    if report_dir.exists() and not force:
        raise ConfigError(
            f"Folder raportu już istnieje: {report_dir} (użyj --force, aby nadpisać)."
        )

    is_pbix = src.is_file() and src.suffix.lower() == ".pbix"
    pbip_src_dir: Path | None = None
    if not is_pbix:
        pbip_src_dir = _resolve_source_pbip(src)

    # Create standard monorepo structure (strict `app/` vs `data/` separation)
    (report_dir / "pbip").mkdir(parents=True, exist_ok=True)
    (report_dir / "pbix").mkdir(parents=True, exist_ok=True)
    (report_dir / "pipelines" / "sql").mkdir(parents=True, exist_ok=True)
    (report_dir / "pbix" / ".gitkeep").touch()
    (report_dir / "pipelines" / "sql" / ".gitkeep").touch()

    raw_drop_dir = project_root / "data" / "01_raw" / name
    raw_drop_dir.mkdir(parents=True, exist_ok=True)

    (report_dir / "pipelines" / "main.yaml").write_text(
        pipeline_template.format(name=name), encoding="utf-8"
    )
    (report_dir / "pipelines" / "transforms.py").write_text(
        transforms_template.format(name=name), encoding="utf-8"
    )
    if source_type == "database":
        (report_dir / "pipelines" / "sql" / "main.sql").write_text(
            "-- Parameterized PostgreSQL SELECT query (use :param_name syntax)\n"
            "SELECT 1 AS example_id;\n",
            encoding="utf-8",
        )

    if is_pbix:
        dest_pbix = report_dir / "pbix" / src.name
        shutil.copy2(src, dest_pbix)
        pbix_meta = inspect_pbix_readonly(dest_pbix)
        readme = _build_adopted_readme(
            name=name,
            mode="pbix",
            source_label=src.name,
            pbix_meta=pbix_meta,
        )
        (report_dir / "README.md").write_text(readme, encoding="utf-8")
        docs_info = scaffold_report_docs(
            report_dir,
            name=name,
            mode="pbix",
            source_label=src.name,
            requirements_text=requirements_text,
            prd_file=prd_file,
            prd_filename=prd_filename,
            prd_bytes=prd_bytes,
            pbix_meta=pbix_meta,
            force=force,
        )
        return {
            "mode": "pbix",
            "name": name,
            "report_dir": str(report_dir),
            "raw_dir": str(raw_drop_dir),
            "pbix_file": str(dest_pbix),
            "pbip_file": "",
            "prd_file": docs_info["prd_file"],
            "changelog_file": docs_info["changelog_file"],
            "attached_doc": docs_info["attached_doc"],
            "tmdl_ready": False,
            "pbir_ready": False,
            "pbix_meta": pbix_meta,
            "validation_errors": [],
            "validation_warnings": [
                "Plik `.pbix` zapisano jako kopię bazową w `pbix/`. "
                "Zapisz go raz z Power BI Desktop jako `.pbip` (TMDL + PBIR) do `pbip/`, "
                "aby agenci AI mogli go bezpiecznie edytować."
            ],
        }

    # Adopt existing `.pbip` preserving ALL original tables, measures, visuals & lineageTags
    assert pbip_src_dir is not None
    src_pbip_file, src_report_dir, src_model_dir = _find_pbip_parts(pbip_src_dir)
    dst_pbip_dir = report_dir / "pbip"

    # Guard against copying a directory into itself
    if pbip_src_dir.resolve() != dst_pbip_dir.resolve():
        shutil.copy2(src_pbip_file, dst_pbip_dir / src_pbip_file.name)
        shutil.copytree(
            src_report_dir,
            dst_pbip_dir / src_report_dir.name,
            dirs_exist_ok=True,
            ignore=_ignore_pbi_cache,
        )
        shutil.copytree(
            src_model_dir,
            dst_pbip_dir / src_model_dir.name,
            dirs_exist_ok=True,
            ignore=_ignore_pbi_cache,
        )

    fmt_info = _detect_pbip_format(dst_pbip_dir)
    val_errors: list[str] = []
    val_warnings: list[str] = []
    pbip_meta: dict[str, Any] | None = None

    if fmt_info["tmdl_ready"] and fmt_info["pbir_ready"]:
        pbip_meta = inspect_pbip(dst_pbip_dir)
        val_errors, val_warnings = validate_pbip(dst_pbip_dir)
    else:
        if fmt_info["legacy_bim"]:
            val_warnings.append(
                "Wykryto starszy format modelu (`model.bim` TMSL zamiast TMDL). "
                "Otwórz raport w Power BI Desktop z włączoną funkcją TMDL i zapisz ponownie."
            )
        if fmt_info["legacy_report"]:
            val_warnings.append(
                "Wykryto starszy format raportu (`report.json` PBIR-Legacy). "
                "Włącz PBIR w Power BI Desktop i zapisz ponownie, aby agenci mogli edytować strony."
            )

    readme = _build_adopted_readme(
        name=name,
        mode="pbip",
        source_label=str(src_pbip_file.name),
        pbip_meta=pbip_meta,
        format_info=fmt_info,
    )
    (report_dir / "README.md").write_text(readme, encoding="utf-8")
    docs_info = scaffold_report_docs(
        report_dir,
        name=name,
        mode="pbip",
        source_label=str(src_pbip_file.name),
        requirements_text=requirements_text,
        prd_file=prd_file,
        prd_filename=prd_filename,
        prd_bytes=prd_bytes,
        pbip_meta=pbip_meta,
        force=force,
    )

    return {
        "mode": "pbip",
        "name": name,
        "report_dir": str(report_dir),
        "raw_dir": str(raw_drop_dir),
        "pbip_file": str(fmt_info["pbip_file"]),
        "pbix_file": "",
        "prd_file": docs_info["prd_file"],
        "changelog_file": docs_info["changelog_file"],
        "attached_doc": docs_info["attached_doc"],
        "tmdl_ready": bool(fmt_info["tmdl_ready"]),
        "pbir_ready": bool(fmt_info["pbir_ready"]),
        "pbip_meta": pbip_meta,
        "validation_errors": val_errors,
        "validation_warnings": val_warnings,
    }
