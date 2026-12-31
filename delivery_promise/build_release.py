"""Write the three small JSON files the API reads, only when every release check passes.

promise_tables.json
  data_as_of        "2018-08-27"
  sellers           {seller_id: [state, lat|null, lng|null, order_count, usual_days|null]}   every seller
  seller_states     {state: [order_count, usual_days|null]}
  routes            {"SP>RJ": [order_count, usual_days|null]}          seller state > customer state
  customer_states   {state: [order_count, usual_days|null]}
  country           {"handling": [order_count, days], "travel": [order_count, days]}
  places            {zip: [state, lat, lng]}
  margins           {"country": {"balanced": int, "careful": int}, "states": {state: {same keys}}}
  examples          [{order_id, seller_id, customer_zip, weight_g|null, volume_cm3|null, price, freight,
                      item_count, pays_by_boleto, placed_at "2018-08-27T14:00:00", marketplace_promise_days,
                      real_days|null}]
delay_model.json
  {model_version, features: [names], trees: [...]}                     trees [] = baseline only
backtest_report.json
  data_as_of
  counts            the keys of load_event_warehouse.warehouse_counts
  decision          {period, required_gain_days, gain_days, gain_range [low, high], weeks_better, weeks,
                     ship "lightgbm" | "baseline"}
  late_targets      {"balanced": 0.06, "careful": 0.03}                the late share each setting aims for
  periods           {tune|decide|final: {from, to, orders, baseline_error, model_error, gain_days, gain_range,
                     weeks_better, weeks, marketplace|balanced|careful: {promise_days, late_share},
                     at_marketplace_late_share: {shift_days, promise_days, late_share}}}
  weeks             [{week "2017-07-03", orders, baseline_error, model_error, open_share, alert}]
  monitor           see monitor_deliveries.monitor_deliveries
Shares are fractions (0.065), errors are days.
"""

import json
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path

import duckdb

from delivery_promise.load_event_warehouse import warehouse_counts
from delivery_promise.promise_model import FEATURES, export_trees, feature_values, margin_rows, score_trees
from delivery_promise.run_backtest import decide_model
from delivery_promise.settings import (
    DATA_AS_OF,
    EXAMPLE_COUNT,
    EXPECTED_COUNTS,
    FIRST_REPORT_WEEK,
    FIRST_RETRAIN_DATE,
    LAST_REPORT_WEEK,
    LIKELY_DAYS_RANGE,
    MODEL_FILE,
    RAW_DIR,
    RELEASE_DIR,
    REPORT_FILE,
    SAFETY_LEVELS,
    TABLES_FILE,
)


class ReleaseCheckError(RuntimeError):
    """A release check failed. The old release stays in place."""


def _rows(connection: duckdb.DuckDBPyConnection, query: str, parameters: list | None = None) -> list[tuple]:
    return connection.execute(query, parameters or []).fetchall()


def several_sellers(connection: duckdb.DuckDBPyConnection) -> int:
    """Orders where only the first item's seller is used: a known limit, counted for the report."""
    items = (RAW_DIR / "olist_order_items_dataset.csv").as_posix()
    return _rows(
        connection,
        "SELECT count(*) FROM (SELECT order_id FROM read_csv(?, header=true, all_varchar=true) "
        "GROUP BY 1 HAVING count(DISTINCT seller_id) > 1)",
        [items],
    )[0][0]


def check_counts(connection: duckdb.DuckDBPyConnection, counts: dict) -> None:
    """Guardrail 1: the data is complete and no week is missing."""
    wrong = {key: (counts.get(key), want) for key, want in EXPECTED_COUNTS.items() if counts.get(key) != want}
    if wrong:
        raise ReleaseCheckError(f"counts differ from the expected ones (found, expected): {wrong}")
    expected = (LAST_REPORT_WEEK - FIRST_RETRAIN_DATE).days // 7 + 1
    found = _rows(connection, "SELECT count(DISTINCT as_of) FROM predictions WHERE as_of >= ?", [FIRST_RETRAIN_DATE])
    if found[0][0] != expected:
        raise ReleaseCheckError(f"predictions cover {found[0][0]} weeks, expected {expected}")


def check_decision(decision: dict, trees: list) -> None:
    """Guardrail 2: the shipped model is the one the decision rule picks."""
    expected = decide_model(decision)["ship"]
    if decision["ship"] != expected or bool(trees) != (expected == "lightgbm"):
        raise ReleaseCheckError(f"decision rule gives {expected!r}, but {decision['ship']!r} was prepared")


def check_scoring(connection: duckdb.DuckDBPyConnection, booster, trees: list) -> None:
    """Guardrail 3: plain Python gives the same scores as LightGBM on the last week."""
    if booster is None:
        return
    frame = connection.execute(
        f"SELECT {', '.join(FEATURES)} FROM weekly_features WHERE as_of = ?", [LAST_REPORT_WEEK]
    ).df()
    frame = frame.astype("float64")
    if frame.empty:
        raise ReleaseCheckError("the last week has no orders to compare scores on")
    expected = booster.predict(frame)
    for row, want in zip(frame.to_dict("records"), expected, strict=True):
        got = score_trees(trees, feature_values(row))
        if abs(got - want) > 1e-9:
            raise ReleaseCheckError(f"plain-Python score {got} differs from LightGBM {want}")


def check_promises(connection: duckdb.DuckDBPyConnection) -> None:
    """Guardrail 4: every likely date is sensible and no promise is before it."""
    low, high = LIKELY_DAYS_RANGE
    bad = _rows(
        connection,
        "SELECT count(*) FROM predictions WHERE likely_days IS NULL OR likely_days NOT BETWEEN ? AND ? "
        "OR (as_of >= ? AND (margin_94 IS NULL OR margin_97 IS NULL)) OR margin_94 < 0 OR margin_97 < 0",
        [low, high, FIRST_REPORT_WEEK],
    )[0][0]
    if bad:
        raise ReleaseCheckError(f"{bad} orders have likely days outside {low}-{high} or a promise before it")


def _level_tables(connection: duckdb.DuckDBPyConnection) -> dict:
    """The counts and usual days of the last week, the same numbers its features were made from."""
    week = [DATA_AS_OF]
    sellers = _rows(
        connection,
        """SELECT s.seller_id, s.seller_state, p.lat, p.lng, coalesce(h.n, 0), h.days
           FROM (SELECT DISTINCT seller_id, seller_state, seller_zip FROM placed_orders) s
           LEFT JOIN places p ON p.zip = s.seller_zip
           LEFT JOIN handling h ON h.as_of = ? AND h.seller_id = s.seller_id ORDER BY 1""",
        week,
    )
    handling = _rows(connection, "SELECT seller_state, n, days FROM handling WHERE as_of = ? "
                     "AND seller_id IS NULL ORDER BY 1", week)  # fmt: skip
    travel = _rows(connection, "SELECT seller_state, customer_state, n, days FROM travel WHERE as_of = ? "
                   "ORDER BY 1, 2", week)  # fmt: skip
    return {
        "sellers": {row[0]: list(row[1:]) for row in sellers},
        "seller_states": {state: [n, days] for state, n, days in handling if state is not None},
        "routes": {f"{s}>{c}": [n, days] for s, c, n, days in travel if s is not None and c is not None},
        "customer_states": {c: [n, days] for s, c, n, days in travel if s is None and c is not None},
        "country": {
            "handling": next([n, days] for state, n, days in handling if state is None),
            "travel": next([n, days] for s, c, n, days in travel if s is None and c is None),
        },
    }


def _margins(connection: duckdb.DuckDBPyConnection) -> dict:
    margins: dict = {"states": {}}
    for row in margin_rows(connection, [DATA_AS_OF]).to_dict("records"):
        values = {name: int(row[name]) for name in SAFETY_LEVELS}
        state = row["customer_state"]
        if isinstance(state, str):
            margins["states"][state] = values
        else:
            margins["country"] = values
    if (
        "country" not in margins
        or min(v for m in [margins["country"], *margins["states"].values()] for v in m.values()) < 0
    ):
        raise ReleaseCheckError("release margins are missing or negative")
    return margins


def _examples(connection: duckdb.DuckDBPyConnection) -> list[dict]:
    """Real orders of the last week, picked by hash so the choice does not depend on the outcome."""
    frame = connection.execute(
        """SELECT order_id, seller_id, customer_zip, weight_g, volume_cm3, price, freight, item_count,
                  pays_by_boleto, placed_date, placed_hour, marketplace_promise_days,
                  date_diff('day', placed_date, delivered_date) AS real_days
           FROM orders WHERE placed_date >= ? AND placed_date < ? ORDER BY md5(order_id) LIMIT ?""",
        [DATA_AS_OF, DATA_AS_OF + timedelta(days=7), EXAMPLE_COUNT],
    )
    names = [column[0] for column in frame.description]
    examples = []
    for values in frame.fetchall():
        row = dict(zip(names, values, strict=True))
        row["pays_by_boleto"] = bool(row["pays_by_boleto"])
        row["placed_at"] = f"{row.pop('placed_date').isoformat()}T{row.pop('placed_hour'):02d}:00:00"
        examples.append(row)
    return examples


def release_tables(connection: duckdb.DuckDBPyConnection) -> dict:
    """Everything the API needs to build the same features the backtest used."""
    # A postcode the location file lacks still has a state on its orders, and the backtest uses that state.
    places = _rows(
        connection,
        """SELECT zip, state, lat, lng FROM places
           UNION ALL
           SELECT customer_zip, min(customer_state), NULL, NULL FROM placed_orders
           WHERE event_date < ? AND customer_zip NOT IN (SELECT zip FROM places) GROUP BY 1
           ORDER BY zip""",
        [DATA_AS_OF],
    )
    return {
        "data_as_of": DATA_AS_OF.isoformat(),
        **_level_tables(connection),
        "places": {row[0]: list(row[1:]) for row in places},
        "margins": _margins(connection),
        "examples": _examples(connection),
    }


def _restore(release_dir: Path, names, old: dict[str, bytes]) -> None:
    for name in names:
        target = release_dir / name
        if name not in old:
            target.unlink(missing_ok=True)
        elif target.read_bytes() != old[name]:
            target.write_bytes(old[name])


def write_release(files: dict[str, dict], release_dir: Path) -> dict[str, int]:
    """Write to a temporary folder first, then move. A failed move puts the old release back."""
    release_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        for name, content in files.items():
            text = json.dumps(content, separators=(",", ":"), allow_nan=False)
            (Path(folder) / name).write_text(text + "\n", encoding="utf-8", newline="\n")
        sizes = {name: (Path(folder) / name).stat().st_size for name in files}
        old = {name: (release_dir / name).read_bytes() for name in files if (release_dir / name).exists()}
        try:
            for name in files:
                shutil.move(Path(folder) / name, release_dir / name)
        except OSError:
            _restore(release_dir, files, old)
            raise
    return sizes


def build_release(
    connection: duckdb.DuckDBPyConnection, backtest: dict, monitor: dict, booster, release_dir: Path = RELEASE_DIR
) -> dict[str, int]:
    """Check, then replace the release files. Returns the size of each file in bytes."""
    counts = warehouse_counts(connection)
    check_counts(connection, counts)
    trees = export_trees(booster) if booster is not None else []
    check_decision(backtest["decision"], trees)
    check_scoring(connection, booster, trees)
    check_promises(connection)
    weeks = [{**week, **monitor["weeks"][week["week"]]} for week in backtest["weeks"]]
    if len(weeks) != (LAST_REPORT_WEEK - FIRST_REPORT_WEEK).days // 7 + 1:
        raise ReleaseCheckError(f"the report has {len(weeks)} weeks, some are missing")
    report = {
        "data_as_of": DATA_AS_OF.isoformat(),
        "counts": counts | {"several_sellers": several_sellers(connection)},
        **backtest,
        "weeks": weeks,
        "monitor": monitor["monitor"],
    }
    model = {
        "model_version": f"{backtest['decision']['ship']}-{DATA_AS_OF.isoformat()}",
        "features": FEATURES,
        "trees": trees,
    }
    files = {TABLES_FILE: release_tables(connection), MODEL_FILE: model, REPORT_FILE: report}
    return write_release(files, release_dir)
