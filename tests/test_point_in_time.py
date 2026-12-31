"""The weekly features may only use the past, and the committed report matches the numbers measured in planning."""

import json
from datetime import date

import duckdb
import pytest

from delivery_promise.load_event_warehouse import load_event_warehouse
from delivery_promise.run_backtest import build_weekly_features, decide_model
from delivery_promise.settings import RELEASE_DIR, REPORT_FILE, WAREHOUSE_PATH

WEEK = date(2017, 5, 1)
PAST_ONLY = """order_id, usual_handling_days, usual_travel_days, handling_level, travel_level,
               seller_orders, route_orders, baseline_days"""
MADE_UP_EVENTS = """
CREATE TABLE made_up AS
SELECT 'o' || i AS order_id, DATE '2017-03-06' + (i % 90)::INT AS placed, 's' || (i % 5) AS seller_id,
       CASE WHEN i % 5 < 3 THEN 'SP' ELSE 'PR' END AS seller_state,
       CASE WHEN i % 3 = 0 THEN 'RJ' ELSE 'BA' END AS customer_state,
       (1 + i % 4 + (i % 90) // 30)::INT AS handling, (2 + i % 9 + (i % 90) // 20)::INT AS travel
FROM range(2000) t(i);
CREATE TABLE events AS
SELECT order_id || ':' || event_type AS event_id, event_type, event_date, order_id,
       CASE WHEN event_type = 'placed' THEN 10 END AS placed_hour,
       CASE WHEN event_type = 'placed' THEN seller_id END AS seller_id,
       CASE WHEN event_type = 'placed' THEN seller_state END AS seller_state,
       CASE WHEN event_type = 'placed' THEN '01000' END AS seller_zip,
       CASE WHEN event_type = 'placed' THEN customer_state END AS customer_state,
       CASE WHEN event_type = 'placed' THEN '20000' END AS customer_zip,
       1 AS item_count, 10.0 AS price, 5.0 AS freight, 100.0 AS weight_g, 1000.0 AS volume_cm3,
       0 AS pays_by_boleto, 20 AS marketplace_promise_days
FROM (SELECT *, 'placed' AS event_type, placed AS event_date FROM made_up
      UNION ALL SELECT *, 'handed_to_carrier', placed + handling FROM made_up
      UNION ALL SELECT *, 'delivered', placed + handling + travel FROM made_up);
"""
CHANGES = {
    "nothing": "SELECT 1",
    "later dates": f"UPDATE events SET event_date = event_date + 40 WHERE event_date >= '{WEEK}' "
    "AND event_type <> 'placed'",
    "removed": f"DELETE FROM events WHERE event_date >= '{WEEK}' AND event_type <> 'placed'",
    "the past": f"UPDATE events SET event_date = event_date - 3 WHERE event_date < '{WEEK}' "
    "AND event_type = 'delivered'",
}


def made_up_features(folder, change: str) -> list[tuple]:
    """Write made-up event files, load them the normal way and return the features of one week."""
    folder.mkdir()
    with duckdb.connect() as source:
        source.execute(MADE_UP_EVENTS)
        source.execute(CHANGES[change])
        source.execute(f"COPY events TO '{(folder / 'order_events_2017_03.parquet').as_posix()}' (FORMAT parquet)")
        source.execute(f"""COPY (SELECT * FROM (VALUES ('01000', 'SP', -23.5, -46.6), ('20000', 'RJ', -22.9, -43.2))
            t(zip, state, lat, lng)) TO '{(folder / "places.parquet").as_posix()}' (FORMAT parquet)""")
    load_event_warehouse(folder, folder / "test.duckdb")
    with duckdb.connect(str(folder / "test.duckdb")) as connection:
        build_weekly_features(connection)
        return features_of_week(connection, WEEK)


def features_of_week(connection, week: date) -> list[tuple]:
    query = f"SELECT {PAST_ONLY} FROM weekly_features WHERE as_of = ? ORDER BY order_id"
    return connection.execute(query, [week]).fetchall()


@pytest.mark.parametrize("change", ["later dates", "removed"])
def test_changing_the_future_leaves_the_week_unchanged(tmp_path, change):
    before = made_up_features(tmp_path / "before", "nothing")
    assert before and {row[3] for row in before} != {"country"}
    assert made_up_features(tmp_path / "after", change) == before


def test_the_check_notices_a_change_in_the_past(tmp_path):
    before = made_up_features(tmp_path / "before", "nothing")
    assert made_up_features(tmp_path / "after", "the past") != before


@pytest.mark.skipif(not WAREHOUSE_PATH.exists(), reason="run the pipeline first")
def test_real_data_features_do_not_move_when_the_future_changes():
    week = date(2018, 2, 5)
    with duckdb.connect() as connection:
        connection.execute(f"ATTACH '{WAREHOUSE_PATH.as_posix()}' AS real (READ_ONLY)")
        connection.execute("CREATE TABLE orders AS SELECT * FROM real.orders")
        build_weekly_features(connection)
        before = features_of_week(connection, week)
        for column in ("handed_date", "delivered_date"):
            connection.execute(f"UPDATE orders SET {column} = {column} + 45 WHERE {column} >= ?", [week])
        build_weekly_features(connection)
        assert len(before) > 1000
        assert features_of_week(connection, week) == before


@pytest.mark.parametrize(
    "gain, low, ship", [(0.46, 0.35, "lightgbm"), (0.29, 0.10, "baseline"), (0.50, -0.01, "baseline")]
)
def test_model_ships_only_when_clearly_better(gain, low, ship):
    result = {"gain_days": gain, "gain_range": [low, 1.0], "weeks_better": 10, "weeks": 18}
    assert decide_model(result)["ship"] == ship


@pytest.mark.skipif(not (RELEASE_DIR / REPORT_FILE).exists(), reason="no release yet")
def test_committed_report_matches_the_planned_measurements():
    report = json.loads((RELEASE_DIR / REPORT_FILE).read_text(encoding="utf-8"))
    measured = {
        # period: baseline error, model error, then (promise days, late share) per kind of promise
        "tune": (5.389, 4.856, (24.4, 0.065), (18.3, 0.144), (21.1, 0.094)),
        "decide": (6.249, 5.790, (24.8, 0.108), (25.0, 0.102), (28.9, 0.067)),
        "final": (3.572, 3.485, (22.0, 0.044), (16.8, 0.077), (19.8, 0.041)),
    }
    for period, (baseline, model, *promises) in measured.items():
        found = report["periods"][period]
        assert found["baseline_error"] == pytest.approx(baseline, abs=0.01)
        assert found["model_error"] == pytest.approx(model, abs=0.05)
        for name, (days, late) in zip(("marketplace", "balanced", "careful"), promises, strict=True):
            assert found[name]["promise_days"] == pytest.approx(days, abs=0.5)
            assert found[name]["late_share"] == pytest.approx(late, abs=0.005)
    assert report["monitor"]["normal_open_share"] == pytest.approx(0.258, abs=0.001)
    assert report["monitor"]["alert_weeks"] == [
        "2017-11-20", "2017-11-27", "2017-12-04", "2017-12-11", "2017-12-18", "2018-01-29", "2018-02-05",
        "2018-02-12", "2018-02-19", "2018-02-26", "2018-03-05", "2018-03-12", "2018-03-19", "2018-05-14",
    ]  # fmt: skip
