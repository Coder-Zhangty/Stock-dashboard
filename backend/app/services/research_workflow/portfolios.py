"""Versioned cash and position ledger. Books are replayed before writes are committed."""
from collections import defaultdict, deque
import csv
from datetime import date
from decimal import Decimal, localcontext
import io
from uuid import uuid4

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.schemas.portfolio_ledger import Entry
from app.services import research_center_finance as finance
from app.services.research_workflow import store

MAX_ROWS = 4000
MAX_IMPORT = 500


def normalize(entry):
    if not 2000 <= entry.trade_date.year or entry.trade_date > finance.utcnow().date():
        raise ValueError("invalid_trade_date")
    if entry.instrument:
        symbol = entry.instrument
        # Blank or stripped-leading-zero identifiers are rejected instead of guessed.
        if symbol.market == "HK" and len(symbol.code) != 5:
            raise ValueError("ambiguous_hong_kong_code")
        code = finance.code_for(symbol.market, symbol.code)
        entry = entry.model_copy(update={"instrument": symbol.model_copy(update={"code": code})})
    return entry


def replay(entries, method):
    cash = defaultdict(Decimal)
    positions = defaultdict(deque)
    realized = defaultdict(Decimal)
    with localcontext() as context:
        context.prec = 42
        # Python's stable sort preserves the ledger sequence inside a trading date.
        for entry in sorted(entries, key=lambda row: row.trade_date):
            currency, action = entry.currency, entry.action
            key = (entry.instrument.market, entry.instrument.code, currency) if entry.instrument else None
            lots = positions[key] if key else None
            if action in {"opening", "buy"}:
                amount = entry.quantity * entry.price + entry.fee
                qty = entry.quantity
                if action == "buy":
                    cash[currency] -= amount
                if method == "average" and lots:
                    existing, basis = lots.popleft()
                    qty += existing
                    amount += basis
                lots.append((qty, amount))
            elif action == "sell":
                remaining, basis = entry.quantity, Decimal(0)
                while remaining:
                    if not lots:
                        raise ValueError("sell_exceeds_position")
                    qty, cost = lots.popleft()
                    matched = min(qty, remaining)
                    allocated = cost if matched == qty else cost * matched / qty
                    remaining -= matched
                    basis += allocated
                    if matched < qty:
                        lots.appendleft((qty - matched, cost - allocated))
                proceeds = entry.quantity * entry.price - entry.fee
                cash[currency] += proceeds
                realized[currency] += proceeds - basis
            elif action == "split":
                if not lots:
                    raise ValueError("split_without_position")
                positions[key] = deque((qty * entry.ratio, basis) for qty, basis in lots)
            elif action == "dividend":
                cash[currency] += entry.amount
                realized[currency] += entry.amount
            elif action == "deposit":
                cash[currency] += entry.amount
            else:
                cash[currency] -= entry.amount
            if cash[currency] < 0:
                raise ValueError("negative_cash_balance")
        return {"cash": {key: str(value) for key, value in sorted(cash.items())},
                "realized": {key: str(value) for key, value in sorted(realized.items())},
                "positions": [{"market": market, "code": code, "currency": currency,
                               "quantity": str(sum(qty for qty, _ in lots)), "basis": str(sum(cost for _, cost in lots))}
                              for (market, code, currency), lots in sorted(positions.items()) if lots]}


def book(conn, owner, portfolio, *, lock=False):
    statement = "SELECT * FROM research_workflow.portfolios WHERE owner_id=%s AND portfolio_id=%s"
    row = conn.execute(statement + (" FOR UPDATE" if lock else ""), (owner, portfolio)).fetchone()
    if row is None:
        raise LookupError
    return {key: value for key, value in row.items() if key != "owner_id"}


def entries(conn, owner, portfolio):
    return conn.execute("""
        SELECT base.entry_id,base.entry_order,COALESCE(correction.replacement,base.payload) AS payload
        FROM research_workflow.portfolio_ledger base
        LEFT JOIN LATERAL (
            SELECT revision,replacement FROM research_workflow.portfolio_corrections
            WHERE owner_id=base.owner_id AND portfolio_id=base.portfolio_id AND entry_id=base.entry_id
            ORDER BY revision DESC LIMIT 1
        ) correction ON true
        WHERE base.owner_id=%s AND base.portfolio_id=%s AND (correction.revision IS NULL OR correction.replacement IS NOT NULL)
        ORDER BY COALESCE((correction.replacement->>'trade_date')::date,base.trade_date),base.entry_order LIMIT %s
    """, (owner, portfolio, MAX_ROWS+1)).fetchall()


def create(owner, body):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 731898))", (owner,))
        count = conn.execute("SELECT count(*) AS count FROM research_workflow.portfolios WHERE owner_id=%s",
                             (owner,)).fetchone()["count"]
        if count >= 15:
            raise store.QuotaExceeded
        key = uuid4()
        conn.execute("INSERT INTO research_workflow.portfolios(portfolio_id,owner_id,name,cost_method) VALUES(%s,%s,%s,%s)",
                     (key, owner, body.name, body.cost_method))
        return book(conn, owner, key)


def listing(owner):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        return conn.execute("""
            SELECT portfolio_id,name,cost_method,revision,created_at FROM research_workflow.portfolios
            WHERE owner_id=%s ORDER BY created_at DESC LIMIT 15
        """, (owner,)).fetchall()


def view(owner, portfolio, *, limit=100, offset=0):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        metadata = book(conn, owner, portfolio, lock=True)
        rows = entries(conn, owner, portfolio)
        balance = replay([Entry.model_validate(row["payload"]) for row in rows], metadata["cost_method"])
        return {"portfolio": metadata, "total": len(rows), **balance,
                "items": [{"entry_id": row["entry_id"], **row["payload"]} for row in rows[offset:offset+limit]]}


def append(conn, owner, portfolio, metadata, previous, new):
    if conn.execute("""SELECT count(*) AS count FROM research_workflow.portfolio_ledger
        WHERE owner_id=%s AND portfolio_id=%s""", (owner, portfolio)).fetchone()["count"] + len(new) > MAX_ROWS:
        raise store.QuotaExceeded
    prior = [Entry.model_validate(row["payload"]) for row in previous]
    external = [entry.external_id for entry in [*prior, *(entry for _, entry in new)] if entry.external_id]
    if len(external) != len(set(external)):
        raise store.Conflict
    state = replay([*prior, *(entry for _, entry in new)], metadata["cost_method"])
    with conn.cursor() as cursor:
        cursor.executemany("""INSERT INTO research_workflow.portfolio_ledger(owner_id,portfolio_id,entry_id,trade_date,external_id,payload)
                        VALUES(%s,%s,%s,%s,%s,%s)""",
                           [(owner, portfolio, key, entry.trade_date, entry.external_id, Jsonb(entry.model_dump(mode="json")))
                            for key, entry in new])
    revision = conn.execute("""UPDATE research_workflow.portfolios SET revision=revision+1
                  WHERE owner_id=%s AND portfolio_id=%s RETURNING revision""", (owner, portfolio)).fetchone()["revision"]
    return {"revision": revision, "entry_ids": [str(key) for key, _ in new], **state}


def record(owner, portfolio, body):
    value = normalize(body.entry)
    with store.connection() as conn:
        store.set_owner(conn, owner)
        metadata = book(conn, owner, portfolio, lock=True)
        previous = entries(conn, owner, portfolio)
        existing = conn.execute("""SELECT payload FROM research_workflow.portfolio_ledger
            WHERE owner_id=%s AND portfolio_id=%s AND entry_id=%s""", (owner, portfolio, body.entry_id)).fetchone()
        if existing:
            if Entry.model_validate(existing["payload"]) != value:
                raise store.Conflict
            return {"revision": metadata["revision"], "entry_ids": [str(body.entry_id)]}
        if metadata["revision"] != body.revision:
            raise store.Conflict
        return append(conn, owner, portfolio, metadata, previous, [(body.entry_id, value)])


def correct(owner, portfolio, entry, request):
    replacement = normalize(request.replacement) if request.replacement else None
    reason = request.reason.strip()
    if not reason:
        raise ValueError("correction_reason_required")
    with store.connection() as conn:
        store.set_owner(conn, owner)
        metadata = book(conn, owner, portfolio, lock=True)
        retry = conn.execute("""SELECT entry_id,revision,reason,replacement FROM research_workflow.portfolio_corrections
            WHERE owner_id=%s AND portfolio_id=%s AND correction_id=%s""", (owner, portfolio, request.correction_id)).fetchone()
        if retry:
            old = Entry.model_validate(retry["replacement"]) if retry["replacement"] else None
            if (retry["entry_id"], retry["revision"]-1, retry["reason"], old) != (entry, request.revision, reason, replacement):
                raise store.Conflict
            return {"revision": retry["revision"], "correction_id": request.correction_id}
        if metadata["revision"] != request.revision:
            raise store.Conflict
        current = entries(conn, owner, portfolio)
        baseline = next((row["payload"] for row in current if row["entry_id"] == entry), None)
        if baseline is None:
            raise LookupError
        prior = Entry.model_validate(baseline)
        if replacement and (replacement.external_id != prior.external_id or replacement == prior):
            raise ValueError("correction_requires_changed_entry_and_same_external_id")
        active = [replacement if row["entry_id"] == entry else Entry.model_validate(row["payload"])
                  for row in sorted(current, key=lambda row: row["entry_order"]) if row["entry_id"] != entry or replacement]
        replay(active, metadata["cost_method"])
        revision = metadata["revision"] + 1
        conn.execute("""INSERT INTO research_workflow.portfolio_corrections
            (owner_id,portfolio_id,correction_id,entry_id,revision,reason,before,replacement)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""", (owner, portfolio, request.correction_id, entry, revision, reason,
                                             Jsonb(baseline), Jsonb(replacement.model_dump(mode="json")) if replacement else None))
        conn.execute("UPDATE research_workflow.portfolios SET revision=%s WHERE owner_id=%s AND portfolio_id=%s",
                     (revision, owner, portfolio))
        return {"revision": revision, "correction_id": request.correction_id}


def correction_history(owner, portfolio):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        book(conn, owner, portfolio)
        return conn.execute("""SELECT correction_id,entry_id,created_at,revision,reason,before,replacement
            FROM research_workflow.portfolio_corrections WHERE owner_id=%s AND portfolio_id=%s ORDER BY revision DESC LIMIT 100
        """, (owner, portfolio)).fetchall()


def parse(text):
    rows = []
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    if not reader.fieldnames or not {"trade_date", "action", "currency"} <= set(reader.fieldnames):
        raise ValueError("portfolio_csv_columns_required")
    if len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError("duplicate_csv_columns")
    fields = {"trade_date", "action", "currency", "market", "code", "quantity", "price", "amount", "ratio", "fee", "external_id"}
    if set(reader.fieldnames) - fields:
        raise ValueError("unknown_csv_column")
    try:
        for raw in reader:
            if len(rows) >= MAX_IMPORT or None in raw:
                raise ValueError("invalid_portfolio_csv_size")
            values = {key: value.strip() for key, value in raw.items() if value and value.strip()}
            market, code = values.pop("market", None), values.pop("code", None)
            if market or code:
                values["instrument"] = {"market": market, "code": code}
            try:
                entry = normalize(Entry.model_validate(values))
            except (ValidationError, ValueError):
                rows.append({"row": reader.line_num, "entry": None, "error": "invalid_ledger_entry"})
            else:
                rows.append({"row": reader.line_num, "entry": entry.model_dump(mode="json"), "error": None})
    except csv.Error as exc:
        raise ValueError("invalid_portfolio_csv") from exc
    if not rows:
        raise ValueError("empty_portfolio_import")
    return rows


def preview(owner, portfolio, text):
    candidates = parse(text)
    with store.connection() as conn:
        store.set_owner(conn, owner)
        metadata = book(conn, owner, portfolio, lock=True)
        existing = entries(conn, owner, portfolio)
        ids = {row["external_id"] for row in conn.execute("""SELECT external_id FROM research_workflow.portfolio_ledger
            WHERE owner_id=%s AND portfolio_id=%s AND external_id IS NOT NULL""", (owner, portfolio))}
        digests = {store.digest(row["payload"]) for row in existing}
        for candidate in candidates:
            row = candidate["entry"]
            if row:
                key = row["external_id"]
                fingerprint = store.digest(row)
                if key and key in ids or fingerprint in digests:
                    candidate["error"] = "duplicate_ledger_entry"
                if key:
                    ids.add(key)
                digests.add(fingerprint)
        plan = uuid4()
        conn.execute("""DELETE FROM research_workflow.portfolio_imports WHERE owner_id=%s AND portfolio_id=%s
            AND expires_at<=now() AND receipt IS NULL""", (owner, portfolio))
        pending = conn.execute("""SELECT count(*) AS count FROM research_workflow.portfolio_imports
                WHERE owner_id=%s AND portfolio_id=%s AND receipt IS NULL""", (owner, portfolio)).fetchone()["count"]
        if pending >= 5:
            raise store.QuotaExceeded
        conn.execute("""INSERT INTO research_workflow.portfolio_imports(owner_id,portfolio_id,plan_id,base_revision,payload)
            VALUES(%s,%s,%s,%s,%s)""", (owner, portfolio, plan, metadata["revision"], Jsonb(candidates)))
        entries_to_check = [Entry.model_validate(row["entry"]) for row in candidates if not row["error"]]
        try:
            replay([*(Entry.model_validate(row["payload"]) for row in existing), *entries_to_check], metadata["cost_method"])
        except ValueError as exc:
            replay_error = str(exc)
        else:
            replay_error = None
        return {"plan_id": plan, "revision": metadata["revision"], "items": candidates, "replay_error": replay_error}


def commit(owner, portfolio, request):
    selected = sorted(set(request.rows))
    if len(selected) != len(request.rows):
        raise ValueError("duplicate_row_selection")
    with store.connection() as conn:
        store.set_owner(conn, owner)
        metadata = book(conn, owner, portfolio, lock=True)
        plan = conn.execute("""SELECT *,expires_at>now() AS current FROM research_workflow.portfolio_imports
             WHERE owner_id=%s AND portfolio_id=%s AND plan_id=%s""", (owner, portfolio, request.plan_id)).fetchone()
        if not plan:
            raise LookupError
        if plan["receipt"]:
            if plan["receipt"]["rows"] != selected:
                raise store.Conflict
            return plan["receipt"]
        if not plan["current"] or plan["base_revision"] != metadata["revision"]:
            raise store.Conflict
        available = {row["row"]: row["entry"] for row in plan["payload"] if not row["error"]}
        if not set(selected) <= available.keys():
            raise ValueError("invalid_import_selection")
        previous = entries(conn, owner, portfolio)
        result = append(conn, owner, portfolio, metadata, previous,
                        [(uuid4(), Entry.model_validate(available[row])) for row in selected])
        result["rows"] = selected
        conn.execute("""UPDATE research_workflow.portfolio_imports SET receipt=%s,payload='[]'::jsonb
            WHERE owner_id=%s AND portfolio_id=%s AND plan_id=%s""", (Jsonb(result), owner, portfolio, request.plan_id))
        return result
