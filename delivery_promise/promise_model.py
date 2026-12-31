"""Train, export and score the delivery model, and work out the safety margin.

Importing this file needs only the standard library: the API uses it to score.
numpy, pandas and lightgbm are imported inside the functions that train or read the warehouse.
"""

from collections.abc import Mapping
from datetime import date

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


def train_model(rows, retrain_date: date):
    """Return a lightgbm Booster that learns real days minus baseline days.

    rows is a DataFrame with order_id, placed_date, delivered_date, baseline_days and FEATURES.
    Only orders delivered before retrain_date are used.
    """
    raise NotImplementedError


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


def margin_rows(connection, weeks: list[date]):
    """Safety margins for each week, from our own past errors only.

    Reads predictions(order_id, likely_days) and orders(order_id, placed_date, delivered_date, customer_state).
    Returns a DataFrame: as_of, customer_state (None = whole country), orders, balanced, careful.
    """
    raise NotImplementedError


def margin_for(margins: Mapping, customer_state: str | None, safety: str) -> int:
    """Margin of the state if it has its own, else of the country.

    margins = {"country": {"balanced": 5, "careful": 8}, "states": {"SP": {"balanced": 4, "careful": 6}}}
    """
    return margins["states"].get(customer_state, margins["country"])[safety]
