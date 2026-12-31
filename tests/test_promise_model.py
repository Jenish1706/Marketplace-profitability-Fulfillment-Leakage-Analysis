"""Guard the three things the release relies on: same scores, no future data, correct margins."""

from datetime import date, timedelta

import duckdb
import numpy as np
import pandas as pd

from delivery_promise.promise_model import (
    FEATURES,
    export_trees,
    feature_values,
    margin_for,
    margin_rows,
    score_trees,
    train_model,
)

RETRAIN_DATE = date(2018, 3, 5)
NEVER_MISSING_IN_TRAINING = "distance_km"


def made_up_orders(count: int, seed: int) -> pd.DataFrame:
    """Orders delivered before RETRAIN_DATE, with gaps in every feature except one."""
    random = np.random.default_rng(seed)
    features = pd.DataFrame(random.uniform(-5, 50, (count, len(FEATURES))), columns=FEATURES)
    gaps = pd.DataFrame(random.random(features.shape) < 0.2, columns=FEATURES)
    gaps[NEVER_MISSING_IN_TRAINING] = False
    days = 5 + features[NEVER_MISSING_IN_TRAINING] / 5 + features["weight_g"] / 10
    days = (days + 8 * gaps["price"] + random.integers(0, 4, count)).round()
    placed = pd.Timestamp("2017-09-01") + pd.to_timedelta(random.integers(0, 120, count), unit="D")
    return features.mask(gaps).assign(
        order_id=[f"order-{number:05d}" for number in range(count)],
        placed_date=placed,
        delivered_date=placed + pd.to_timedelta(days, unit="D"),
        baseline_days=10,
    )


def test_plain_python_scores_equal_lightgbm():
    booster = train_model(made_up_orders(3000, seed=1), RETRAIN_DATE)
    scoring = made_up_orders(500, seed=2)
    scoring.loc[::3, NEVER_MISSING_IN_TRAINING] = np.nan
    scoring.loc[0, FEATURES] = np.nan
    trees = export_trees(booster)
    ours = [score_trees(trees, feature_values(row)) for row in scoring.to_dict("records")]

    np.testing.assert_allclose(ours, booster.predict(scoring[FEATURES]), rtol=0, atol=1e-9)
    used = {node[0] for tree in trees for node in tree}
    assert {FEATURES.index(NEVER_MISSING_IN_TRAINING), FEATURES.index("price")} <= used


def test_training_ignores_orders_delivered_on_or_after_the_retrain_date():
    past = made_up_orders(1500, seed=3)
    later = made_up_orders(600, seed=4)
    later["order_id"] = "later-" + later["order_id"]
    on_the_day = pd.Timestamp(RETRAIN_DATE)
    later["delivered_date"] = [on_the_day + timedelta(days=number % 30) for number in range(len(later))]
    everything = pd.concat([later, past], ignore_index=True)

    expected = train_model(past, RETRAIN_DATE).predict(past[FEATURES])
    actual = train_model(everything, RETRAIN_DATE).predict(past[FEATURES])

    np.testing.assert_array_equal(actual, expected)


# Week 2018-03-05: its 60-day window starts on 2018-01-04. Every likely time is 5 days.
MARGIN_ORDERS = [  # state, orders, placed, delivered
    ("SP", 88, date(2018, 1, 4), date(2018, 1, 11)),  # 2 days late, placed on the first day of the window
    ("SP", 3, date(2018, 2, 23), date(2018, 3, 4)),  # 4 late, arrived the day before the week
    ("SP", 4, date(2018, 2, 1), date(2018, 2, 15)),  # 9 late
    ("SP", 3, date(2018, 2, 19), None),  # on the way for 14 days: at least 9 late so far
    ("SP", 1, date(2018, 2, 1), date(2018, 3, 5)),  # arrives in the week itself: at least 27 late so far
    ("SP", 1, date(2018, 1, 24), None),  # on the way for 40 days: at least 35 late so far
    ("SP", 20, date(2018, 1, 23), None),  # on the way for 41 days: lost, left out
    ("SP", 30, date(2018, 1, 3), date(2018, 2, 20)),  # placed before the window
    ("RJ", 99, date(2018, 2, 1), date(2018, 2, 5)),  # 1 day early, one order short of its own margin
]


def warehouse_with(groups: list[tuple]) -> duckdb.DuckDBPyConnection:
    """An orders and a predictions table holding `count` copies of every group."""
    orders = [(state, placed, delivered) for state, count, placed, delivered in groups for _ in range(count)]
    connection = duckdb.connect()
    connection.execute("CREATE TABLE orders (order_id INT, customer_state TEXT, placed_date DATE, delivered_date DATE)")
    connection.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", [(n, *row) for n, row in enumerate(orders)])
    connection.execute("CREATE TABLE predictions AS SELECT order_id, 5 AS likely_days FROM orders")
    return connection


def test_margins_match_the_example_worked_out_by_hand():
    # SP, 100 orders counted. Share still to come: 0.12 after 2 days late, 0.09 after 4, 0.05 after 9 and no lower,
    # so 6 in 100 is reached at 9 days and 3 in 100 never: the largest delay seen, 35, is used.
    # Country, 199 orders: 12/199 after 2 days late (just above 0.06), 9/199 after 4, 5/199 after 9.
    margins = margin_rows(warehouse_with(MARGIN_ORDERS), [date(2018, 1, 1), RETRAIN_DATE])
    records = margins.to_dict("records")

    assert [row["as_of"].date() for row in records] == [RETRAIN_DATE, RETRAIN_DATE]
    country, state = records
    assert country["customer_state"] is None
    assert (country["orders"], country["balanced"], country["careful"]) == (199, 4, 9)
    assert state["customer_state"] == "SP"
    assert (state["orders"], state["balanced"], state["careful"]) == (100, 9, 35)


def test_margins_do_not_change_when_the_future_does():
    connection = warehouse_with(MARGIN_ORDERS)
    before = margin_rows(connection, [RETRAIN_DATE])
    connection.execute("UPDATE orders SET delivered_date = NULL WHERE delivered_date >= ?", [RETRAIN_DATE])
    connection.execute("INSERT INTO orders SELECT order_id + 1000, customer_state, ?, NULL FROM orders", [RETRAIN_DATE])
    connection.execute("INSERT INTO predictions SELECT order_id + 1000, likely_days FROM predictions")
    pd.testing.assert_frame_equal(margin_rows(connection, [RETRAIN_DATE]), before)


def test_with_no_order_on_the_way_the_margin_is_the_plain_quantile():
    random = np.random.default_rng(11)
    delays = {
        "SP": [0] * 93 + [1] + [2] * 3 + [3] * 3,  # exactly 94% at 1 day late and 97% at 2
        "RJ": random.integers(0, 30, 137).tolist(),
        "MG": random.integers(0, 4, 250).tolist(),
    }
    placed = date(2018, 1, 10)
    connection = warehouse_with(
        [(state, 1, placed, placed + timedelta(days=5 + delay)) for state, values in delays.items() for delay in values]
    )
    expected = connection.execute(
        """SELECT customer_state, quantile_disc(date_diff('day', placed_date, delivered_date) - 5, 0.94),
                  quantile_disc(date_diff('day', placed_date, delivered_date) - 5, 0.97)
           FROM orders GROUP BY GROUPING SETS ((customer_state), ()) ORDER BY 1 NULLS FIRST"""
    ).fetchall()
    margins = margin_rows(connection, [RETRAIN_DATE])[["customer_state", "balanced", "careful"]]
    assert list(margins.itertuples(index=False, name=None)) == expected


def test_margin_for_uses_the_state_else_the_country():
    margins = {"country": {"balanced": 2, "careful": 4}, "states": {"SP": {"balanced": 4, "careful": 9}}}

    assert margin_for(margins, "SP", "balanced") == 4
    assert margin_for(margins, "SP", "careful") == 9
    assert margin_for(margins, "RJ", "balanced") == 2
    assert margin_for(margins, None, "careful") == 4
