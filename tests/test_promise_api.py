"""The API must answer by the same rules as the backtest and refuse bad input clearly."""

import json
import re
import shutil
from pathlib import Path

import duckdb
import lightgbm
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from delivery_promise import settings
from delivery_promise.build_release import (
    ReleaseCheckError,
    build_release,
    check_decision,
    check_promises,
    check_scoring,
    write_release,
)
from delivery_promise.load_event_warehouse import create_warehouse
from delivery_promise.promise_api import OrderRequest, create_app, order_features
from delivery_promise.promise_model import FEATURES, export_trees

# One tree: up to 100 km adds 1 day, farther or unknown distance adds 3.
TREE = [[FEATURES.index("distance_km"), 100.0, 1, 2, 0], [-1, 1.0, 0, 0, 0], [-1, 3.0, 0, 0, 0]]
MODEL = {"model_version": "test-1", "features": FEATURES, "trees": [TREE]}
REPORT = {"data_as_of": "2018-08-27", "weeks": []}
EXAMPLE = {"order_id": "o1", "seller_id": "known", "customer_zip": "01310", "real_days": None}
TABLES = {
    "data_as_of": "2018-08-27",
    "sellers": {
        "known": ["SP", -23.5, -46.6, 10, 2],
        "thin": ["SP", -23.5, -46.6, 9, 40],
        "lonely": ["AC", None, None, 0, None],
    },
    "seller_states": {"SP": [30, 4], "AC": [29, 50]},
    "routes": {"SP>SP": [30, 5], "SP>RJ": [29, 60]},
    "customer_states": {"SP": [500, 6], "RJ": [30, 9]},
    "country": {"handling": [1000, 3], "travel": [1000, 11]},
    "places": {"01310": ["SP", -23.5, -46.6], "20000": ["RJ", -22.9, -43.2]},
    "margins": {"country": {"balanced": 10, "careful": 15}, "states": {"SP": {"balanced": 4, "careful": 7}}},
    "examples": [EXAMPLE],
}
ORDER = {"seller_id": "known", "customer_zip": "01310", "price": 100, "freight": 10}


@pytest.fixture
def release_dir(tmp_path):
    files = {settings.TABLES_FILE: TABLES, settings.MODEL_FILE: MODEL, settings.REPORT_FILE: REPORT}
    for name, content in files.items():
        (tmp_path / name).write_text(json.dumps(content), encoding="utf-8")
    return tmp_path


@pytest.fixture
def client(release_dir, monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    with TestClient(create_app(release_dir)) as running:
        yield running


def ask(client, **changes):
    response = client.post("/api/promise", json=ORDER | changes)
    assert response.status_code == 200, response.text
    return response.json()


def test_known_seller_gets_its_own_time_and_its_route(client):
    assert ask(client) == {
        "likely_date": "2018-09-04",  # 2 handling + 5 travel + 1 from the model
        "promise_date": "2018-09-08",
        "likely_days": 8,
        "promise_days": 12,
        "handling_level": "seller",
        "travel_level": "route",
        "model_version": "test-1",
        "data_as_of": "2018-08-27",
    }


def test_careful_promises_later_but_expects_the_same_day(client):
    balanced, careful = ask(client), ask(client, safety="careful")
    assert careful["likely_date"] == balanced["likely_date"]
    assert (balanced["promise_days"], careful["promise_days"]) == (12, 15)


def test_thin_seller_and_thin_route_fall_back_to_groups(client):
    answer = ask(client, seller_id="thin", customer_zip="20000")
    assert (answer["handling_level"], answer["travel_level"]) == ("seller state", "customer state")
    assert answer["likely_days"] == 4 + 9 + 3


def test_unknown_seller_uses_country_handling_and_customer_state_travel(client):
    answer = ask(client, seller_id="nobody")
    assert (answer["handling_level"], answer["travel_level"]) == ("country", "customer state")
    assert (answer["likely_days"], answer["promise_days"]) == (3 + 6 + 3, 3 + 6 + 3 + 4)


def test_unknown_postcode_uses_country_travel_and_country_margin(client):
    answer = ask(client, customer_zip="99999")
    assert (answer["handling_level"], answer["travel_level"]) == ("seller", "country")
    assert (answer["likely_days"], answer["promise_days"]) == (2 + 11 + 3, 2 + 11 + 3 + 10)


def test_unknown_positions_stay_missing_and_unknown_counts_are_zero():
    row = order_features(TABLES, OrderRequest(**ORDER | {"seller_id": "lonely", "customer_zip": "99999"}))
    assert [row[name] for name in ("distance_km", "seller_lat", "customer_lat", "weight_g")] == [None] * 4
    assert (row["seller_orders"], row["route_orders"], row["handling_level"]) == (0, 0, "country")


def test_inputs_match_the_warehouse_definitions():
    order = OrderRequest(**ORDER | {"customer_zip": "20000", "placed_at": "2018-09-02T23:10:00"})
    row = order_features(TABLES, order)
    assert set(FEATURES) <= set(row)
    assert (row["weekday"], row["placed_hour"], row["pays_by_boleto"]) == (6, 23, False)  # a Sunday
    assert row["distance_km"] == pytest.approx(355.0, abs=2.0)
    assert row["baseline_days"] == row["usual_handling_days"] + row["usual_travel_days"]


def test_default_order_time_is_noon_on_the_release_date():
    order = OrderRequest(**ORDER)
    assert (order.placed_at.isoformat(), order.safety, order.item_count) == ("2018-08-27T12:00:00", "balanced", 1)


@pytest.mark.parametrize(
    "field, value",
    [
        ("price", -1),
        ("price", 100_001),
        ("freight", -0.5),
        ("freight", 100_001),
        ("weight_g", -1),
        ("volume_cm3", -1),
        ("item_count", 0),
        ("item_count", 51),
        ("customer_zip", "1310"),
        ("customer_zip", "0131a"),
        ("customer_zip", 1310),
        ("seller_id", "x" * 65),
        ("placed_at", "2018-08-26T23:59:00"),
        ("placed_at", "2018-09-03T00:00:00"),
        ("safety", "reckless"),
        ("price", None),
        ("price", "12"),  # a text or a boolean is not guessed to be a number
        ("freight", True),
        ("weight_g", True),
        ("item_count", True),
        ("pays_by_boleto", "yes"),
    ],
)
def test_bad_input_is_refused_and_names_the_field(client, field, value):
    response = client.post("/api/promise", json=ORDER | {field: value})
    assert response.status_code == 422
    assert response.json()["detail"].startswith(f"{field}: ")


@pytest.mark.parametrize("field", ["price", "freight", "weight_g", "volume_cm3", "item_count", "placed_at"])
@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_numbers_that_are_not_finite_are_refused_without_crashing(client, field, number):
    body = json.dumps(ORDER | {field: "HERE"}).replace('"HERE"', number)
    response = client.post("/api/promise", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"].startswith(f"{field}: ")


@pytest.mark.parametrize("body", ["", "not json", "[1, 2]", "NaN"])
def test_a_body_that_is_not_an_order_is_refused(client, body):
    response = client.post("/api/promise", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"]


def test_read_routes_return_the_release(client):
    assert client.get("/api/examples").json() == [EXAMPLE]
    assert client.get("/api/report").json() == REPORT
    assert client.get("/api/health").json() == {"data_as_of": "2018-08-27", "model_version": "test-1"}


def test_release_with_other_inputs_stops_the_start(release_dir):
    (release_dir / settings.MODEL_FILE).write_text(json.dumps(MODEL | {"features": ["price"]}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="other inputs"), TestClient(create_app(release_dir)):
        pass


def test_page_is_served_locally_but_not_by_the_function_on_vercel(client, release_dir, monkeypatch):
    assert "Delivery Promise Engine" in client.get("/").text
    monkeypatch.setenv("VERCEL", "1")
    with TestClient(create_app(release_dir)) as hosted:
        assert hosted.get("/").status_code == 404


def test_page_is_small_and_never_inserts_html():
    page = (settings.PUBLIC_DIR / "index.html").read_text(encoding="utf-8")
    assert len(page.splitlines()) <= 300
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", page)


def test_release_that_fails_a_check_is_not_written(tmp_path):
    (tmp_path / settings.MODEL_FILE).write_text("the old release", encoding="utf-8")
    with duckdb.connect() as incomplete:
        create_warehouse(incomplete)
        with pytest.raises(ReleaseCheckError, match="counts differ"):
            build_release(incomplete, {}, {}, None, tmp_path)
    assert [path.name for path in tmp_path.iterdir()] == [settings.MODEL_FILE]
    assert (tmp_path / settings.MODEL_FILE).read_text(encoding="utf-8") == "the old release"


@pytest.mark.parametrize("gain, ship, trees", [(0.1, "lightgbm", [TREE]), (0.5, "baseline", []), (0.5, "lightgbm", [])])
def test_release_refuses_a_model_the_rule_did_not_pick(gain, ship, trees):
    with pytest.raises(ReleaseCheckError, match="decision rule"):
        check_decision(
            {"gain_days": gain, "gain_range": [0.05, 1.0], "weeks_better": 9, "weeks": 18, "ship": ship}, trees
        )


def test_committed_release_is_small():
    files = list(settings.RELEASE_DIR.glob("*.json"))
    assert len(files) == 3 and sum(path.stat().st_size for path in files) < settings.MAX_RELEASE_BYTES


def test_api_answers_equal_the_backtest_for_the_last_week():
    query = """SELECT o.seller_id, o.customer_zip, o.weight_g, o.volume_cm3, o.price, o.freight, o.item_count,
                      o.pays_by_boleto, o.placed_date, o.placed_hour, p.likely_days, p.margin_94, p.margin_97
               FROM predictions p JOIN orders o USING (order_id) WHERE p.as_of = ?"""
    with duckdb.connect(str(settings.WAREHOUSE_PATH), read_only=True) as connection:
        frame = connection.execute(query, [settings.LAST_REPORT_WEEK])
        names = [column[0] for column in frame.description]
        orders = [dict(zip(names, row, strict=True)) for row in frame.fetchall()]
    different = []
    with TestClient(create_app()) as client:
        for order in orders:
            placed_at = f"{order.pop('placed_date')}T{order.pop('placed_hour'):02d}:00:00"
            likely = order.pop("likely_days")
            margins = {"balanced": order.pop("margin_94"), "careful": order.pop("margin_97")}
            order["pays_by_boleto"] = bool(order["pays_by_boleto"])
            for safety, margin in margins.items():
                answer = client.post("/api/promise", json=order | {"placed_at": placed_at, "safety": safety}).json()
                if (answer.get("likely_days"), answer.get("promise_days")) != (likely, likely + margin):
                    different.append((order["seller_id"], order["customer_zip"], safety, answer, likely, margin))
    assert len(orders) == 116
    assert different == []


def test_release_knows_the_state_of_every_postcode_ordered_from():
    query = "SELECT DISTINCT customer_zip, customer_state FROM placed_orders WHERE event_date < ?"
    with duckdb.connect(str(settings.WAREHOUSE_PATH), read_only=True) as connection:
        seen = connection.execute(query, [settings.DATA_AS_OF]).fetchall()
    places = json.loads((settings.RELEASE_DIR / settings.TABLES_FILE).read_text(encoding="utf-8"))["places"]
    assert [(code, state) for code, state in seen if places.get(code, [None])[0] != state] == []


def test_a_failed_move_leaves_the_old_release(tmp_path, monkeypatch):
    for name in ("a.json", "b.json"):
        (tmp_path / name).write_text("old", encoding="utf-8")
    real_move = shutil.move

    def locked_second_file(source, target):
        if Path(target).name == "b.json":
            raise PermissionError("locked")
        return real_move(source, target)

    monkeypatch.setattr("shutil.move", locked_second_file)
    with pytest.raises(PermissionError):
        write_release({"a.json": {}, "b.json": {}, "new.json": {}}, tmp_path)
    assert {path.name: path.read_text(encoding="utf-8") for path in tmp_path.iterdir()} == {
        "a.json": "old",
        "b.json": "old",
    }


@pytest.mark.parametrize("likely, margin", [(0, 5), (91, 5), (None, 5), (4, None), (4, -1)])
def test_release_refuses_impossible_promises(likely, margin):
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE predictions (as_of DATE, likely_days INT, margin_94 INT, margin_97 INT)")
        row = [settings.LAST_REPORT_WEEK, likely, margin, margin]
        connection.execute("INSERT INTO predictions VALUES (?, ?, ?, ?)", row)
        with pytest.raises(ReleaseCheckError, match="likely days"):
            check_promises(connection)


def test_release_refuses_scores_that_differ_from_lightgbm():
    frame = pd.DataFrame(np.random.default_rng(0).random((300, len(FEATURES))), columns=FEATURES)
    data = lightgbm.Dataset(frame, label=frame[FEATURES[0]])
    booster = lightgbm.train({"objective": "l1", "verbosity": -1}, data, num_boost_round=2)
    trees = export_trees(booster)
    with duckdb.connect() as connection:
        connection.register("made_up", frame.assign(as_of=settings.LAST_REPORT_WEEK))
        connection.execute("CREATE TABLE weekly_features AS SELECT * FROM made_up")
        check_scoring(connection, booster, trees)
        trees[0][-1][1] += 0.5
        with pytest.raises(ReleaseCheckError, match="differs from LightGBM"):
            check_scoring(connection, booster, trees)
