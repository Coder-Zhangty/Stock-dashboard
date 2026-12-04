"""A calendar of releases and schedules. Chart-study timestamps are not source evidence."""
import asyncio
from datetime import date, datetime, timedelta, UTC
import json
import re
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from app.schemas.research_center import Event, Target
from app.services import research_center_finance as finance, research_center_store as store, research_events as existing

MONTHS = {name: index for index, name in enumerate(
    "January February March April May June July August September October November December".split(), 1)}
BLS_KINDS = {"Consumer Price Index": "CPI", "Producer Price Index": "PPI", "Employment Situation": "Employment"}


def bls_calendar(text):
    body = re.sub(r"\r?\n[ \t]", "", text).replace("\r", "")
    if "BEGIN:VCALENDAR" not in body:
        raise ValueError("Invalid BLS calendar")
    out = []
    for block in body.split("BEGIN:VEVENT")[1:]:
        row = dict(line.split(":", 1) for line in block.splitlines() if ":" in line)
        summary = row.get("SUMMARY", "")
        category = next((label for prefix, label in BLS_KINDS.items() if summary.startswith(prefix)), None)
        start = next(((key, value) for key, value in row.items() if key.split(";", 1)[0] == "DTSTART"), None)
        if not category or not start:
            continue
        key, raw = start
        try:
            day = datetime.strptime(raw[:8], "%Y%m%d").date()
            stamp = None
            if re.fullmatch(r"\d{8}T\d{6}Z?", raw):
                timezone = UTC if raw.endswith("Z") else ZoneInfo("America/New_York")
                if "TZID=" in key and not any(value in key for value in ("America/New_York", "US-Eastern")) and timezone != UTC:
                    continue
                stamp = datetime.strptime(raw.rstrip("Z"), "%Y%m%dT%H%M%S").replace(tzinfo=timezone).astimezone(UTC)
            report = re.search(r"(?:for|[-–])\s+([A-Za-z]+ \d{4})", summary)
            uid = row.get("UID") or f"{category}:{report[1] if report else day}"
            if not re.fullmatch(r"[\w@:./+\s-]{1,160}", uid):
                uid = f"{category}:{report[1] if report else day}"
            cancelled = row.get("STATUS") == "CANCELLED"
            out.append(Event(event_id=f"bls:{uid}", title=summary, kind="macro", region="US", source="BLS",
                             url=existing.BLS, timezone="America/New_York", scheduled_date=day, scheduled_at=stamp,
                             report_period=report[1] if report else None, status="cancelled" if cancelled else "confirmed"))
        except ValueError:
            continue
    return out


def fed_calendar(text):
    soup = BeautifulSoup(text, "html.parser")
    panels = soup.select(".panel")
    out = []
    for panel in panels:
        heading = panel.select_one(".panel-heading")
        year = re.search(r"\b(20\d{2})\b", heading.get_text(" ", strip=True)) if heading else None
        if not year:
            continue
        for row in panel.select(".fomc-meeting"):
            month = row.select_one(".fomc-meeting__month")
            span = row.select_one(".fomc-meeting__date")
            months = re.findall(r"[A-Za-z]+", month.get_text(" ", strip=True)) if month else []
            days = re.findall(r"\d{1,2}", span.get_text(" ", strip=True)) if span else []
            if not months or not days or months[-1] not in MONTHS:
                continue
            try:
                day = date(int(year[1]), MONTHS[months[-1]], int(days[-1]))
            except ValueError:
                continue
            release = next((link["href"] for link in row.select("a[href]") if
                            re.fullmatch(r"/newsevents/pressreleases/monetary\d{8}a.htm", link["href"])), None)
            out.append(Event(event_id=f"fed:{year[1]}:{months[0]}", title="FOMC rate decision",
                             kind="macro", region="US", source="Federal Reserve", timezone="America/New_York",
                             url=urljoin(existing.FED, release) if release else existing.FED,
                             scheduled_date=day, occurred_date=day if release else None,
                             status="released" if release else "confirmed"))
    if not out:
        raise ValueError("No FOMC meetings matched the official calendar")
    return out


def china_releases(text, parser):
    return [Event(event_id=row.id, title=row.title, kind="macro", region="CN", source=row.source,
                  url=row.url, timezone="Asia/Shanghai", occurred_date=datetime.fromtimestamp(row.timestamp / 1000, UTC).date(),
                  status="released") for row in parser(text)]


def sources_for_calendar():
    return {
        "bls": (existing.BLS, bls_calendar, "BLS", "US"),
        "fed": (existing.FED, fed_calendar, "Federal Reserve", "US"),
        "nbs": (existing.NBS, lambda text: china_releases(text, existing.china_events), "NBS", "CN"),
        "pboc": (existing.PBOC, lambda text: china_releases(text, existing.pboc_events), "PBOC", "CN"),
    }


CN_CALENDAR = {
    "earnings": ("RPT_PUBLIC_BS_APPOIN", "FIRST_APPOINT_DATE", "https://data.eastmoney.com/bbsj/"),
    "dividend": ("RPT_SHAREBONUS_DET", "EX_DIVIDEND_DATE", "https://data.eastmoney.com/yjfp/"),
    "ipo": ("RPTA_APP_IPOAPPLY", "LISTING_DATE", "https://data.eastmoney.com/xg/xg/"),
}


def cn_corporate_event(kind, row, today):
    code = finance.code_for("CN", row["SECURITY_CODE"])
    name = row.get("SECURITY_NAME_ABBR") or row.get("SECURITY_NAME") or code
    report = row.get("REPORT_DATE")
    period = finance.local_day(report).isoformat() if report else None
    links = CN_CALENDAR[kind][2]
    if kind == "earnings":
        choices = [finance.local_day(row[key]) for key in ("FIRST_APPOINT_DATE", "FIRST_CHANGE_DATE", "SECOND_CHANGE_DATE", "THIRD_CHANGE_DATE")
                   if row.get(key)]
        when = finance.local_day(row["ACTUAL_PUBLISH_DATE"]) if row.get("ACTUAL_PUBLISH_DATE") else None
        if not choices or not period:
            return None
        return Event(event_id=f"eastmoney:{kind}:{code}:{period}", kind=kind, title=f"{name} · 定期报告", region="CN",
                     instrument=Target(market="CN", code=code), source="EastMoney", url=links, timezone="Asia/Shanghai",
                     report_period=period, scheduled_date=choices[-1], previous_scheduled_date=choices[-2] if len(choices) > 1 else None,
                     occurred_date=when if when and when <= today else None,
                     status="released" if when and when <= today else "rescheduled" if len(choices) > 1 else "confirmed")
    if kind == "dividend":
        day = finance.local_day(row["EX_DIVIDEND_DATE"])
        notice = finance.local_day(row["NOTICE_DATE"])
        if row.get("ASSIGN_PROGRESS") != "实施分配" or notice > today or notice >= day:
            return None
        amount = finance.num(row.get("PRETAX_BONUS_RMB"))
        return Event(event_id=f"eastmoney:{kind}:{code}:{period or day}", kind=kind, title=f"{name} · 除息", region="CN",
                     instrument=Target(market="CN", code=code), source="EastMoney", url=links, timezone="Asia/Shanghai",
                     report_period=period, scheduled_date=day, occurred_date=day if day < today else None,
                     status="released" if day < today else "confirmed", actual=amount / 10 if day < today and amount is not None else None,
                     unit="CNY/share")
    day = finance.local_day(row["LISTING_DATE"])
    actual = day < today and finance.num(row.get("OPEN_PRICE")) is not None
    reference = row.get("INFO_CODE")
    if reference and re.fullmatch(r"AN[0-9]{12,24}", reference):
        links = f"https://pdf.dfcfw.com/pdf/H2_{reference}_1.pdf"
    return Event(event_id=f"eastmoney:{kind}:{code}", kind=kind, title=f"{name} · 上市", region="CN",
                 instrument=Target(market="CN", code=code), source="EastMoney", url=links, timezone="Asia/Shanghai",
                 scheduled_date=day, occurred_date=day if actual else None,
                 status="released" if actual else "tentative")


async def cn_corporate_batch(kind):
    async def load():
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        report, field, _ = CN_CALENDAR[kind]
        lower = today - timedelta(days=93)
        raw = await finance.json_at("https://datacenter-web.eastmoney.com/api/data/v1/get", {
            "reportName": report, "columns": "ALL", "pageSize": 200,
            "sortColumns": field, "sortTypes": "-1", "filter": f"({field}>='{lower.isoformat()}')",
        })
        rows = (raw.get("result") or {}).get("data")
        if rows is None and raw.get("message") != "返回数据为空":
            raise ValueError("Invalid corporate calendar response")
        result = []
        for row in rows or []:
            try:
                if event := cn_corporate_event(kind, row, today):
                    result.append(event.model_dump(mode="json"))
            except (KeyError, TypeError, ValueError):
                continue
        return result
    if "eastmoney" not in finance.sources():
        return store.missing(f"EastMoney {kind}", "permission_denied", "source_not_enabled")
    return await store.refresh("calendar.cn", kind, f"EastMoney {kind}", 900, load)


async def release_batches(regions):
    async def load(id_, url, parser, source):
        async def fetch():
            events = parser(await existing.official_data(url, raw=True))
            payload = [row.model_dump(mode="json") for row in events]
            previous = await asyncio.to_thread(store.read, "calendar", id_)
            if previous and previous["payload"]:
                earlier = {row["event_id"]: row for row in json.loads(previous["payload"])}
                for row in payload:
                    old = earlier.get(row["event_id"])
                    if not old or row["status"] != "confirmed":
                        continue
                    if (row["scheduled_date"], row["scheduled_at"]) != (old["scheduled_date"], old["scheduled_at"]):
                        row["status"] = "rescheduled"
                        row["previous_scheduled_date"], row["previous_scheduled_at"] = old["scheduled_date"], old["scheduled_at"]
                    elif old["status"] == "rescheduled":
                        row["status"] = "rescheduled"
                        row["previous_scheduled_date"], row["previous_scheduled_at"] = old.get("previous_scheduled_date"), old.get("previous_scheduled_at")
            return payload

        if id_ not in finance.sources():
            return store.missing(source, "permission_denied", "source_not_enabled")
        return await store.refresh("calendar", id_, source, 900, fetch, keep=14 * store.DAY)

    items = [(key, url, parser, label) for key, (url, parser, label, region) in sources_for_calendar().items() if region in regions]
    return await asyncio.gather(*(load(*item) for item in items),
                                *(cn_corporate_batch(kind) for kind in CN_CALENDAR if "CN" in regions))


async def company_events(watched):
    def get_cached():
        output = []
        for market, code in watched:
            market = "CN" if market in {"SH", "SZ", "BJ"} else market
            permitted = {"US": "sec", "CN": "eastmoney", "HK": "hkex"}.get(market)
            if permitted not in finance.sources():
                continue
            row = store.read({"US": "filings.sec", "CN": "filings.cn", "HK": "filings.hk"}[market], code)
            if not row or not row["payload"]:
                continue
            for filing in json.loads(row["payload"]):
                if filing["kind"] not in {"earnings", "periodic"}:
                    continue
                output.append(Event(event_id=filing["id"], kind="earnings", title=filing["title"],
                                    region=market, instrument=Target(market=market, code=code),
                                    source=filing["source"], url=filing["url"], timezone=finance.TZ[market],
                                    occurred_at=filing["published_at"], occurred_date=filing["published_date"],
                                    report_period=filing["period_end"], status="released").model_dump(mode="json"))
        return output

    return await asyncio.to_thread(get_cached)


async def calendar(start, end, timezone_name, regions, kinds, watched, watchlist_only=False):
    timezone = ZoneInfo(timezone_name)
    batches, companies = await asyncio.gather(release_batches(regions), company_events(watched))
    statuses = [batch.coverage for batch in batches]
    if kinds & {"earnings", "dividend", "ipo"} and regions & {"US", "HK"}:
        statuses.append(store.missing("Corporate calendars", "partial" if companies else "unsupported",
                                      "company_schedules_and_ipo_not_verified").coverage)
    events = companies + [row for batch in batches for row in batch.data or []]
    selected = {}
    keys = {("CN" if market in {"SH", "SZ", "BJ"} else market, code) for market, code in watched}
    for row in events:
        if row["region"] not in regions or row["kind"] not in kinds:
            continue
        if watchlist_only and (not row["instrument"] or (row["instrument"]["market"], row["instrument"]["code"]) not in keys):
            continue
        stamp = row["occurred_at"] or row["scheduled_at"]
        local = datetime.fromisoformat(stamp).astimezone(timezone) if stamp else None
        day = local.date() if local else date.fromisoformat(row["occurred_date"] or row["scheduled_date"])
        if start <= day <= end:
            selected[row["event_id"]] = {**row, "display_date": day.isoformat(), "display_time": local.isoformat() if local else None}
    return sorted(selected.values(), key=lambda row: (row["display_date"], row["display_time"] or "", row["event_id"])), statuses


def default_range(zone):
    start = datetime.now(ZoneInfo(zone)).date()
    return start, start + timedelta(days=6)
