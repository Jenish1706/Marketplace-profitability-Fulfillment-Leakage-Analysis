"""Replay past weeks: build features, retrain every four weeks, decide on the model and measure it."""

from datetime import timedelta

import duckdb
import numpy as np
import pandas as pd

from delivery_promise.promise_model import FEATURES, REAL_DAYS_SQL, margin_rows, train_model
from delivery_promise.settings import (
    DECISION_PERIOD,
    FEATURE_SQL,
    FIRST_REPORT_WEEK,
    FIRST_RETRAIN_DATE,
    LAST_REPORT_WEEK,
    LAST_RETRAIN_DATE,
    MIN_ERROR_GAIN_DAYS,
    PERIODS,
    RESAMPLES,
    RETRAIN_DAYS,
    SAFETY_LEVELS,
    SEED,
)

ROWS_SQL = f"""
SELECT as_of, order_id, placed_date, delivered_date, baseline_days, marketplace_promise_days,
       CASE WHEN delivered_date IS NOT NULL  -- least and greatest skip NULL, so guard undelivered orders
            THEN {REAL_DAYS_SQL} END AS real_days,
       {", ".join(FEATURES)}
FROM weekly_features
ORDER BY placed_date, order_id
"""
MARGIN_COLUMNS = {"balanced": "margin_94", "careful": "margin_97"}  # named after the levels in SAFETY_LEVELS


def build_weekly_features(connection: duckdb.DuckDBPyConnection) -> int:
    """Run build_weekly_features.sql. Returns the number of rows in weekly_features."""
    connection.execute(FEATURE_SQL.read_text(encoding="utf-8"))
    return connection.execute("SELECT count(*) FROM weekly_features").fetchall()[0][0]


def replay_weeks(rows: pd.DataFrame) -> tuple[pd.DataFrame, object]:
    """Score each four-week block with a model that saw only orders delivered before the block began."""
    blocks = []
    retrain_date, booster = FIRST_RETRAIN_DATE, None
    while retrain_date <= LAST_RETRAIN_DATE:
        booster = train_model(rows, retrain_date)
        as_of = pd.to_datetime(rows["as_of"])
        start = pd.Timestamp(retrain_date)
        block = rows[(as_of >= start) & (as_of < start + pd.Timedelta(days=RETRAIN_DAYS))]
        correction = booster.predict(block[FEATURES].astype("float64"))
        likely = np.rint(block["baseline_days"].astype("float64") + correction).astype("int64")
        blocks.append(block.assign(model_days=likely))
        retrain_date += timedelta(days=RETRAIN_DAYS)
    return pd.concat(blocks, ignore_index=True), booster


def absolute_errors(rows: pd.DataFrame) -> pd.DataFrame:
    """How far each method was from the real delivery, one row per delivered order."""
    real = rows["real_days"].astype("float64")
    return pd.DataFrame(
        {
            "as_of": pd.to_datetime(rows["as_of"]),
            "baseline": (real - rows["baseline_days"].astype("float64")).abs(),
            "model": (real - rows["model_days"]).abs(),
        }
    )


def compare_errors(scored: pd.DataFrame, period: str) -> dict:
    """Errors of both methods on delivered orders, with a range made by resampling whole weeks."""
    first, last = (pd.Timestamp(day) for day in PERIODS[period])
    placed = pd.to_datetime(scored["placed_date"])
    rows = scored[(placed >= first) & (placed <= last) & scored["real_days"].notna()]
    errors = absolute_errors(rows)
    weekly = errors.assign(gain=errors["baseline"] - errors["model"]).groupby("as_of")["gain"].agg(["sum", "count"])
    picks = np.random.default_rng(SEED).integers(0, len(weekly), size=(RESAMPLES, len(weekly)))
    gains = weekly["sum"].to_numpy()[picks].sum(axis=1) / weekly["count"].to_numpy()[picks].sum(axis=1)
    low, high = np.percentile(gains, [2.5, 97.5])
    return {
        "from": PERIODS[period][0].isoformat(),
        "to": PERIODS[period][1].isoformat(),
        "orders": len(errors),
        "baseline_error": round(float(errors["baseline"].mean()), 4),
        "model_error": round(float(errors["model"].mean()), 4),
        "gain_days": round(float(errors["baseline"].mean() - errors["model"].mean()), 4),
        "gain_range": [round(float(low), 4), round(float(high), 4)],
        "weeks_better": int((weekly["sum"] > 0).sum()),
        "weeks": len(weekly),
    }


def decide_model(result: dict) -> dict:
    """Ship the model only if it clearly beats the baseline. The rule was fixed before the final period."""
    ship = result["gain_days"] >= MIN_ERROR_GAIN_DAYS and result["gain_range"][0] > 0
    keys = ("gain_days", "gain_range", "weeks_better", "weeks")
    return {
        "period": DECISION_PERIOD,
        "required_gain_days": MIN_ERROR_GAIN_DAYS,
        **{key: result[key] for key in keys},
        "ship": "lightgbm" if ship else "baseline",
    }


def store_predictions(connection: duckdb.DuckDBPyConnection, shipped: pd.DataFrame) -> None:
    """Save what we would have said, then add the margins worked out from those saved answers."""
    connection.register("shipped", shipped)
    connection.execute("""CREATE OR REPLACE TABLE predictions AS
        SELECT order_id, as_of::DATE AS as_of, likely_days::INT AS likely_days FROM shipped""")
    connection.unregister("shipped")
    weeks = [day.date() for day in pd.date_range(FIRST_REPORT_WEEK, LAST_REPORT_WEEK, freq="7D")]
    connection.register("margins", margin_rows(connection, weeks))
    balanced, careful = MARGIN_COLUMNS["balanced"], MARGIN_COLUMNS["careful"]
    connection.execute(f"""CREATE OR REPLACE TABLE predictions AS
        SELECT p.order_id, p.as_of, p.likely_days,
               coalesce(s.balanced, c.balanced)::INT AS {balanced},
               coalesce(s.careful, c.careful)::INT AS {careful}
        FROM predictions p JOIN orders o USING (order_id)
        LEFT JOIN margins s ON s.as_of::DATE = p.as_of AND s.customer_state = o.customer_state
        LEFT JOIN margins c ON c.as_of::DATE = p.as_of AND c.customer_state IS NULL""")
    connection.unregister("margins")


def promise_results(connection: duckdb.DuckDBPyConnection, period: str) -> dict:
    """Average promised days and share of late delivered orders, for the marketplace and for both safety settings.

    `at_marketplace_late_share` is an after-the-fact comparison: every balanced promise is moved by the same
    whole number of days until no more orders are late than under the marketplace's own promise.
    """
    columns = ", ".join(f"p.likely_days + p.{column} AS {name}" for name, column in MARGIN_COLUMNS.items())
    orders = connection.execute(
        f"""SELECT {REAL_DAYS_SQL} AS real_days, o.marketplace_promise_days AS marketplace, {columns}
            FROM predictions p JOIN orders o USING (order_id)
            WHERE o.delivered_date IS NOT NULL AND o.placed_date BETWEEN ? AND ?""",
        list(PERIODS[period]),
    ).df()

    def measured(promised: pd.Series) -> dict:
        late = (orders["real_days"] > promised).mean()
        return {"promise_days": round(float(promised.mean()), 4), "late_share": round(float(late), 4)}

    results = {name: measured(orders[name]) for name in ("marketplace", *MARGIN_COLUMNS)}
    beyond = np.sort(orders["real_days"] - orders["balanced"])
    late_theirs = int((orders["real_days"] > orders["marketplace"]).sum())
    shift = int(beyond[len(beyond) - late_theirs - 1])  # the smallest move that leaves no more late orders
    results["at_marketplace_late_share"] = {"shift_days": shift, **measured(orders["balanced"] + shift)}
    return results


def weekly_errors(scored: pd.DataFrame) -> list[dict]:
    """Both errors for every reported week."""
    rows = scored[scored["real_days"].notna() & (pd.to_datetime(scored["as_of"]) >= pd.Timestamp(FIRST_REPORT_WEEK))]
    errors = absolute_errors(rows)
    grouped = errors.groupby("as_of").agg(
        orders=("model", "size"), baseline=("baseline", "mean"), model=("model", "mean")
    )
    return [
        {
            "week": week.strftime("%Y-%m-%d"),
            "orders": int(n),
            "baseline_error": round(float(b), 4),
            "model_error": round(float(m), 4),
        }
        for week, n, b, m in grouped.itertuples()
    ]


def run_backtest(connection: duckdb.DuckDBPyConnection) -> tuple[dict, object | None]:
    """Write the `predictions` table and return (report, release booster).

    report holds `decision`, `late_targets`, `periods` and `weeks` as described in build_release.py.
    The booster is None when the baseline is shipped.
    """
    scored, booster = replay_weeks(connection.execute(ROWS_SQL).df())
    # The decision is made and recorded before anything about the final period is measured.
    decision = decide_model(compare_errors(scored, DECISION_PERIOD))
    use_model = decision["ship"] == "lightgbm"
    likely = scored["model_days"] if use_model else scored["baseline_days"]
    store_predictions(connection, scored[["order_id", "as_of"]].assign(likely_days=likely))
    periods = {name: compare_errors(scored, name) | promise_results(connection, name) for name in PERIODS}
    late_targets = {name: round(1 - level, 4) for name, level in SAFETY_LEVELS.items()}
    report = {"decision": decision, "late_targets": late_targets, "periods": periods, "weeks": weekly_errors(scored)}
    return report, booster if use_model else None
