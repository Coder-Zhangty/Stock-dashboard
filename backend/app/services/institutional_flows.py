"""Derive auditable risk readings from explicitly normalized source records."""
from datetime import date
from decimal import Decimal

from app.services import market_sentiment


def enrich(dataset, rows, cutoff):
    if dataset not in {"etf_flows", "convertibles", "option_sweeps", "dragon_tiger", "pledges"}:
        return rows
    output = []
    for item in rows:
        values = {key: Decimal(value) for key, value in item["numbers"].items()}
        changes = {}
        if dataset == "etf_flows" and {"shares", "previous_shares"} <= values.keys():
            changes["change_in_shares"] = values["shares"] - values["previous_shares"]
            if item.get("currency") and "nav" in values and values["nav"] > 0:
                changes["implied_net_subscription"] = changes["change_in_shares"] * values["nav"]
        if dataset == "convertibles":
            if {"price", "conversion_premium_pct"} <= values.keys():
                changes["double_low"] = values["price"] + values["conversion_premium_pct"]
            if item.get("event_date") and item["labels"].get("event") == "confirmed_redemption":
                changes["days_to_redemption"] = (date.fromisoformat(item["event_date"]) - cutoff.date()).days
        if dataset == "option_sweeps" and "implied_volatility" in values:
            related = [float(row["numbers"]["implied_volatility"]) for row in rows if row is not item
                       and row["source"] == item["source"] and row["available_at"] < item["available_at"]
                       and row["labels"].get("contract") == item["labels"].get("contract") and row["labels"].get("contract")
                       and "implied_volatility" in row["numbers"]]
            if len(related) >= 30:
                changes["iv_sample_rank"] = market_sentiment.percentile(float(values["implied_volatility"]), related)
        if dataset == "dragon_tiger":
            seat = item["labels"].get("seat")
            labels = {"机构专用": "institution", "沪股通专用": "northbound", "深股通专用": "northbound"}
            item = {**item, "labels": {**item["labels"], "seat_class": labels.get(seat, item["labels"].get("seat_class", "unclassified"))}}
        if dataset == "pledges" and {"liquidation_price", "last_price"} <= values.keys() and values["last_price"] > 0:
            changes["distance_to_liquidation_pct"] = (values["last_price"] - values["liquidation_price"]) / values["last_price"] * 100
        output.append({**item, "numbers": {**item["numbers"], **{key: str(value) for key, value in changes.items()}}})
    return output
