"""Answer: when will this order arrive, and which date is safe to promise? Uses no data libraries."""

import json
import math
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from delivery_promise import settings
from delivery_promise.promise_model import FEATURES, likely_days, margin_for

router = APIRouter(prefix="/api")


class OrderRequest(BaseModel):
    """One order to promise a date for. price, freight, weight and volume are totals for the order.

    Numbers and the boleto flag are strict: a text or a boolean is refused, never guessed to be a number.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    seller_id: str = Field(max_length=settings.MAX_SELLER_ID_LENGTH)
    customer_zip: str = Field(pattern=r"^[0-9]{5}$")
    weight_g: float | None = Field(None, ge=0, strict=True)
    volume_cm3: float | None = Field(None, ge=0, strict=True)
    price: float = Field(ge=0, le=settings.MAX_MONEY, strict=True)
    freight: float = Field(ge=0, le=settings.MAX_MONEY, strict=True)
    item_count: int = Field(1, ge=1, le=settings.MAX_ITEMS, strict=True)
    pays_by_boleto: bool = Field(False, strict=True)
    placed_at: datetime = datetime.combine(settings.DATA_AS_OF, time(settings.DEFAULT_ORDER_HOUR))
    safety: Literal["balanced", "careful"] = "balanced"

    @field_validator("placed_at")
    @classmethod
    def inside_release_week(cls, value: datetime) -> datetime:
        """The release only knows what was true before its date, for one week of orders."""
        if not settings.DATA_AS_OF <= value.date() <= settings.LAST_ORDER_DATE:
            raise ValueError(f"placed_at must be from {settings.DATA_AS_OF} to {settings.LAST_ORDER_DATE}")
        return value


def distance_km(lat1: float | None, lng1: float | None, lat2: float | None, lng2: float | None) -> float | None:
    """Same formula as the warehouse view, so the model sees the same number. Unknown stays None."""
    if None in (lat1, lng1, lat2, lng2):
        return None
    east = (lng1 - lng2) * math.cos(math.radians((lat1 + lat2) / 2))
    return 111.2 * math.sqrt((lat1 - lat2) ** 2 + east**2)


def pick_days(levels: list, country_days: int) -> tuple[str, int]:
    """First level with enough orders, else the country. Each level is (name, [count, days], minimum)."""
    for name, (count, days), minimum in levels:
        if count >= minimum:
            return name, days
    return "country", country_days


def order_features(tables: dict, order: OrderRequest) -> dict:
    """The model inputs for a new order, chosen by the same rules as the weekly features query."""
    seller = tables["sellers"].get(order.seller_id, [None, None, None, 0, None])
    seller_state, seller_lat, seller_lng, seller_orders, seller_days = seller
    customer_state, customer_lat, customer_lng = tables["places"].get(order.customer_zip, [None, None, None])
    route = tables["routes"].get(f"{seller_state}>{customer_state}", [0, None])
    nothing = [0, None]
    handling_level, handling_days = pick_days(
        [
            ("seller", [seller_orders, seller_days], settings.SELLER_MIN_ORDERS),
            ("seller state", tables["seller_states"].get(seller_state, nothing), settings.GROUP_MIN_ORDERS),
        ],
        tables["country"]["handling"][1],
    )
    travel_level, travel_days = pick_days(
        [
            ("route", route, settings.GROUP_MIN_ORDERS),
            ("customer state", tables["customer_states"].get(customer_state, nothing), settings.GROUP_MIN_ORDERS),
        ],
        tables["country"]["travel"][1],
    )
    return {
        **order.model_dump(include=set(FEATURES)),
        "usual_handling_days": handling_days,
        "usual_travel_days": travel_days,
        "baseline_days": handling_days + travel_days,
        "seller_orders": seller_orders,
        "route_orders": route[0],
        "distance_km": distance_km(seller_lat, seller_lng, customer_lat, customer_lng),
        "customer_lat": customer_lat,
        "customer_lng": customer_lng,
        "seller_lat": seller_lat,
        "seller_lng": seller_lng,
        "weekday": order.placed_at.weekday(),
        "placed_hour": order.placed_at.hour,
        "handling_level": handling_level,
        "travel_level": travel_level,
        "customer_state": customer_state,
    }


def date_after(start: date, days: int) -> str:
    """ISO date `days` after `start`."""
    return (start + timedelta(days=days)).isoformat()


@router.post("/promise")
def promise(order: OrderRequest, request: Request) -> dict:
    """The likely arrival date and the date that is safe to promise."""
    tables, model = request.app.state.tables, request.app.state.model
    row = order_features(tables, order)
    likely = likely_days(model["trees"], row)
    promised = likely + margin_for(tables["margins"], row["customer_state"], order.safety)
    placed = order.placed_at.date()
    return {
        "likely_date": date_after(placed, likely),
        "promise_date": date_after(placed, promised),
        "likely_days": likely,
        "promise_days": promised,
        "handling_level": row["handling_level"],
        "travel_level": row["travel_level"],
        "model_version": model["model_version"],
        "data_as_of": tables["data_as_of"],
    }


@router.get("/examples")
def examples(request: Request) -> list:
    """Real orders from the release week, with what the marketplace promised and what happened."""
    return request.app.state.tables["examples"]


@router.get("/report")
def report(request: Request) -> dict:
    """The backtest report, unchanged."""
    return request.app.state.report


@router.get("/health")
def health(request: Request) -> dict:
    """Which data and model are being served."""
    state = request.app.state
    return {"data_as_of": state.tables["data_as_of"], "model_version": state.model["model_version"]}


def explain_bad_input(request: Request, error: RequestValidationError) -> JSONResponse:
    """Name the field and the rule only: echoing a NaN input back would crash the JSON reply."""
    problems = []
    for item in error.errors():
        message = "must be 5 digits" if item["type"] == "string_pattern_mismatch" else item["msg"]
        problems.append(f"{'.'.join(map(str, item['loc'][1:])) or 'body'}: {message}")
    return JSONResponse({"detail": "; ".join(problems)}, status_code=422)


def read_release(release_dir: Path, name: str) -> dict:
    """One release file. A missing file stops the start-up with its path."""
    return json.loads((release_dir / name).read_text(encoding="utf-8"))


def create_app(release_dir: Path = settings.RELEASE_DIR) -> FastAPI:
    """FastAPI app with POST /api/promise and GET /api/examples, /api/report, /api/health.

    The release files are read once, when the app starts.
    """

    @asynccontextmanager
    async def load_release(app: FastAPI):
        app.state.tables = read_release(release_dir, settings.TABLES_FILE)
        app.state.model = read_release(release_dir, settings.MODEL_FILE)
        app.state.report = read_release(release_dir, settings.REPORT_FILE)
        if app.state.model["features"] != FEATURES:
            raise RuntimeError(f"{settings.MODEL_FILE} was trained on other inputs than this code reads")
        yield

    app = FastAPI(title="Delivery Promise Engine", lifespan=load_release)
    app.add_exception_handler(RequestValidationError, explain_bad_input)
    app.include_router(router)
    if "VERCEL" not in os.environ:  # Vercel serves public/ itself
        app.mount("/", StaticFiles(directory=settings.PUBLIC_DIR, html=True))
    return app


app = create_app()
