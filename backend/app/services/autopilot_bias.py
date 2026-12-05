"""Weekly behavior evidence using closed-order outcomes, not model judgments."""
from bisect import bisect_right
from statistics import mean

from app.services import autopilot_intelligence as intel

DAY = 86_400_000
MINIMUM = 5


def compare(rows, cutoff):
    rows = sorted((row for row in rows if row.get("archive") and cutoff - 90 * DAY <= row["closed_at"] <= cutoff),
                  key=lambda row: row["closed_at"])
    chase, ordinary, missing_sentiment = [], [], 0
    heavy_losses = [row["closed_at"] for row in rows if row["archive"]["return_pct"] <= -.015]
    after_loss, other = [], []
    for row in rows:
        archive = row["archive"]
        features = archive["entry"]["features"]
        if features["fear_greed"] is None or features["structure"] is None:
            missing_sentiment += 1
        elif features["structure"] == "BREAKOUT" and row["direction"] > 0:
            (chase if features["fear_greed"] > 80 else ordinary).append(archive["return_pct"] > 0)
        index = bisect_right(heavy_losses, row["opened_at"]) - 1
        if archive["mae"] is not None:
            selected = after_loss if index >= 0 and row["opened_at"] - heavy_losses[index] <= 30 * 60_000 else other
            selected.append(max(0, -archive["mae"]))
    enough_chase = min(len(chase), len(ordinary)) >= MINIMUM
    enough_loss = min(len(after_loss), len(other)) >= MINIMUM and mean(other) > 0
    chaser_win_rate = mean(chase) if enough_chase else None
    baseline_win_rate = mean(ordinary) if enough_chase else None
    drawdown_multiple = mean(after_loss) / mean(other) if enough_loss else None
    actions = []
    if enough_chase and chaser_win_rate < baseline_win_rate:
        actions.append({"kind": "OVERHEAT_HALF", "label": "开启情绪过热半仓限制"})
    if drawdown_multiple and drawdown_multiple > 1:
        actions.append({"kind": "LARGE_LOSS_COOLDOWN", "label": "开启大额亏损后 30 分钟冷静期锁"})
    return {"closed_trades": len(rows), "unverified_sentiment": missing_sentiment,
            "chase": {"overheated_count": len(chase), "comparison_count": len(ordinary), "win_rate": chaser_win_rate,
                      "comparison_win_rate": baseline_win_rate},
            "after_loss": {"exposed_count": len(after_loss), "comparison_count": len(other), "drawdown_multiple": drawdown_multiple},
            "recommended_controls": actions}


def report(user, event, rows):
    summary = compare(rows, event.occurred_at)
    intel.publish(user.id, event, "BEHAVIOR_AUDIT", "WEEKLY", 2, {
        "headline": "每周行为金融体检", "summary": f"近90日已归档 {summary['closed_trades']} 个完整持仓周期。",
        "audit": summary,
    }, cooldown=False)
