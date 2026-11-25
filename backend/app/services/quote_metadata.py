from datetime import datetime, timedelta, timezone


MARKET_TIMEZONE = timezone(timedelta(hours=8))


def east_asia_quote_time(value: str, date_format: str) -> str | None:
    try:
        return datetime.strptime(value.strip(), date_format).replace(tzinfo=MARKET_TIMEZONE).isoformat()
    except ValueError:
        return None
