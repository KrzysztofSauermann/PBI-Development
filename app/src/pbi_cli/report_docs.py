"""Living report PRD (`PRD.md`) & session change history (`CHANGELOG.md`) helpers.

Keeps business requirements, agreed visual/DAX standards, open questions, and
reverse-chronological session change history inside `app/reports/<name>/` so any new
AI agent session (GitHub Copilot or Antigravity) continues seamlessly with minimal tokens.
"""

from __future__ import annotations

import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pbi_cli.context import ConfigError
from pbi_cli.io_utils import atomic_write_path

_TEXT_PRD_EXTENSIONS = frozenset({".md", ".txt", ".markdown", ".rst", ".yaml", ".yml", ".json"})
_ALLOWED_PRD_EXTENSIONS = _TEXT_PRD_EXTENSIONS | frozenset(
    {".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".csv", ".png", ".jpg", ".jpeg", ".webp"}
)
_SAFE_DOC_NAME_RE = re.compile(r"[^A-Za-z0-9._\-ąćęłńóśźżĄĆĘŁŃÓŚŹŻ ]+")
_MAX_EMBED_CHARS = 8000
_MAX_DOC_BYTES = 25 * 1024 * 1024


def _safe_doc_filename(raw: str) -> str:
    base = Path(raw).name.strip()
    cleaned = _SAFE_DOC_NAME_RE.sub("_", base).strip(". ")
    if not cleaned:
        raise ConfigError("Nieprawidłowa nazwa pliku wymagań.")
    return cleaned


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1250", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def attach_requirement_doc(
    report_dir: Path,
    *,
    src_path: Path | None = None,
    filename: str | None = None,
    payload: bytes | None = None,
) -> tuple[Path, str | None]:
    """Save a requirements brief into `app/reports/<name>/docs/` and extract text if plain."""
    docs_dir = report_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    if src_path is not None:
        resolved = src_path.expanduser().resolve()
        if not resolved.is_file():
            raise ConfigError(f"Nie znaleziono pliku wymagań: {src_path}")
        if resolved.stat().st_size > _MAX_DOC_BYTES:
            raise ConfigError("Plik wymagań przekracza limit 25 MB.")
        safe_name = _safe_doc_filename(resolved.name)
        ext = Path(safe_name).suffix.lower()
        if ext and ext not in _ALLOWED_PRD_EXTENSIONS:
            raise ConfigError(f"Nieobsługiwane rozszerzenie pliku wymagań: '{ext}'.")
        dest = docs_dir / safe_name
        if resolved != dest.resolve():
            shutil.copy2(resolved, dest)
        extracted: str | None = None
        if ext in _TEXT_PRD_EXTENSIONS:
            extracted = _decode_text_bytes(dest.read_bytes()).strip()
        return dest, extracted

    if payload is not None and filename:
        if len(payload) > _MAX_DOC_BYTES:
            raise ConfigError("Plik wymagań przekracza limit 25 MB.")
        safe_name = _safe_doc_filename(filename)
        ext = Path(safe_name).suffix.lower()
        if ext and ext not in _ALLOWED_PRD_EXTENSIONS:
            raise ConfigError(f"Nieobsługiwane rozszerzenie pliku wymagań: '{ext}'.")
        dest = docs_dir / safe_name
        with atomic_write_path(dest) as tmp:
            tmp.write_bytes(payload)
        extracted = _decode_text_bytes(payload).strip() if ext in _TEXT_PRD_EXTENSIONS else None
        return dest, extracted

    raise ConfigError("Podaj ścieżkę pliku wymagań lub zawartość do zapisania.")


def build_prd_markdown(
    *,
    name: str,
    mode: str = "new",
    source_label: str = "",
    requirements_text: str | None = None,
    attached_doc_name: str | None = None,
    attached_text: str | None = None,
    pbip_meta: dict[str, Any] | None = None,
    pbix_meta: dict[str, Any] | None = None,
) -> str:
    """Build a compact, token-efficient Markdown PRD for multi-session report continuity."""
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    status_line = (
        f"Zaadoptowany (`{mode}` z `{source_label}`) — do uzupełnienia"
        if mode in {"pbip", "pbix"}
        else "Szkic (nowy raport — do doprecyzowania z użytkownikiem)"
    )

    lines: list[str] = [
        f"# PRD — {name}",
        "",
        f"- **Status:** {status_line}",
        f"- **Utworzono:** {today}",
        "- **Właściciel biznesowy / Odbiorcy:** _TODO (doprecyzuj z użytkownikiem)_",
        "- **Uwaga bezpieczeństwa:** Do `docs/` wrzucaj wyłącznie wymagania/makiety — "
        "surowe dane i pliki poufne trafiają zawsze do gitignored `data/01_raw/" + name + "/`.",
        "",
        "## 1. Cel biznesowy i zakres",
        "- **Problem / cel raportu:** _TODO_",
        "- **Zakres zmian w bieżącej iteracji:** _TODO_",
        "",
        "## 2. Standard wizualny (UI/UX) i nazewnictwo miarek DAX",
        "- **Styl wizualny / theme JSON / background image:** "
        "_Jeśli raport ma już theme JSON, background image lub istniejący styl — użyj bez "
        "dopytywania; inaczej doprecyzuj z użytkownikiem._",
        "- **Standard nazewnictwa miarek DAX:** "
        "_TODO (dopasuj do istniejącego raportu lub potwierdź wzorzec)_",
        "- **Wzorcowy raport (opcjonalnie):** _brak_",
        "",
        "## 3. Źródła danych i transformacje",
        f"- **Lokalny drop surowych plików:** `data/01_raw/{name}/`",
        f"- **Wyjście dla Power BI:** `data/03_curated/{name}/`",
        "- **Zewnętrzne bazy / SharePoint / mapowania ID:** _TODO_",
        "",
        "## 4. Wymagane KPI / Miary i Strony (checklista)",
    ]

    if pbip_meta:
        tables = pbip_meta.get("tables") or []
        pages = pbip_meta.get("pages") or []
        measures = [f"`{t['name']}[{m}]`" for t in tables for m in (t.get("measures") or [])]
        lines.append(
            f"- **Istniejące tabele ({len(tables)}):** "
            + (", ".join(f"`{t['name']}`" for t in tables) or "_brak_")
        )
        lines.append(
            f"- **Istniejące miary ({len(measures)}):** "
            + (", ".join(measures[:20]) or "_brak_")
        )
        lines.append(
            f"- **Istniejące strony ({len(pages)}):** "
            + (", ".join(f"`{p.get('displayName') or p.get('id')}`" for p in pages) or "_brak_")
        )
    elif pbix_meta:
        pages = pbix_meta.get("pages") or []
        lines.append(
            f"- **Istniejące strony `.pbix` ({len(pages)}):** "
            + (", ".join(f"`{p['name']}` ({p['visuals']})" for p in pages) or "_brak_")
        )

    lines.extend(
        [
            "- [ ] _TODO: lista wymaganych KPI / nowych miar (bez duplikowania istniejących)_",
            "- [ ] _TODO: lista stron / wizualizacji i slicerów_",
            "",
            "## 5. Otwarte pytania do użytkownika",
            "- [ ] Potwierdzić styl wizualny (UI/UX), odbiorców oraz język etykiet.",
            "- [ ] Potwierdzić standard nazewnictwa miarek DAX.",
            "- [ ] Doprecyzować źródła danych, częstotliwość odświeżania i kryteria akceptacji.",
        ]
    )

    if attached_doc_name or requirements_text or attached_text:
        lines.extend(["", "## 6. Wymagania wejściowe (dostarczone przez użytkownika)"])
        if attached_doc_name:
            lines.append(
                f"- **Załączony plik:** [`docs/{attached_doc_name}`](docs/{attached_doc_name})"
            )
        if requirements_text and requirements_text.strip():
            lines.extend(["", requirements_text.strip()])
        if attached_text and attached_text.strip():
            snippet = attached_text.strip()
            truncated = ""
            if len(snippet) > _MAX_EMBED_CHARS:
                snippet = snippet[:_MAX_EMBED_CHARS].rstrip()
                truncated = (
                    f"\n\n_(Skrócono podgląd do {_MAX_EMBED_CHARS} znaków — "
                    f"pełna treść w `docs/{attached_doc_name}`.)_"
                )
            lines.extend(["", "### Treść załączonego pliku wymagań", "", snippet + truncated])

    lines.append("")
    return "\n".join(lines)


def build_changelog_markdown(
    *,
    name: str,
    mode: str = "new",
    source_label: str = "",
    attached_doc_name: str | None = None,
) -> str:
    """Create initial compact reverse-chronological session changelog."""
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    if mode in {"pbip", "pbix"}:
        scope = f"Adopcja istniejącego raportu (`{mode}` z `{source_label}`)"
        next_step = (
            "Zrobić lokalny commit bazowy, doprecyzować zakres zmian w `PRD.md` "
            "i zweryfikować `.pbip`."
            if mode == "pbip"
            else (
                "Jednorazowo zapisać `.pbix` jako `.pbip` (TMDL + PBIR) "
                "w Power BI Desktop i uzupełnić `PRD.md`."
            )
        )
    else:
        scope = "Inicjalizacja nowego raportu w monorepo"
        next_step = (
            f"Uzupełnić brakujące wymagania w `PRD.md` (styl UI/UX, nazewnictwo miarek, KPI) "
            f"i wrzucić pliki wejściowe do `data/01_raw/{name}/`."
        )

    extra = f" + załączono plik wymagań `docs/{attached_doc_name}`" if attached_doc_name else ""
    return (
        f"# Historia zmian — {name}\n\n"
        "> Dopisuj najnowsze sesje na górze (3–5 zwięzłych punktów), aby kolejne sesje agenta "
        "mogły płynnie kontynuować pracę na podstawie `PRD.md` i historii zmian.\n\n"
        f"## {today} — {scope}\n"
        "- **Zmiany:** Utworzono strukturę raportu "
        f"(`PRD.md`, `CHANGELOG.md`, `pipelines/`, `pbip/`){extra}.\n"
        "- **Decyzje:** _brak jeszcze ustaleń biznesowych/UI_.\n"
        f"- **Następny krok:** {next_step}\n"
    )


def scaffold_report_docs(
    report_dir: Path,
    *,
    name: str,
    mode: str = "new",
    source_label: str = "",
    requirements_text: str | None = None,
    prd_file: Path | None = None,
    prd_filename: str | None = None,
    prd_bytes: bytes | None = None,
    pbip_meta: dict[str, Any] | None = None,
    pbix_meta: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Create `PRD.md`, `CHANGELOG.md`, and `docs/` inside `app/reports/<name>/`."""
    docs_dir = report_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / ".gitkeep").touch()

    attached_path: Path | None = None
    attached_text: str | None = None
    if prd_file is not None:
        attached_path, attached_text = attach_requirement_doc(report_dir, src_path=prd_file)
    elif prd_bytes is not None and prd_filename:
        attached_path, attached_text = attach_requirement_doc(
            report_dir, filename=prd_filename, payload=prd_bytes
        )

    prd_path = report_dir / "PRD.md"
    changelog_path = report_dir / "CHANGELOG.md"

    if force or not prd_path.exists():
        prd_md = build_prd_markdown(
            name=name,
            mode=mode,
            source_label=source_label,
            requirements_text=requirements_text,
            attached_doc_name=attached_path.name if attached_path else None,
            attached_text=attached_text,
            pbip_meta=pbip_meta,
            pbix_meta=pbix_meta,
        )
        with atomic_write_path(prd_path) as tmp:
            tmp.write_text(prd_md, encoding="utf-8")

    if force or not changelog_path.exists():
        ch_md = build_changelog_markdown(
            name=name,
            mode=mode,
            source_label=source_label,
            attached_doc_name=attached_path.name if attached_path else None,
        )
        with atomic_write_path(changelog_path) as tmp:
            tmp.write_text(ch_md, encoding="utf-8")

    return {
        "prd_file": str(prd_path),
        "changelog_file": str(changelog_path),
        "docs_dir": str(docs_dir),
        "attached_doc": str(attached_path) if attached_path else None,
    }
