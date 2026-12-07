"""Preflight and explicitly confirm an opening-balance cutover from a legacy SQLite copy."""
import argparse
from contextlib import closing
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from pydantic import Field

from app.schemas.cloud_workspace import Contract
from app.schemas.portfolio_ledger import Currency, Entry, PortfolioInput
from app.schemas.research_center import Target
from app.services.research_workflow import policy, portfolios, store, worker
from app.services import research_center_finance as finance

VERSION = "legacy-opening-v1"
TABLES = ("portfolio_positions", "portfolio_transactions", "cash_ledger", "corporate_actions")


class Mapping(Contract):
    source_key: str = Field(pattern=r"^[A-Za-z0-9_-]{3,80}$")
    legacy_id: int = Field(gt=0)
    legacy_owner: str = Field(min_length=1, max_length=80)
    target_owner: str = Field(min_length=1, max_length=80)
    opening_on: date
    currency: Currency
    positions: dict[int, Target]


def source_snapshot(source, mapping):
    with closing(sqlite3.connect(source.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        header = conn.execute("SELECT * FROM portfolios WHERE id=?", (mapping.legacy_id,)).fetchone()
        if not header or str(header["user_id"]) != mapping.legacy_owner:
            raise ValueError("legacy_ownership_not_confirmed")
        if mapping.opening_on < date.fromisoformat(header["updated_at"][:10]):
            raise ValueError("opening_date_precedes_legacy_snapshot")
        old = {"portfolio": dict(header)}
        for table in TABLES:
            rows = conn.execute(f"SELECT * FROM {table} WHERE portfolio_id=? ORDER BY id LIMIT ?",
                                (mapping.legacy_id, portfolios.MAX_ROWS+1)).fetchall()
            if len(rows) > portfolios.MAX_ROWS:
                raise ValueError("legacy_table_exceeds_preflight_limit")
            old[table] = [dict(row) for row in rows]
        return old


def preflight(source, mapping):
    old = source_snapshot(source, mapping)
    name = PortfolioInput(name=old["portfolio"]["name"], cost_method="average")
    source_sha = store.digest(old)
    positions = old["portfolio_positions"]
    if set(mapping.positions) != {row["id"] for row in positions}:
        raise ValueError("each_legacy_position_requires_a_confirmed_symbol")
    targets = {(target.market, finance.code_for(target.market, target.code)) for target in mapping.positions.values()}
    if len(targets) != len(positions):
        raise ValueError("legacy_symbol_mapping_collides")
    cash_history = old["cash_ledger"]
    cash = Decimal(str(cash_history[-1]["balance_after"] if cash_history else old["portfolio"]["initial_capital"]))
    if not cash.is_finite() or cash < 0:
        raise ValueError("unsupported_legacy_cash_balance")
    opening = []
    if cash:
        opening.append(Entry(trade_date=mapping.opening_on, action="deposit", currency=mapping.currency,
                             amount=cash, external_id="legacy:opening-cash"))
    for row in positions:
        target = mapping.positions[row["id"]]
        if row["code"].upper() != target.code.upper():
            raise ValueError("legacy_code_mapping_requires_manual_reconciliation")
        opening.append(Entry(trade_date=mapping.opening_on, action="opening", currency=mapping.currency,
                             instrument=target, quantity=row["quantity"], price=str(row["avg_cost"]),
                             external_id=f"legacy:position:{row['id']}"))
    opening = [portfolios.normalize(entry) for entry in opening]
    state = portfolios.replay(opening, name.cost_method)
    body = {"version": VERSION, "mapping": mapping.model_dump(mode="json"), "source_sha256": source_sha,
            "name": name.name, "ledger": [entry.model_dump(mode="json") for entry in opening],
            "excluded_history": {key: len(old[key]) for key in TABLES[1:]}, "reconciled_opening": state}
    return {**body, "digest": store.digest(body)}


def commit(source, mapping, confirmed_digest):
    if not policy.enabled() or "portfolio_ledger" not in finance.features() or not store.ready():
        raise ValueError("portfolio_storage_not_ready")
    if not worker.active_account(mapping.target_owner):
        raise ValueError("target_account_not_active")
    candidate = preflight(source, mapping)
    if candidate["digest"] != confirmed_digest:
        raise store.Conflict("Source or mapping changed after preflight.")
    owner = mapping.target_owner
    key = (mapping.source_key, mapping.legacy_id, VERSION)
    with store.connection() as conn:
        store.set_owner(conn, owner)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 731898))", (owner,))
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 731899))", (f"{key[0]}:{key[1]}",))
        receipt = conn.execute("""SELECT portfolio_id,digest FROM research_workflow.portfolio_migration_receipts
            WHERE source_key=%s AND legacy_id=%s AND version=%s""", key).fetchone()
        if receipt:
            if receipt["digest"] != confirmed_digest:
                raise store.Conflict("Legacy portfolio has a different migration receipt.")
            return {"portfolio_id": receipt["portfolio_id"], "digest": confirmed_digest}
        if conn.execute("SELECT count(*) AS count FROM research_workflow.portfolios WHERE owner_id=%s", (owner,)).fetchone()["count"] >= 15:
            raise store.QuotaExceeded("Target account reached the portfolio limit.")
        portfolio = uuid4()
        conn.execute("INSERT INTO research_workflow.portfolios(portfolio_id,owner_id,name,cost_method) VALUES(%s,%s,%s,'average')",
                     (portfolio, owner, candidate["name"]))
        added = conn.execute("""INSERT INTO research_workflow.portfolio_migration_receipts
            (source_key,legacy_id,version,owner_id,portfolio_id,digest) VALUES(%s,%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING RETURNING portfolio_id""", (*key, owner, portfolio, confirmed_digest)).fetchone()
        if added is None:
            raise store.Conflict("Legacy portfolio was already migrated.")
        opening = [Entry.model_validate(value) for value in candidate["ledger"]]
        if opening:
            portfolios.append(conn, owner, portfolio, portfolios.book(conn, owner, portfolio), [],
                              [(uuid4(), entry) for entry in opening])
        return {"portfolio_id": portfolio, "digest": confirmed_digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Read-only legacy SQLite backup")
    parser.add_argument("--mapping", type=Path, required=True, help="Operator-verified ownership, date, currency and symbol mapping JSON")
    parser.add_argument("--confirm", help="Exact preflight digest; omit to print a preflight without writing")
    args = parser.parse_args()
    mapping = Mapping.model_validate_json(args.mapping.read_text(encoding="utf-8-sig"))
    result = commit(args.source, mapping, args.confirm) if args.confirm else preflight(args.source, mapping)
    print(json.dumps(jsonable_encoder(result), ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
