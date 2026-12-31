# Delivery Promise Engine

Tells a shopper when an order will arrive, and notices when its own promise stops being reliable.

When an order is placed it answers: when will it probably arrive, which date is safe to promise, and has the
promise been reliable lately? It is one data pipeline, one small model, one API and one page, built on past
orders from Brazil (2016 to 2018). There are no live orders: every result is a replay of the past.

![The page: an example order, its timeline and the weekly error chart](public/screenshot.png)

There is no live site. It runs on your own computer: see [Run it](#run-it).

## Results

A small model predicts the likely date. The promise adds a safety margin learned from how late recent orders
were, counting those still on the way. Balanced aims to be late for at most 6% of orders, Careful for 3%.

Error is the average number of days between the likely and the real delivery date.

| Period | Orders | Baseline error | Model error | Marketplace promise | Balanced (target 6% late) | Careful (target 3% late) |
|---|---|---|---|---|---|---|
| Tune: Jul-Dec 2017 | 29,315 | 5.388 | 4.857 | 24.4 days, 6.5% late | 23.3 days, 7.1% late | 30.9 days, 3.3% late |
| Decide: Jan-Apr 2018 | 27,425 | 6.249 | 5.790 | 24.8 days, 10.8% late | 30.6 days, 5.3% late | 36.2 days, 3.0% late |
| Final period: May-Aug 2018 | 25,352 | 3.572 | 3.486 | 22.0 days, 4.4% late | 20.2 days, 4.0% late | 26.1 days, 1.5% late |

- **The model's gain in the final period is not proven** (0.085 days, and the range includes 0).
- **Promises are longer than with the first margin**, which forgot slow orders still on the way: Balanced is five to
  six days longer in 2017 and early 2018, about three in the final period.
- **At the marketplace's own late share** our promises average 24.3 days against its 24.4 (tune), 24.6 against
  24.8 (decide) and 20.2 against 22.0 (final). This is worked out after the fact.
- The method was chosen on tune and decide. May to August 2018 had been looked at during planning, so it is a
  final period, not an untouched test.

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
