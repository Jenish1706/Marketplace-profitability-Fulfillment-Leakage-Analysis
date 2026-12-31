"""Turn the source CSV files into one event file per month, so one month can be loaded again alone."""

import re
from pathlib import Path

import duckdb

from delivery_promise.settings import EVENT_FILE_PATTERN, EVENT_TYPES, LANDING_DIR, PLACES_FILE, RAW_DIR

# Columns: event_id (order_id + ':' + event_type), event_type, event_date, order_id, then the `placed` only columns.
PLACED_COLUMNS = [
    "placed_hour",
    "seller_id",
    "seller_state",
    "seller_zip",
    "customer_state",
    "customer_zip",
    "item_count",
    "price",
    "freight",
    "weight_g",
    "volume_cm3",
    "pays_by_boleto",
    "marketplace_promise_days",
]

# raw('x') stands for the source file olist_x_dataset.csv with every column read as text.
ORDER_ROWS_SQL = """
WITH item AS (
  SELECT i.order_id, arg_min(i.seller_id, i.order_item_id::INT) AS seller_id, count(*) AS item_count,
         sum(i.price::DOUBLE) AS price, sum(i.freight_value::DOUBLE) AS freight,
         sum(p.product_weight_g::DOUBLE) AS weight_g,
         sum(p.product_length_cm::DOUBLE * p.product_height_cm::DOUBLE * p.product_width_cm::DOUBLE) AS volume_cm3
  FROM raw('order_items') i LEFT JOIN raw('products') p USING (product_id) GROUP BY 1),
pay AS (
  SELECT order_id, arg_max(payment_type, payment_value::DOUBLE) = 'boleto' AS pays_by_boleto
  FROM raw('order_payments') y GROUP BY 1)
SELECT o.order_id,
       o.order_purchase_timestamp::TIMESTAMP::DATE AS placed_date,
       hour(o.order_purchase_timestamp::TIMESTAMP) AS placed_hour,
       o.order_delivered_carrier_date::TIMESTAMP::DATE AS handed_date,
       CASE WHEN o.order_status = 'delivered' THEN o.order_delivered_customer_date::TIMESTAMP::DATE END AS delivered_date,
       o.order_estimated_delivery_date::TIMESTAMP::DATE - o.order_purchase_timestamp::TIMESTAMP::DATE AS marketplace_promise_days,
       item.*  EXCLUDE (order_id), coalesce(pay.pays_by_boleto, false)::INT AS pays_by_boleto,
       s.seller_state, s.seller_zip_code_prefix AS seller_zip,
       c.customer_state, c.customer_zip_code_prefix AS customer_zip
FROM raw('orders') o JOIN item USING (order_id) LEFT JOIN pay USING (order_id)
JOIN raw('customers') c USING (customer_id) JOIN raw('sellers') s USING (seller_id)
"""  # noqa: E501 (the tested query is kept exactly as written)

PLACES_SQL = """
SELECT g.geolocation_zip_code_prefix AS zip, mode(g.geolocation_state) AS state,
       median(g.geolocation_lat::DOUBLE) AS lat, median(g.geolocation_lng::DOUBLE) AS lng
FROM raw('geolocation') g GROUP BY 1 ORDER BY 1
"""


def _quoted(path: Path) -> str:
    """COPY and read_csv take the path inside the SQL text, so a quote in a folder name must be doubled."""
    return "'" + path.as_posix().replace("'", "''") + "'"


def _with_raw_files(sql: str, raw_dir: Path) -> str:
    """Expand raw('x') so the tested query can stay as it was written."""

    def read(match: re.Match) -> str:
        source = raw_dir / f"olist_{match.group(1)}_dataset.csv"
        return f"read_csv({_quoted(source)}, header=true, all_varchar=true)"

    return re.sub(r"raw\('(\w+)'\)", read, sql)


def _create_events(connection: duckdb.DuckDBPyConnection, raw_dir: Path) -> None:
    """One row per thing that happened, so each event is filed under the month it happened in."""
    connection.execute(f"CREATE TEMP TABLE order_rows AS {_with_raw_files(ORDER_ROWS_SQL, raw_dir)}")
    placed, handed, delivered = EVENT_TYPES
    parts = [
        f"SELECT order_id || ':{placed}' AS event_id, '{placed}' AS event_type, placed_date AS event_date, "
        f"order_id, {', '.join(PLACED_COLUMNS)} FROM order_rows"
    ]
    for event_type, date_column in ((handed, "handed_date"), (delivered, "delivered_date")):
        parts.append(
            f"SELECT order_id || ':{event_type}' AS event_id, '{event_type}' AS event_type, "
            f"{date_column} AS event_date, order_id FROM order_rows WHERE {date_column} IS NOT NULL"
        )
    connection.execute(f"CREATE TEMP TABLE events AS {' UNION ALL BY NAME '.join(parts)}")


def _write_monthly_files(connection: duckdb.DuckDBPyConnection, landing_dir: Path) -> int:
    """Write the events of each month to its own file, in a fixed order so reruns give the same file."""
    months = connection.execute("SELECT DISTINCT strftime(event_date, '%Y_%m') FROM events ORDER BY 1").fetchall()
    for (month,) in months:
        target = landing_dir / EVENT_FILE_PATTERN.replace("*", month)
        connection.execute(
            f"COPY (SELECT * FROM events WHERE strftime(event_date, '%Y_%m') = '{month}' ORDER BY event_id) "
            f"TO {_quoted(target)} (FORMAT parquet)"
        )
    return len(months)


def land_order_events(raw_dir: Path = RAW_DIR, landing_dir: Path = LANDING_DIR) -> dict[str, int]:
    """Write order_events_YYYY_MM.parquet and places.parquet.

    Returns counts: placed, handed_to_carrier, delivered, monthly_files, postcodes.
    """
    landing_dir.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as connection:
        # One thread keeps sums and ties identical between runs, so an unchanged month is not loaded again.
        connection.execute("SET threads = 1")
        _create_events(connection, raw_dir)
        by_type = dict(connection.execute("SELECT event_type, count(*) FROM events GROUP BY 1").fetchall())
        counts = {event_type: by_type.get(event_type, 0) for event_type in EVENT_TYPES}
        counts["monthly_files"] = _write_monthly_files(connection, landing_dir)
        places = _with_raw_files(PLACES_SQL, raw_dir)
        connection.execute(f"COPY ({places}) TO {_quoted(landing_dir / PLACES_FILE)} (FORMAT parquet)")
        written = f"SELECT count(*) FROM read_parquet({_quoted(landing_dir / PLACES_FILE)})"
        counts["postcodes"] = connection.execute(written).fetchall()[0][0]
    return counts
