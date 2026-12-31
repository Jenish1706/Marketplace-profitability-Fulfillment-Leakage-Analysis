"""Check event files and load them into DuckDB so that loading twice changes nothing."""

from pathlib import Path

import duckdb

from delivery_promise.settings import LANDING_DIR, WAREHOUSE_PATH


def create_warehouse(connection: duckdb.DuckDBPyConnection) -> None:
    """Create placed_orders, shipment_events, places, rejected_events, load_log and the `orders` view if missing."""
    raise NotImplementedError


def load_landing_file(connection: duckdb.DuckDBPyConnection, path: Path) -> tuple[str, int, int]:
    """Load one event file in one transaction. Returns (status, rows_loaded, rows_rejected).

    status is "loaded", "skipped" (same content already loaded) or "replaced" (new content).
    """
    raise NotImplementedError


def load_places(connection: duckdb.DuckDBPyConnection, path: Path) -> int:
    """Replace the postcode table from places.parquet. Returns the number of postcodes."""
    raise NotImplementedError


def load_event_warehouse(landing_dir: Path = LANDING_DIR, warehouse_path: Path = WAREHOUSE_PATH) -> dict[str, int]:
    """Load places and every event file. Returns files, skipped, rows_loaded, rows_rejected, events_without_order."""
    raise NotImplementedError


def warehouse_counts(connection: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """What is in the warehouse, for the report and the release checks.

    Keys: placed, handed_to_carrier, delivered, orders, monthly_files, postcodes, rejected,
    delivered_before_handover, events_without_order.
    """
    raise NotImplementedError
