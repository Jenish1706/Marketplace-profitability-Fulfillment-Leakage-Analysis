# Delivery Promise Engine

Tells a shopper when an order will arrive, and notices when its own promise stops being reliable.

When an order is placed it answers: when will it probably arrive, which date is safe to promise, and has the
promise been reliable lately? It is one data pipeline, one small model, one API and one page, built on past
orders from Brazil (2016 to 2018). There are no live orders: every result is a replay of the past.

![The page: an example order, its timeline and the weekly error chart](public/screenshot.png)

There is no live site. It runs on your own computer: see [Run it](#run-it).

## Results

Error is the average number of days between the likely and the real delivery date.

| Period | Orders | Baseline error | Model error | Marketplace promise | Balanced (94%) | Careful (97%) |
|---|---|---|---|---|---|---|
| Tune: Jul-Dec 2017 | 29,315 | 5.388 | 4.857 | 24.4 days, 6.5% late | 18.3 days, 14.3% late | 21.1 days, 9.4% late |
| Decide: Jan-Apr 2018 | 27,425 | 6.249 | 5.790 | 24.8 days, 10.8% late | 25.0 days, 10.2% late | 28.8 days, 6.7% late |
| Final period: May-Aug 2018 | 25,352 | 3.572 | 3.486 | 22.0 days, 4.4% late | 16.8 days, 7.6% late | 19.8 days, 4.2% late |

- The model helps in slow months. In the final period its gain of 0.085 days is **not proven**.
- Balanced promises sooner dates but, in calm months, is late more often than the marketplace.
- May to August 2018 was already looked at during planning, so it is a final period, not an untouched test.

## Run it

Needs [uv](https://docs.astral.sh/uv/). Five commands:

```text
uv sync --extra pipeline --extra dev
uv run python -m delivery_promise.run_pipeline
uv run pytest -q
uv run ruff check .
uv run uvicorn delivery_promise.promise_api:app --reload
```

Then open http://127.0.0.1:8000.

Design, checks, limits and what broke: [PROJECT_REPORT.md](PROJECT_REPORT.md).

## Data and licence

Data: Brazilian E-Commerce Public Dataset by Olist, CC BY-NC-SA 4.0. Changes: combined into events,
features and summary tables. Files in `release/` are shared under the same licence.
