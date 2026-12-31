"""Loading must stay correct when files are repeated, changed, shuffled or broken."""

import csv
import random
import shutil

import duckdb
import pytest

from delivery_promise.land_order_events import PLACED_COLUMNS, land_order_events
from delivery_promise.load_event_warehouse import (
    create_warehouse,
    load_event_warehouse,
    load_landing_file,
    load_places,
    warehouse_counts,
)

ORDERS = [  # order_id, status, purchased, handed to carrier, delivered, promised
    ("a", "delivered", "2017-01-30 10:00:00", "2017-02-01 09:00:00", "2017-02-06 15:00:00", "2017-02-20 00:00:00"),
    ("b", "delivered", "2017-02-07 23:00:00", "2017-02-09 09:00:00", "2017-03-02 15:00:00", "2017-03-01 00:00:00"),
    ("c", "shipped", "2017-03-03 08:00:00", "2017-03-06 09:00:00", "2017-03-09 15:00:00", "2017-03-20 00:00:00"),
]


def write_csv(folder, name, header, rows):
    with open(folder / f"olist_{name}_dataset.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


@pytest.fixture
def landing(tmp_path):
    """Three made-up orders: two delivered, one still on the way."""
    raw = tmp_path / "raw"
    raw.mkdir()
    write_csv(
        raw,
        "orders",
        ["order_id", "order_status", "order_purchase_timestamp", "order_delivered_carrier_date"]
        + ["order_delivered_customer_date", "order_estimated_delivery_date", "customer_id"],
        [(*order, f"cust-{order[0]}") for order in ORDERS],
    )
    items = [(order[0], "1", "prod", "sell", "10.5", "2.0") for order in ORDERS]
    write_csv(
        raw, "order_items", ["order_id", "order_item_id", "product_id", "seller_id", "price", "freight_value"], items
    )
    sizes = ["product_weight_g", "product_length_cm", "product_height_cm", "product_width_cm"]
    write_csv(raw, "products", ["product_id", *sizes], [("prod", "100", "2", "3", "4")])
    write_csv(raw, "order_payments", ["order_id", "payment_type", "payment_value"], [("a", "boleto", "12.5")])
    customers = [(f"cust-{order[0]}", "01037", "SP") for order in ORDERS]
    write_csv(raw, "customers", ["customer_id", "customer_zip_code_prefix", "customer_state"], customers)
    write_csv(raw, "sellers", ["seller_id", "seller_zip_code_prefix", "seller_state"], [("sell", "20000", "RJ")])
    places = ["geolocation_zip_code_prefix", "geolocation_lat", "geolocation_lng", "geolocation_state"]
    write_csv(raw, "geolocation", places, [("01037", "-23.5", "-46.6", "SP"), ("20000", "-22.9", "-43.2", "RJ")])
    folder = tmp_path / "landing"
    counts = land_order_events(raw, folder)
    assert counts == {"placed": 3, "handed_to_carrier": 3, "delivered": 2, "monthly_files": 3, "postcodes": 2}
    return folder


def event(order_id, event_type="placed", day="2017-05-02", **changes):
    """One made-up event row with every column of an event file."""
    row = {"event_id": f"{order_id}:{event_type}", "event_type": event_type, "event_date": day, "order_id": order_id}
    row.update(dict.fromkeys(PLACED_COLUMNS))
    if event_type == "placed":
        row.update(seller_id="s", seller_state="SP", customer_state="RJ", price=1.0, freight=1.0)
    row.update(changes)
    return row


def write_parquet(path, columns: str, values: list):
    with duckdb.connect() as source:
        source.execute(f"CREATE TABLE made ({columns})")
        if values:
            source.executemany(f"INSERT INTO made VALUES ({', '.join('?' * len(values[0]))})", values)
        source.execute(f"COPY made TO '{path.as_posix()}' (FORMAT parquet)")
    return path


def write_events(path, rows):
    types = dict(
        event_date="DATE",
        price="DOUBLE",
        freight="DOUBLE",
        weight_g="DOUBLE",
        volume_cm3="DOUBLE",
        placed_hour="BIGINT",
    )
    columns = ", ".join(f"{name} {types.get(name, 'VARCHAR')}" for name in rows[0])
    return write_parquet(path, columns, [list(row.values()) for row in rows])


def write_places(folder):
    write_parquet(folder / "places.parquet", "zip VARCHAR, state VARCHAR, lat DOUBLE, lng DOUBLE", [])


def snapshot(warehouse):
    """Everything a load can change, without the load times."""
    with duckdb.connect(str(warehouse)) as connection:
        tables = ("orders", "shipment_events", "places", "rejected_events")
        rows = {table: connection.execute(f"SELECT * FROM {table} ORDER BY ALL").fetchall() for table in tables}
        rows["load_log"] = connection.execute("SELECT * EXCLUDE (loaded_at) FROM load_log ORDER BY ALL").fetchall()
    return rows


@pytest.fixture
def connection():
    with duckdb.connect() as open_connection:
        create_warehouse(open_connection)
        yield open_connection


def test_loading_twice_changes_nothing(landing, tmp_path):
    warehouse = tmp_path / "warehouse.duckdb"
    first = load_event_warehouse(landing, warehouse)
    before = snapshot(warehouse)
    second = load_event_warehouse(landing, warehouse)
    assert first == {"files": 3, "skipped": 0, "rows_loaded": 8, "rows_rejected": 0, "events_without_order": 0}
    assert second == {"files": 3, "skipped": 3, "rows_loaded": 0, "rows_rejected": 0, "events_without_order": 0}
    assert snapshot(warehouse) == before


def test_view_and_counts_keep_postcode_zero(landing, tmp_path):
    warehouse = tmp_path / "warehouse.duckdb"
    load_event_warehouse(landing, warehouse)
    with duckdb.connect(str(warehouse)) as connection:
        row = connection.execute("SELECT * FROM orders WHERE order_id = 'a'").df().iloc[0]
        undelivered = connection.execute("SELECT delivered_date FROM orders WHERE order_id = 'c'").fetchall()
        counts = warehouse_counts(connection)
    assert row["customer_zip"] == "01037"
    assert row["distance_km"] == pytest.approx(353.9, abs=0.5)
    assert (row["weekday"], row["pays_by_boleto"], row["volume_cm3"]) == (0, 1, 24.0)
    assert undelivered == [(None,)]
    assert counts == {
        "placed": 3,
        "handed_to_carrier": 3,
        "delivered": 2,
        "orders": 3,
        "monthly_files": 3,
        "postcodes": 2,
        "rejected": 0,
        "delivered_before_handover": 0,
        "events_without_order": 0,
    }


def test_file_order_does_not_matter(landing, connection, tmp_path):
    load_event_warehouse(landing, tmp_path / "sorted.duckdb")
    paths = sorted(landing.glob("order_events_*.parquet"))
    random.Random(3).shuffle(paths)
    shuffled = tmp_path / "shuffled.duckdb"
    with duckdb.connect(str(shuffled)) as other:
        create_warehouse(other)
        load_places(other, landing / "places.parquet")
        for path in paths:
            assert load_landing_file(other, path)[0] == "loaded"
    assert snapshot(shuffled) == snapshot(tmp_path / "sorted.duckdb")


def test_changed_file_replaces_its_own_rows(connection, tmp_path):
    path = write_events(tmp_path / "order_events_2017_05.parquet", [event("a"), event("b")])
    other = write_events(tmp_path / "order_events_2017_06.parquet", [event("z", day="2017-06-01")])
    assert load_landing_file(connection, path) == ("loaded", 2, 0)
    load_landing_file(connection, other)
    write_events(path, [event("a", price=9.0), event("c")])
    assert load_landing_file(connection, path) == ("replaced", 2, 0)
    rows = connection.execute("SELECT order_id, price FROM placed_orders ORDER BY 1").fetchall()
    assert rows == [("a", 9.0), ("c", 1.0), ("z", 1.0)]
    assert warehouse_counts(connection)["monthly_files"] == 2


def test_delivery_may_arrive_before_its_order(connection, tmp_path):
    delivery = write_events(tmp_path / "order_events_2017_06.parquet", [event("a", "delivered", "2017-06-01")])
    load_landing_file(connection, delivery)
    assert warehouse_counts(connection)["events_without_order"] == 1
    load_landing_file(connection, write_events(tmp_path / "order_events_2017_05.parquet", [event("a")]))
    assert warehouse_counts(connection)["events_without_order"] == 0
    assert connection.execute("SELECT delivered_date IS NOT NULL FROM orders").fetchall() == [(True,)]


def test_bad_file_rolls_back(connection, tmp_path):
    path = write_events(tmp_path / "order_events_2017_05.parquet", [event("a")])
    load_landing_file(connection, path)
    log = connection.execute("SELECT * FROM load_log").fetchall()
    write_events(path, [event("b"), event("c", price=-1.0)])
    with pytest.raises(ValueError, match="1 of 2 rows rejected"):
        load_landing_file(connection, path)
    assert connection.execute("SELECT order_id FROM placed_orders").fetchall() == [("a",)]
    assert connection.execute("SELECT * FROM load_log").fetchall() == log
    assert warehouse_counts(connection)["rejected"] == 0


def test_copy_under_a_new_name_is_refused(connection, tmp_path):
    path = write_events(tmp_path / "order_events_2017_05.parquet", [event("a"), event("a", "delivered")])
    load_landing_file(connection, path)
    copy = shutil.copy(path, tmp_path / "order_events_2017_05_copy.parquet")
    with pytest.raises(ValueError, match="event already loaded"):
        load_landing_file(connection, tmp_path / copy)
    counts = warehouse_counts(connection)
    assert (counts["placed"], counts["delivered"], counts["monthly_files"]) == (1, 1, 1)


def test_few_bad_rows_are_stored_with_their_reason(connection, tmp_path):
    bad = [
        event("x1", "lost"),
        event(""),
        event("x2", day=None),
        event("x3", day="2019-01-01"),
        event("x4", customer_state=None),
        event("x5", freight=-0.5),
        event("good-0", price=99.0),
        event("x6", price=None),
        event("x7", freight=float("nan")),
        event("x8", weight_g=-5.0),
        event("x9", placed_hour=24),
        event("x10", customer_zip="1037"),
        event("x11", customer_state=" "),
        event("x12", seller_id=" "),
        event(" good-1"),
    ]
    rows = [event(f"good-{number}") for number in range(2000)] + bad
    path = write_events(tmp_path / "order_events_2017_05.parquet", rows)
    assert load_landing_file(connection, path) == ("loaded", 2000, 15)
    reasons = dict(connection.execute("SELECT reason, count(*) FROM rejected_events GROUP BY 1").fetchall())
    assert reasons == {
        "unknown event type": 1,
        "empty order id": 1,
        "date missing or out of range": 2,
        "placed without seller or customer state": 2,
        "negative price or freight": 1,
        "event already loaded": 1,
        "placed without a seller": 1,
        "placed without a usable price or freight": 2,
        "impossible weight, size or hour": 2,
        "postcode is not five digits": 1,
        "order id with spaces around it": 1,
    }
    first = connection.execute("SELECT price FROM placed_orders WHERE order_id = 'good-0'").fetchall()
    assert first == [(1.0,)]  # of two copies the first one counts


def test_event_moved_between_two_changed_files_is_kept(tmp_path):
    may = [event(f"m{i}") for i in range(200)]
    june = [event(f"j{i}", day="2017-06-02") for i in range(200)]
    write_places(tmp_path)
    write_events(tmp_path / "order_events_2017_05.parquet", may)
    write_events(tmp_path / "order_events_2017_06.parquet", june + [event("m0", "delivered", "2017-06-01")])
    warehouse = tmp_path / "warehouse.duckdb"
    load_event_warehouse(tmp_path, warehouse)
    write_events(tmp_path / "order_events_2017_05.parquet", may + [event("m0", "delivered", "2017-05-31")])
    write_events(tmp_path / "order_events_2017_06.parquet", june)
    totals = load_event_warehouse(tmp_path, warehouse)
    assert totals["rows_rejected"] == 0
    with duckdb.connect(str(warehouse)) as check:
        found = check.execute("SELECT delivered_date::VARCHAR FROM orders WHERE order_id = 'm0'").fetchall()
    assert found == [("2017-05-31",)]


def test_a_corrected_file_gives_back_the_copy_another_file_holds(tmp_path):
    may = [event(f"m{i}") for i in range(200)]
    june = [event(f"j{i}", day="2017-06-02") for i in range(200)]
    delivery = event("m0", "delivered", "2017-06-01")
    write_places(tmp_path)
    write_events(tmp_path / "order_events_2017_05.parquet", may + [delivery])
    write_events(tmp_path / "order_events_2017_06.parquet", june + [delivery])
    load_event_warehouse(tmp_path, tmp_path / "warehouse.duckdb")
    write_events(tmp_path / "order_events_2017_05.parquet", may)
    load_event_warehouse(tmp_path, tmp_path / "warehouse.duckdb")
    load_event_warehouse(tmp_path, tmp_path / "fresh.duckdb")
    assert snapshot(tmp_path / "warehouse.duckdb") == snapshot(tmp_path / "fresh.duckdb")


def test_changed_files_are_replaced_all_or_none(tmp_path):
    may, june = tmp_path / "order_events_2017_05.parquet", tmp_path / "order_events_2017_06.parquet"
    write_places(tmp_path)
    write_events(may, [event("a")])
    write_events(june, [event("b", day="2017-06-01")])
    load_event_warehouse(tmp_path, tmp_path / "warehouse.duckdb")
    before = snapshot(tmp_path / "warehouse.duckdb")
    write_events(may, [event("a", price=9.0)])
    write_events(june, [event("b", day="2017-06-01", price=-1.0)])
    with pytest.raises(ValueError, match="rows rejected"):
        load_event_warehouse(tmp_path, tmp_path / "warehouse.duckdb")
    assert snapshot(tmp_path / "warehouse.duckdb") == before
