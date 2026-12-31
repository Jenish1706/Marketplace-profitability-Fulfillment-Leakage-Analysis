"""Replay past weeks: build features, retrain every four weeks, decide on the model and measure it."""

import duckdb


def build_weekly_features(connection: duckdb.DuckDBPyConnection) -> int:
    """Run build_weekly_features.sql. Returns the number of rows in weekly_features."""
    raise NotImplementedError


def run_backtest(connection: duckdb.DuckDBPyConnection) -> tuple[dict, object | None]:
    """Write the `predictions` table and return (report, release booster).

    report holds `decision`, `periods` and `weeks` as described in build_release.py.
    The booster is None when the baseline is shipped.
    """
    raise NotImplementedError
