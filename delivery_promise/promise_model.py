"""Train, export and score the delivery model, and work out the safety margin.

Importing this file needs only the standard library: the API uses it to score.
numpy, pandas and lightgbm are imported inside the functions that train or read the warehouse.
"""

from collections.abc import Mapping
from datetime import date

from delivery_promise.settings import (
    LOST_AFTER_DAYS,
    MARGIN_WINDOW_DAYS,
    MAX_REAL_DAYS,
    SAFETY_LEVELS,
    STATE_MARGIN_ORDERS,
    TREE_ROUNDS,
    WEIGHT_DECAY_DAYS,
)

FEATURES = [
    "usual_handling_days",
    "usual_travel_days",
    "seller_orders",
    "route_orders",
    "distance_km",
    "customer_lat",
    "customer_lng",
    "seller_lat",
    "seller_lng",
    "weight_g",
    "volume_cm3",
    "price",
    "freight",
    "item_count",
    "weekday",
    "placed_hour",
    "pays_by_boleto",
]  # Monday = 0
SETTINGS = dict(
    objective="l1",
    learning_rate=0.05,
    num_leaves=15,
    min_child_samples=80,
    bagging_fraction=0.8,
    bagging_freq=1,
    feature_fraction=0.8,
    seed=7,
    deterministic=True,
    force_row_wise=True,
    verbosity=-1,
)


# Days from order to delivery as every SQL query counts them. NULL (not delivered) must be filtered out first,
# because least and greatest skip it.
REAL_DAYS_SQL = f"least(greatest(date_diff('day', placed_date, delivered_date), 0), {MAX_REAL_DAYS})"


def train_model(rows, retrain_date: date):
    """Return a lightgbm Booster that learns real days minus baseline days.

    rows is a DataFrame with order_id, placed_date, delivered_date, baseline_days and FEATURES.
    Only orders delivered before retrain_date are used.
    """
    import lightgbm
    import numpy as np
    import pandas as pd

    delivered_before = pd.to_datetime(rows["delivered_date"]) < pd.Timestamp(retrain_date)
    # Without a baseline there is nothing to learn from, and LightGBM would silently read a missing label as 0.
    known = rows[delivered_before & rows["baseline_days"].notna()].sort_values(["placed_date", "order_id"])
    if known.empty:
        raise ValueError(f"No orders delivered before {retrain_date}, cannot train")
    placed = pd.to_datetime(known["placed_date"])
    real_days = (pd.to_datetime(known["delivered_date"]) - placed).dt.days.clip(0, MAX_REAL_DAYS)
    age_days = (pd.Timestamp(retrain_date) - placed).dt.days
    data = lightgbm.Dataset(
        known[FEATURES].astype(float),
        label=real_days - known["baseline_days"],
        weight=np.exp(-age_days / WEIGHT_DECAY_DAYS),
        feature_name=FEATURES,
    )
    return lightgbm.train(SETTINGS, data, num_boost_round=TREE_ROUNDS)


def flatten_tree(node, out):
    """Turn one LightGBM tree into rows of [feature, threshold, left, right, go_left_if_missing]."""
    position = len(out)
    out.append(None)
    if "leaf_value" in node:
        out[position] = [-1, node["leaf_value"], 0, 0, 0]
    else:
        left = flatten_tree(node["left_child"], out)
        right = flatten_tree(node["right_child"], out)
        learned = node["missing_type"] == "NaN"
        missing_goes_left = node["default_left"] if learned else 0.0 <= node["threshold"]
        out[position] = [node["split_feature"], node["threshold"], left, right, int(missing_goes_left)]
    return position


def score_trees(trees, values):
    """Same answer as LightGBM, without LightGBM. A missing value is None."""
    total = 0.0
    for tree in trees:
        node = tree[0]
        while node[0] >= 0:
            value = values[node[0]]
            go_left = node[4] if value is None else value <= node[1]
            node = tree[node[2] if go_left else node[3]]
        total += node[1]
    return total


def export_trees(booster) -> list:
    """One list per tree, ready for JSON and score_trees."""
    trees = []
    for info in booster.dump_model()["tree_info"]:
        rows: list = []
        flatten_tree(info["tree_structure"], rows)
        trees.append(rows)
    return trees


def feature_values(row: Mapping) -> list:
    """The values of `row` in FEATURES order. NaN and absent values become None."""
    values = [row.get(name) for name in FEATURES]
    return [None if value is None or value != value else float(value) for value in values]


def likely_days(trees: list, row: Mapping) -> int:
    """Baseline days plus the model's correction, as a whole day. row also holds baseline_days."""
    return round(row["baseline_days"] + score_trees(trees, feature_values(row)))


# The margin is a Kaplan-Meier quantile of days late (real days minus likely days). Leaving out the orders still on
# the way would forget the slow ones, so each of them counts as "at least this late so far".
MARGIN_LEVELS_SQL = ", ".join(  # the first delay that leaves few enough orders, else the longest delay seen
    f"coalesce(min(days_late) FILTER (share_left <= {1 - level:.4f} + 1e-9), max(days_late)) AS {name}"
    for name, level in SAFETY_LEVELS.items()
)
MARGIN_SQL = f"""
WITH weeks AS (SELECT unnest($weeks::DATE[]) AS as_of),
seen AS (  -- the orders of the window as the week knew them: arrived, or still on the way
    SELECT w.as_of, o.customer_state, coalesce(o.delivered_date < w.as_of, false) AS arrived,
           CASE WHEN arrived THEN {REAL_DAYS_SQL} ELSE w.as_of - o.placed_date END - p.likely_days AS days_late
    FROM weeks w
    JOIN orders o ON o.placed_date >= w.as_of - {MARGIN_WINDOW_DAYS} AND o.placed_date < w.as_of
    JOIN predictions p USING (order_id)
    WHERE arrived OR w.as_of - o.placed_date <= {LOST_AFTER_DAYS}),
steps AS (  -- per state and for the whole country, one row for each number of days late
    SELECT as_of, customer_state, grouping(customer_state) = 1 AS country, days_late,
           count(*) AS orders, count(*) FILTER (arrived) AS arrivals
    FROM seen GROUP BY GROUPING SETS ((as_of, customer_state, days_late), (as_of, days_late))),
at_risk AS (
    SELECT *, sum(orders) OVER (PARTITION BY as_of, country, customer_state ORDER BY days_late DESC) AS waiting
    FROM steps),
curve AS (  -- the share of orders that will be more than days_late days late
    SELECT *, product(1 - arrivals / waiting)
                  OVER (PARTITION BY as_of, country, customer_state ORDER BY days_late) AS share_left
    FROM at_risk)
SELECT as_of, customer_state, sum(orders)::BIGINT AS orders, {MARGIN_LEVELS_SQL}
FROM curve
GROUP BY as_of, country, customer_state
HAVING country OR (customer_state IS NOT NULL AND sum(orders) >= {STATE_MARGIN_ORDERS})
ORDER BY as_of, customer_state NULLS FIRST
"""


def margin_rows(connection, weeks: list[date]):
    """Safety margins for each week, from how late recent orders were by then. Uses only events before the week.

    Reads predictions(order_id, likely_days) and orders(order_id, placed_date, delivered_date, customer_state).
    Returns a DataFrame: as_of, customer_state (None = whole country), orders, balanced, careful.
    """
    margins = connection.execute(MARGIN_SQL, {"weeks": weeks}).df()
    states = margins["customer_state"].astype(object)
    margins["customer_state"] = states.where(states.notna(), None)
    return margins


def margin_for(margins: Mapping, customer_state: str | None, safety: str) -> int:
    """Margin of the state if it has its own, else of the country.

    margins = {"country": {"balanced": 5, "careful": 8}, "states": {"SP": {"balanced": 4, "careful": 6}}}
    """
    return margins["states"].get(customer_state, margins["country"])[safety]
