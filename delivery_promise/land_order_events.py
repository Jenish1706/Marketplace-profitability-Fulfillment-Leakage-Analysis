"""Turn the source CSV files into one event file per month, so one month can be loaded again alone."""

from pathlib import Path

from delivery_promise.settings import LANDING_DIR, RAW_DIR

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


def land_order_events(raw_dir: Path = RAW_DIR, landing_dir: Path = LANDING_DIR) -> dict[str, int]:
    """Write order_events_YYYY_MM.parquet and places.parquet.

    Returns counts: placed, handed_to_carrier, delivered, monthly_files, postcodes.
    """
    raise NotImplementedError
