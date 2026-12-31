from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def today_ist() -> date:
    """Today's date in IST — the tracker always dates applications in IST,
    regardless of the server's local timezone."""
    return datetime.now(IST).date()


_GOOGLE_SHEETS_EPOCH = date(1899, 12, 30)


def normalize_tracker_date(value: object) -> str | None:
    if value is None:
        return None

    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return (_GOOGLE_SHEETS_EPOCH + timedelta(days=value)).isoformat()
        except OverflowError as exc:
            raise ValueError(f"Invalid date value: {value!r}") from exc

    text = str(value).strip()
    if not text:
        return None

    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        pass

    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass

    formats_with_year = (
        "%d %b %Y",
        "%d %B %Y",
        "%d %b %y",
        "%d %B %y",
        "%d-%b-%Y",
        "%d-%b-%y",
        "%b %d %Y",
        "%B %d %Y",
        "%b %d, %Y",
        "%B %d, %Y",
    )
    for date_format in formats_with_year:
        try:
            return datetime.strptime(text, date_format).date().isoformat()
        except ValueError:
            continue

    formats_without_year = ("%d %b", "%d %B", "%b %d", "%B %d")
    for date_format in formats_without_year:
        try:
            parsed = datetime.strptime(text, date_format).date()
            return parsed.replace(year=today_ist().year).isoformat()
        except ValueError:
            continue

    raise ValueError(f"Unsupported date format: {value!r}")


def resolve_applied_date(value: object = "") -> str:
    """Resolve an application date for saving: empty/'today' -> today (IST);
    any future date (e.g. an LLM guessing next January on Dec 31) is clamped
    back to today (IST) so a row can never be dated in the future.
    """
    today = today_ist()
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "today")):
        return today.isoformat()
    normalized = normalize_tracker_date(value)
    if normalized is None:
        return today.isoformat()
    if date.fromisoformat(normalized) > today:
        return today.isoformat()
    return normalized
