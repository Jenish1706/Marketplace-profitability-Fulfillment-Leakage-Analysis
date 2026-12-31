"""Check event files and load them into DuckDB so that loading twice changes nothing."""

import hashlib
from contextlib import contextmanager
from pathlib import Path

import duckdb

from delivery_promise.land_order_events import PLACED_COLUMNS
from delivery_promise.settings import (
    EVENT_FILE_PATTERN,
    EVENT_TYPES,
    FIRST_EVENT_DATE,
    LANDING_DIR,
    LAST_EVENT_DATE,
    MAX_REJECTED_SHARE,
    PLACES_FILE,
    WAREHOUSE_PATH,
)

PLACED_TYPE, HANDED_TYPE, DELIVERED_TYPE = EVENT_TYPES

TABLES_SQL = """
CREATE TABLE IF NOT EXISTS placed_orders (
    order_id VARCHAR, event_date DATE, placed_hour INTEGER, seller_id VARCHAR, seller_state VARCHAR,
    seller_zip VARCHAR, customer_state VARCHAR, customer_zip VARCHAR, item_count INTEGER, price DOUBLE,
    freight DOUBLE, weight_g DOUBLE, volume_cm3 DOUBLE, pays_by_boleto INTEGER,
    marketplace_promise_days INTEGER, source_file VARCHAR);
CREATE TABLE IF NOT EXISTS shipment_events (
    order_id VARCHAR, event_type VARCHAR, event_date DATE, source_file VARCHAR);
CREATE TABLE IF NOT EXISTS places (zip VARCHAR, state VARCHAR, lat DOUBLE, lng DOUBLE);
CREATE TABLE IF NOT EXISTS rejected_events (source_file VARCHAR, reason VARCHAR, row_json VARCHAR);
CREATE TABLE IF NOT EXISTS load_log (
    source_file VARCHAR, sha256 VARCHAR, rows_loaded BIGINT, rows_rejected BIGINT, loaded_at TIMESTAMP);
"""

VIEW_SQL = f"""
CREATE VIEW IF NOT EXISTS orders AS
WITH joined AS (
    SELECT p.order_id, p.event_date AS placed_date, p.placed_hour, h.event_date AS handed_date,
           d.event_date AS delivered_date, p.marketplace_promise_days, p.seller_id, p.item_count, p.price,
           p.freight, p.weight_g, p.volume_cm3, p.pays_by_boleto, p.seller_state, p.seller_zip,
           p.customer_state, p.customer_zip, s.lat AS seller_lat, s.lng AS seller_lng,
           c.lat AS customer_lat, c.lng AS customer_lng
    FROM placed_orders p
    LEFT JOIN shipment_events h ON h.order_id = p.order_id AND h.event_type = '{HANDED_TYPE}'
    LEFT JOIN shipment_events d ON d.order_id = p.order_id AND d.event_type = '{DELIVERED_TYPE}'
    LEFT JOIN places s ON s.zip = p.seller_zip
    LEFT JOIN places c ON c.zip = p.customer_zip)
SELECT *,
       111.2 * sqrt(pow(seller_lat - customer_lat, 2)
                    + pow((seller_lng - customer_lng) * cos(radians((seller_lat + customer_lat) / 2)), 2))
           AS distance_km,
       isodow(placed_date) - 1 AS weekday
FROM joined
"""

# `staged` is the file being loaded. A row that fails a check never counts as the first copy of its event.
CHECKED_SQL = f"""
CREATE OR REPLACE TEMP TABLE checked AS
WITH typed AS (
    SELECT *, TRY_CAST(event_date AS DATE) AS day, to_json(staged)::VARCHAR AS row_json FROM staged),
reasoned AS (
    SELECT *, CASE
        WHEN event_type IS NULL OR event_type NOT IN {EVENT_TYPES} THEN 'unknown event type'
        WHEN coalesce(trim(order_id), '') = '' THEN 'empty order id'
        WHEN order_id <> trim(order_id) THEN 'order id with spaces around it'
        WHEN day IS NULL OR day NOT BETWEEN DATE '{FIRST_EVENT_DATE}' AND DATE '{LAST_EVENT_DATE}'
            THEN 'date missing or out of range'
        WHEN event_type = '{PLACED_TYPE}'
             AND (coalesce(trim(seller_state), '') = '' OR coalesce(trim(customer_state), '') = '')
            THEN 'placed without seller or customer state'
        WHEN event_type = '{PLACED_TYPE}' AND coalesce(trim(seller_id), '') = '' THEN 'placed without a seller'
        WHEN price < 0 OR freight < 0 THEN 'negative price or freight'
        WHEN event_type = '{PLACED_TYPE}' AND NOT coalesce(isfinite(price) AND isfinite(freight), false)
            THEN 'placed without a usable price or freight'
        WHEN weight_g < 0 OR volume_cm3 < 0 OR placed_hour NOT BETWEEN 0 AND 23
             OR NOT isfinite(coalesce(weight_g, 0)) OR NOT isfinite(coalesce(volume_cm3, 0))
            THEN 'impossible weight, size or hour'
        WHEN NOT regexp_full_match(coalesce(seller_zip::VARCHAR, '00000'), '[0-9]{{5}}')
             OR NOT regexp_full_match(coalesce(customer_zip::VARCHAR, '00000'), '[0-9]{{5}}')
            THEN 'postcode is not five digits'
    END AS failed_check
    FROM typed),
numbered AS (
    SELECT *, row_number() OVER (
        PARTITION BY order_id, event_type, failed_check IS NULL ORDER BY file_row_number) AS copy_number
    FROM reasoned),
known AS (
    SELECT order_id, '{PLACED_TYPE}' AS event_type FROM placed_orders
    UNION ALL SELECT order_id, event_type FROM shipment_events)
SELECT n.*, coalesce(n.failed_check,
                     CASE WHEN n.copy_number > 1 OR k.order_id IS NOT NULL THEN 'event already loaded' END) AS reason
FROM numbered n
LEFT JOIN known k ON k.order_id = n.order_id AND k.event_type = n.event_type
"""


def create_warehouse(connection: duckdb.DuckDBPyConnection) -> None:
    """Create placed_orders, shipment_events, places, rejected_events, load_log and the `orders` view if missing."""
    connection.execute(TABLES_SQL)
    connection.execute(VIEW_SQL)


@contextmanager
def _transaction(connection: duckdb.DuckDBPyConnection):
    """Keep everything inside the block, or none of it."""
    connection.execute("BEGIN TRANSACTION")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _delete_file_rows(connection: duckdb.DuckDBPyConnection, name: str) -> None:
    for table in ("placed_orders", "shipment_events", "rejected_events", "load_log"):
        connection.execute(f"DELETE FROM {table} WHERE source_file = ?", [name])


def _insert_file_rows(connection: duckdb.DuckDBPyConnection, path: Path) -> tuple[int, int]:
    """Check one file and add its rows. Runs inside the caller's transaction."""
    name = path.name
    connection.execute(
        "CREATE OR REPLACE TEMP TABLE staged AS SELECT * FROM read_parquet(?, file_row_number = true)",
        [path.as_posix()],
    )
    connection.execute(CHECKED_SQL)
    total, rejected = connection.execute("SELECT count(*), count(reason) FROM checked").fetchall()[0]
    if rejected > total * MAX_REJECTED_SHARE:
        reasons = connection.execute(
            "SELECT reason, count(*) FROM checked WHERE reason IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1"
        ).fetchall()
        raise ValueError(f"{name}: {rejected} of {total} rows rejected, nothing was loaded: {dict(reasons)}")
    columns = ", ".join(PLACED_COLUMNS)
    connection.execute(
        f"INSERT INTO placed_orders (order_id, event_date, {columns}, source_file) "
        f"SELECT order_id, day, {columns}, ? FROM checked WHERE reason IS NULL AND event_type = ?",
        [name, PLACED_TYPE],
    )
    connection.execute(
        "INSERT INTO shipment_events SELECT order_id, event_type, day, ? FROM checked "
        "WHERE reason IS NULL AND event_type <> ?",
        [name, PLACED_TYPE],
    )
    connection.execute(
        "INSERT INTO rejected_events SELECT ?, reason, row_json FROM checked WHERE reason IS NOT NULL", [name]
    )
    connection.execute(
        "INSERT INTO load_log VALUES (?, ?, ?, ?, current_localtimestamp())",
        [name, _digest(path), total - rejected, rejected],
    )
    return total - rejected, rejected


def load_landing_file(connection: duckdb.DuckDBPyConnection, path: Path) -> tuple[str, int, int]:
    """Load one event file in one transaction. Returns (status, rows_loaded, rows_rejected).

    status is "loaded", "skipped" (same content already loaded) or "replaced" (new content).
    """
    logged = connection.execute("SELECT sha256 FROM load_log WHERE source_file = ?", [path.name]).fetchall()
    if logged and logged[0][0] == _digest(path):
        return "skipped", 0, 0
    with _transaction(connection):
        _delete_file_rows(connection, path.name)
        loaded, rejected = _insert_file_rows(connection, path)
    return "replaced" if logged else "loaded", loaded, rejected


def _replace_changed_files(connection: duckdb.DuckDBPyConnection, paths: list[Path]) -> list[tuple]:
    """Reload every file whose content changed, all or none.

    All old rows go first: an event may have moved from one corrected file to another. A file whose copy of an
    event was turned away is reloaded too, because its copy may now be the only one.
    """
    logged = dict(connection.execute("SELECT source_file, sha256 FROM load_log").fetchall())
    changed = [path for path in paths if path.name in logged and logged[path.name] != _digest(path)]
    if changed:
        query = "SELECT DISTINCT source_file FROM rejected_events WHERE reason = 'event already loaded'"
        turned_away = {row[0] for row in connection.execute(query).fetchall()}
        changed = [path for path in paths if path in changed or path.name in turned_away]
    with _transaction(connection):
        for path in changed:
            _delete_file_rows(connection, path.name)
        return [(path, "replaced", *_insert_file_rows(connection, path)) for path in changed]


def load_places(connection: duckdb.DuckDBPyConnection, path: Path) -> None:
    """Replace the postcode table from places.parquet."""
    with _transaction(connection):
        connection.execute("DELETE FROM places")
        connection.execute("INSERT INTO places SELECT zip, state, lat, lng FROM read_parquet(?)", [path.as_posix()])


def _events_without_order(connection: duckdb.DuckDBPyConnection) -> int:
    """A delivery may arrive before its order, so this is only meaningful after all files are in."""
    query = "SELECT count(*) FROM shipment_events ANTI JOIN placed_orders USING (order_id)"
    return connection.execute(query).fetchall()[0][0]


def load_event_warehouse(landing_dir: Path = LANDING_DIR, warehouse_path: Path = WAREHOUSE_PATH) -> dict[str, int]:
    """Load places and every event file. Returns files, skipped, rows_loaded, rows_rejected, events_without_order."""
    paths = sorted(landing_dir.glob(EVENT_FILE_PATTERN))
    if not paths:
        raise FileNotFoundError(f"No {EVENT_FILE_PATTERN} files in {landing_dir}. Land the order events first.")
    warehouse_path.parent.mkdir(parents=True, exist_ok=True)
    totals = {"files": len(paths), "skipped": 0, "rows_loaded": 0, "rows_rejected": 0}
    with duckdb.connect(str(warehouse_path)) as connection:
        create_warehouse(connection)
        load_places(connection, landing_dir / PLACES_FILE)
        results = _replace_changed_files(connection, paths)
        done = {path for path, *_ in results}
        results += [(path, *load_landing_file(connection, path)) for path in paths if path not in done]
        for _, status, loaded, rejected in results:
            totals["skipped"] += status == "skipped"
            totals["rows_loaded"] += loaded
            totals["rows_rejected"] += rejected
        totals["events_without_order"] = _events_without_order(connection)
    print(f"Events without an order: {totals['events_without_order']}")
    return totals


def warehouse_counts(connection: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """What is in the warehouse, for the report and the release checks.

    Keys: placed, handed_to_carrier, delivered, orders, monthly_files, postcodes, rejected,
    delivered_before_handover, events_without_order.
    """
    queries = {
        "placed": "SELECT count(*) FROM placed_orders",
        HANDED_TYPE: f"SELECT count(*) FROM shipment_events WHERE event_type = '{HANDED_TYPE}'",
        DELIVERED_TYPE: f"SELECT count(*) FROM shipment_events WHERE event_type = '{DELIVERED_TYPE}'",
        "orders": "SELECT count(*) FROM orders",
        "monthly_files": "SELECT count(*) FROM load_log",
        "postcodes": "SELECT count(*) FROM places",
        "rejected": "SELECT count(*) FROM rejected_events",
        "delivered_before_handover": "SELECT count(*) FROM orders WHERE delivered_date < handed_date",
    }
    counts = {key: connection.execute(query).fetchall()[0][0] for key, query in queries.items()}
    counts["events_without_order"] = _events_without_order(connection)
    return counts
