"""Paths, dates and limits in one place. Standard library only, so the public API can import it."""

from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
LANDING_DIR = ROOT / "data" / "landing"
WAREHOUSE_PATH = ROOT / "data" / "delivery_warehouse.duckdb"
RELEASE_DIR = ROOT / "release"
PUBLIC_DIR = ROOT / "public"
FEATURE_SQL = ROOT / "delivery_promise" / "build_weekly_features.sql"

PLACES_FILE = "places.parquet"
EVENT_FILE_PATTERN = "order_events_*.parquet"
TABLES_FILE = "promise_tables.json"
MODEL_FILE = "delay_model.json"
REPORT_FILE = "backtest_report.json"

# Loading
EVENT_TYPES = ("placed", "handed_to_carrier", "delivered")
FIRST_EVENT_DATE = date(2016, 9, 1)
LAST_EVENT_DATE = date(2018, 12, 31)
MAX_REJECTED_SHARE = 0.01
EXPECTED_COUNTS = {
    "placed": 98_666,
    "handed_to_carrier": 97_657,
    "delivered": 96_470,
    "monthly_files": 26,
    "postcodes": 19_015,
}

# Weekly features: the same limits are written into build_weekly_features.sql
SELLER_MIN_ORDERS = 10
GROUP_MIN_ORDERS = 30

# Model and safety margin
FIRST_RETRAIN_DATE = date(2017, 5, 8)  # predictions are stored from this date
LAST_RETRAIN_DATE = date(2018, 8, 27)
RETRAIN_DAYS = 28
TREE_ROUNDS = 150
WEIGHT_DECAY_DAYS = 180
MAX_REAL_DAYS = 220
SAFETY_LEVELS = {"balanced": 0.94, "careful": 0.97}
MARGIN_WINDOW_DAYS = 60
LOST_AFTER_DAYS = 40  # an order still on the way after this many days is left out of the margin
STATE_MARGIN_ORDERS = 100

# Backtest
FIRST_REPORT_WEEK = date(2017, 7, 3)  # margins and weekly results start here
LAST_REPORT_WEEK = date(2018, 8, 27)
PERIODS = {
    "tune": (date(2017, 7, 3), date(2017, 12, 31)),
    "decide": (date(2018, 1, 1), date(2018, 4, 30)),
    "final": (date(2018, 5, 1), date(2018, 8, 31)),
}
DECISION_PERIOD = "decide"
MIN_ERROR_GAIN_DAYS = 0.30
RESAMPLES = 4000
SEED = 7

# Monitor
MONITOR_FIRST_WEEK = date(2017, 7, 31)
EARLY_WEEKS_FROM = date(2017, 1, 2)  # orders before 2017 are too few to judge
NORMAL_LAST_WEEK = date(2017, 10, 23)
OPEN_AFTER_DAYS = 14
ALERT_FACTOR = 1.5

# API: the release uses only events dated before DATA_AS_OF
DATA_AS_OF = date(2018, 8, 27)
LAST_ORDER_DATE = date(2018, 9, 2)
DEFAULT_ORDER_HOUR = 12
MAX_MONEY = 100_000
MAX_ITEMS = 50
MAX_SELLER_ID_LENGTH = 64
EXAMPLE_COUNT = 12
LIKELY_DAYS_RANGE = (1, 90)  # a release outside this range is not written
MAX_RELEASE_BYTES = 3_000_000
