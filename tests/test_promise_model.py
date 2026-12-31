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


def margin_example() -> duckdb.DuckDBPyConnection:
    """Week 2018-03-05: its 60-day window starts on 2018-01-04. Every likely time is 5 days."""
    groups = [  # state, orders, placed, delivered
        ("SP", 93, date(2018, 1, 4), date(2018, 1, 11)),  # error 2, first day of the window
        ("SP", 3, date(2018, 2, 23), date(2018, 3, 4)),  # error 4, delivered the day before the week
        ("SP", 4, date(2018, 2, 1), date(2018, 2, 15)),  # error 9
        ("RJ", 99, date(2018, 2, 1), date(2018, 2, 5)),  # error -1, one short of its own margin
        ("SP", 50, date(2018, 1, 3), date(2018, 2, 20)),  # placed before the window
        ("SP", 50, date(2018, 2, 1), date(2018, 3, 5)),  # delivered in the week itself
        ("SP", 50, date(2018, 2, 1), None),  # never delivered
    ]
    orders = [(state, placed, delivered) for state, count, placed, delivered in groups for _ in range(count)]
    connection = duckdb.connect()
    connection.execute("CREATE TABLE orders (order_id INT, customer_state TEXT, placed_date DATE, delivered_date DATE)")
    connection.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", [(n, *row) for n, row in enumerate(orders)])
    connection.execute("CREATE TABLE predictions AS SELECT order_id, 5 AS likely_days FROM orders")
    return connection


def test_margins_match_the_example_worked_out_by_hand():
    # SP, 100 orders: 93 x 2, 3 x 4, 4 x 9. The 94th value is 4, the 97th is 9.
    # Country, 199 orders: 99 x -1, then the same 100. The 188th value is 2, the 194th is 4.
    margins = margin_rows(margin_example(), [date(2018, 1, 1), RETRAIN_DATE])
    records = margins.to_dict("records")

    assert [row["as_of"].date() for row in records] == [RETRAIN_DATE, RETRAIN_DATE]
    country, state = records
    assert country["customer_state"] is None
    assert (country["orders"], country["balanced"], country["careful"]) == (199, 2, 4)
    assert state["customer_state"] == "SP"
    assert (state["orders"], state["balanced"], state["careful"]) == (100, 4, 9)


def test_margin_for_uses_the_state_else_the_country():
    margins = {"country": {"balanced": 2, "careful": 4}, "states": {"SP": {"balanced": 4, "careful": 9}}}

    assert margin_for(margins, "SP", "balanced") == 4
    assert margin_for(margins, "SP", "careful") == 9
    assert margin_for(margins, "RJ", "balanced") == 2
    assert margin_for(margins, None, "careful") == 4
