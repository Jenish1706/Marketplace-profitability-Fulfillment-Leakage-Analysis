"""Run every step in order, from the CSV files to the release files, and print one line per step."""

from time import perf_counter

import duckdb

from delivery_promise.build_release import build_release
from delivery_promise.land_order_events import land_order_events
from delivery_promise.load_event_warehouse import load_event_warehouse
from delivery_promise.monitor_deliveries import monitor_deliveries
from delivery_promise.run_backtest import build_weekly_features, run_backtest
from delivery_promise.settings import WAREHOUSE_PATH


def timed_step(name: str, step, describe):
    """Print what a step produced and how long it took. A failing step is named, then raised."""
    start = perf_counter()
    try:
        result = step()
    except Exception:
        print(f"{name:<9} FAILED after {perf_counter() - start:.1f} s")
        raise
    print(f"{name:<9} {describe(result):<60} {perf_counter() - start:6.1f} s")
    return result


def main() -> None:
    """Land, load, build features, backtest, monitor and write the release."""
    start = perf_counter()
    timed_step("land", land_order_events, lambda c: f"rows={c['placed'] + c['handed_to_carrier'] + c['delivered']}")
    timed_step("load", load_event_warehouse, lambda s: f"rows={s['rows_loaded']} skipped_files={s['skipped']}")
    with duckdb.connect(str(WAREHOUSE_PATH)) as connection:
        timed_step("features", lambda: build_weekly_features(connection), lambda n: f"rows={n}")
        backtest, booster = timed_step(
            "backtest", lambda: run_backtest(connection), lambda r: f"ship={r[0]['decision']['ship']}"
        )
        monitor = timed_step(
            "monitor", lambda: monitor_deliveries(connection), lambda m: f"alerts={len(m['monitor']['alert_weeks'])}"
        )
        timed_step(
            "release",
            lambda: build_release(connection, backtest, monitor, booster),
            lambda sizes: f"files={len(sizes)} bytes={sum(sizes.values())}",
        )
    print(f"total {perf_counter() - start:.1f} s")


if __name__ == "__main__":
    main()
