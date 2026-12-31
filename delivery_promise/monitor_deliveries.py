"""Alert when too many of a week's orders are still open at the same age."""

import duckdb

from delivery_promise.settings import (
    ALERT_FACTOR,
    EARLY_WEEKS_FROM,
    FIRST_REPORT_WEEK,
    LAST_REPORT_WEEK,
    MONITOR_FIRST_WEEK,
    NORMAL_LAST_WEEK,
    OPEN_AFTER_DAYS,
)

# Every week is judged at the same age. An order that never arrived is still open.
OPEN_SHARE_SQL = f"""
SELECT date_trunc('week', placed_date)::DATE AS week,
       avg(coalesce(date_diff('day', placed_date, delivered_date) > {OPEN_AFTER_DAYS}, true)::INT) AS open_share
FROM orders
WHERE placed_date >= ? AND placed_date < ?::DATE + 7
GROUP BY 1 ORDER BY 1
"""


def monitor_deliveries(connection: duckdb.DuckDBPyConnection) -> dict:
    """Return {"monitor": {...}, "weeks": {"2017-07-03": {"open_share": float, "alert": bool | None}}}.

    `monitor` holds open_after_days, alert_factor, first_judged_week, normal_open_share, alert_weeks and,
    for the weeks from early_weeks_from that are not judged, early_weeks and early_weeks_above_limit.
    `alert` is None for weeks before the first judged week.
    """
    shares = dict(connection.execute(OPEN_SHARE_SQL, [EARLY_WEEKS_FROM, LAST_REPORT_WEEK]).fetchall())
    normal_weeks = [share for week, share in shares.items() if MONITOR_FIRST_WEEK <= week <= NORMAL_LAST_WEEK]
    if not normal_weeks:
        raise ValueError("the warehouse has no orders in the weeks that define the normal level")
    normal = sum(normal_weeks) / len(normal_weeks)
    limit = ALERT_FACTOR * normal
    weeks = {
        week.isoformat(): {
            "open_share": round(share, 4),
            "alert": bool(share >= limit) if week >= MONITOR_FIRST_WEEK else None,
        }
        for week, share in shares.items()
        if week >= FIRST_REPORT_WEEK
    }
    early = [share for week, share in shares.items() if week < MONITOR_FIRST_WEEK]
    summary = {
        "open_after_days": OPEN_AFTER_DAYS,
        "alert_factor": ALERT_FACTOR,
        "first_judged_week": MONITOR_FIRST_WEEK.isoformat(),
        "normal_open_share": round(normal, 4),
        "alert_weeks": [week for week, row in weeks.items() if row["alert"]],
        "early_weeks_from": EARLY_WEEKS_FROM.isoformat(),
        "early_weeks": len(early),
        "early_weeks_above_limit": sum(share >= limit for share in early),
    }
    return {"monitor": summary, "weeks": weeks}
