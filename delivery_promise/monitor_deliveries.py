"""Alert when too many of a week's orders are still open at the same age."""

import duckdb


def monitor_deliveries(connection: duckdb.DuckDBPyConnection) -> dict:
    """Return {"monitor": {...}, "weeks": {"2017-07-03": {"open_share": float, "alert": bool | None}}}.

    `monitor` holds open_after_days, alert_factor, first_judged_week, normal_open_share, alert_weeks and
    unjudged_weeks_above_limit. `alert` is None for weeks before the first judged week.
    """
    raise NotImplementedError
