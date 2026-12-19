"""Calendar / date dimension generator connector (with Polish holidays support)."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from pbi_cli.context import ConfigError, RunContext
from pbi_cli.registry import register_connector

_MONTH_NAMES = {
    "pl": [
        "Styczeń", "Luty", "Marzec", "Kwiecień", "Maj", "Czerwiec",
        "Lipiec", "Sierpień", "Wrzesień", "Październik", "Listopad", "Grudzień",
    ],
    "en": [
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ],
}

_MONTH_SHORT = {
    "pl": ["Sty", "Lut", "Mar", "Kwi", "Maj", "Cze", "Lip", "Sie", "Wrz", "Paź", "Lis", "Gru"],
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
}

_DAY_NAMES = {
    "pl": ["Poniedziałek", "Wtorek", "Środa", "Czwartek", "Piątek", "Sobota", "Niedziela"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
}


def _easter_sunday(year: int) -> date:
    """Compute Gregorian Easter Sunday using the Meeus/Jones/Butcher algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _polish_holidays(year: int) -> dict[date, str]:
    easter = _easter_sunday(year)
    holidays = {
        date(year, 1, 1): "Nowy Rok",
        date(year, 1, 6): "Święto Trzech Króli",
        easter: "Wielkanoc",
        easter + timedelta(days=1): "Poniedziałek Wielkanocny",
        date(year, 5, 1): "Święto Pracy",
        date(year, 5, 3): "Święto Konstytucji 3 Maja",
        easter + timedelta(days=49): "Zielone Świątki",
        easter + timedelta(days=60): "Boże Ciało",
        date(year, 8, 15): "Wniebowzięcie NMP",
        date(year, 11, 1): "Wszystkich Świętych",
        date(year, 11, 11): "Narodowe Święto Niepodległości",
        date(year, 12, 25): "Boże Narodzenie (pierwszy dzień)",
        date(year, 12, 26): "Boże Narodzenie (drugi dzień)",
    }
    if year >= 2025:
        holidays[date(year, 12, 24)] = "Wigilia Bożego Narodzenia"
    return holidays


@register_connector("calendar")
def calendar_connector(
    ctx: RunContext,
    start_date: str = "2024-01-01",
    end_date: str = "2027-12-31",
    locale: str = "pl",
    fiscal_year_start_month: int | str = 1,
    holidays: str = "pl",
) -> pl.DataFrame:
    """Generate a Power BI-ready `dim_calendar` table with optional Polish holidays."""
    if locale not in _MONTH_NAMES:
        raise ConfigError(f"Unsupported locale '{locale}'. Use 'pl' or 'en'.")
    fy_start = int(fiscal_year_start_month)
    if not 1 <= fy_start <= 12:
        raise ConfigError("fiscal_year_start_month must be between 1 and 12.")

    start = date.fromisoformat(str(start_date))
    end = date.fromisoformat(str(end_date))
    if end < start:
        raise ConfigError("end_date must be on or after start_date.")

    holiday_map: dict[date, str] = {}
    if holidays == "pl":
        for yr in range(start.year, end.year + 1):
            holiday_map.update(_polish_holidays(yr))
    elif holidays != "none":
        raise ConfigError(f"Unsupported holidays value '{holidays}'. Use 'pl' or 'none'.")

    months = _MONTH_NAMES[locale]
    months_short = _MONTH_SHORT[locale]
    days = _DAY_NAMES[locale]

    rows: list[dict[str, object]] = []
    current = start
    while current <= end:
        iso_year, iso_week, dow = current.isocalendar()
        quarter = (current.month - 1) // 3 + 1
        next_month = (
            date(current.year + 1, 1, 1)
            if current.month == 12
            else date(current.year, current.month + 1, 1)
        )
        month_start = date(current.year, current.month, 1)
        month_end = next_month - timedelta(days=1)
        is_weekend = dow >= 6
        holiday_name = holiday_map.get(current)
        is_holiday = holiday_name is not None

        if fy_start == 1:
            fiscal_year = current.year
            fiscal_month = current.month
        else:
            fiscal_year = current.year + (1 if current.month >= fy_start else 0)
            fiscal_month = ((current.month - fy_start) % 12) + 1
        fiscal_quarter = (fiscal_month - 1) // 3 + 1

        rows.append(
            {
                "date_key": current.year * 10000 + current.month * 100 + current.day,
                "date": current,
                "year": current.year,
                "quarter": quarter,
                "quarter_label": f"{current.year}-Q{quarter}",
                "month": current.month,
                "month_name": months[current.month - 1],
                "month_short": months_short[current.month - 1],
                "year_month": f"{current.year}-{current.month:02d}",
                "month_start": month_start,
                "month_end": month_end,
                "iso_year": iso_year,
                "iso_week": iso_week,
                "day": current.day,
                "day_of_week": dow,
                "day_name": days[dow - 1],
                "is_weekend": is_weekend,
                "is_holiday": is_holiday,
                "holiday_name": holiday_name,
                "is_working_day": not is_weekend and not is_holiday,
                "fiscal_year": fiscal_year,
                "fiscal_quarter": fiscal_quarter,
            }
        )
        current += timedelta(days=1)

    return pl.DataFrame(rows)
