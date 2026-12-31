# Delivery Promise Engine: project report

## 1. Status

| Part | State | Proof | Commit |
|---|---|---|---|
| Protect the old project | done | local tag `archive-marketplace-analysis` (not pushed); on GitHub the last old version is commit `7de5c58` | acb2c4e |
| Project base | done | `uv sync` with both extras works, `ruff check` clean | 9985430, eea06ad |
| Event files and loading | done | expected counts match; repeat, change, order, rollback, copy and zero tests pass | 679a485 |
| Model and scoring | done | plain-Python scores equal LightGBM; margin matches a hand example | 671bd67 |
| API and page | done | API tests pass; page checked in a browser at phone and desktop width | c7562d1 |
| Weekly features and baseline | done | baseline errors match; changing the future leaves a week unchanged | a7bd5fd, 19f5402 |
| Model decision | done | LightGBM shipped by the fixed rule | a7bd5fd |
| Slow-delivery monitor | done | normal level and the 14 alert weeks match | a7bd5fd |
| Release and full run | done | one command, under 2 minutes; API equals backtest for every last-week order | 487f12a |
| Breaking it on purpose | done | fresh reviews, findings reproduced and fixed (section 10) | in the part commits |
| Calibrated margin and fair comparison | done | late shares within 2 points of target in tune and decide (section 7) | f17f416, 8533265 |
| Documents | done | a test ties the numbers to `release/backtest_report.json` | 1d5286d |
| Publishing | code on GitHub; deployment on hold | on hold by the owner's choice, so there is no live site | |

## 2. The project in 60 seconds

When an order is placed, the system says when it will probably arrive, which date is safe to promise,
and whether that promise has been reliable lately. A marketplace team showing a date at checkout would use it.

It is one data pipeline, one model, one API and one page, built on past orders from Brazil (2016 to 2018).
There are no live orders: every result is a replay of the past.

- The baseline adds the seller's usual handling days to the route's usual travel days over the last 60 days.
- A small LightGBM model corrects the baseline. It helps in slow months and makes little difference in calm ones.
- The promise is the likely date plus a safety margin taken from how late recent orders were.

## 3. How it works

```text
9 CSVs -> land -> monthly event files -> load (check, reject, log) -> warehouse
       -> weekly features (only the past) -> backtest and model decision -> release JSON -> API -> page
                                          -> 14-day monitor -> report
```

| File in `delivery_promise/` | Why it exists |
|---|---|
| `settings.py` | Paths, dates and limits in one place |
| `land_order_events.py` | Source CSVs to one event file per month |
| `load_event_warehouse.py` | Checks rows, keeps rejects, loads so that repeats change nothing |
| `build_weekly_features.sql` | All point-in-time features in one query file |
| `promise_model.py` | Training, tree export, plain-Python scoring, safety margin |
| `run_backtest.py` | Weekly replay, the model decision and the measurements |
| `monitor_deliveries.py` | The same-age slow-delivery alert |
| `build_release.py` | Writes the three JSON files only when every check passes |
| `promise_api.py` | The FastAPI app |
| `run_pipeline.py` | Runs every step in order |

### Ideas used and left out

| Idea (interview name) | Used? | How, or why not |
|---|---|---|
| Files split by month (partitioned data) | Yes | One event file per month, so a changed month can be loaded again alone |
| Rules for columns and values (data contract) | Yes | Loading rules in section 4 |
| Bad rows kept apart (quarantine) | Yes | `rejected_events`, with the reason |
| Loading twice changes nothing (idempotent load) | Yes | File fingerprint in `load_log`, all or nothing |
| Late and unordered events | Yes | Deliveries may arrive before their order |
| Where did this row come from? (lineage) | Yes | Every row keeps its `source_file` |
| Only the past is used (point-in-time features) | Yes | One SQL file, proved by a test |
| Simple baseline before a model | Yes | The model must beat it by a rule fixed in advance |
| Testing on past weeks (backtest, evaluation) | Yes | 18 retrains, results with ranges, bad results shown |
| Checks before release and on input (guardrails) | Yes | Sections 5 and 9 |
| Monitoring | Yes | Every week is judged at the same age |
| Spark, Airflow, Kafka, a database server | **No** | 98,666 orders. The feature query runs in seconds on a laptop |
| Language model, RAG, agent | **No** | A date is a number. A language model would be slower, cost money and be harder to test |
| Streamlit | **No** | It keeps each visitor's state in one server's memory. One HTML page and an API are smaller and faster |

## 4. Data

The source is the Olist dataset; its licence and the changes made are in [README.md](README.md#data-and-licence).

Events: 98,666 placed, 97,657 handed to the carrier, 96,470 delivered, in 26 monthly files, and 19,015 postcodes.

| Warehouse table | One row per |
|---|---|
| `placed_orders` | order |
| `shipment_events` | order and event type |
| `places` | postcode (text, so a leading zero stays) |
| `rejected_events` | bad row, with the reason |
| `load_log` | loaded file, with its fingerprint |
| `orders` (view) | placed order, with positions, distance and weekday |
| `predictions` | order placed from 2017-05-08, with likely days and margins |

A row is rejected when the event type is unknown, the order id is empty or padded with spaces, the date is
missing or outside September 2016 to December 2018, price or freight is negative, a weight, size or hour is
impossible, a postcode is not five digits, the same event was already loaded, or a placed order lacks its
seller, a state, its price or its freight. More than 1% rejected rows in a file stops the load and changes
nothing. A file with the same content is skipped. Changed files are replaced together, all or none, along with
any file whose copy of an event was turned away.
On the full data no row is rejected and no event lacks its order.

Known problems:

- 1,278 orders have several sellers. The first item's seller is used.
- Orders with no item in the source (almost all unavailable or cancelled, none delivered) are left out, so the
  monitor does not see them.
- 20 orders are delivered before the carrier received them. They are kept; a negative gap counts as 0 days.
- 6 cancelled orders have a delivery date in the source. They are counted as not delivered.
- A postcode missing from the location file has no position, so the model sees it as unknown. Its state still
  comes from the orders placed from it.
- If a corrected source file no longer had any event in some month, that month's old event file would remain.
  Delete `data/landing/` and the warehouse to rebuild from nothing.

## 5. Preventing leaks

A prediction for week W may use only events dated before W.

Known at order time: seller and customer location, size, price, freight, item count, payment by boleto, weekday,
hour, and what earlier orders showed. Never used as input: final order status, reviews, the shipping limit date,
this order's later events, and the marketplace's promised date (kept only for comparison).

How it is proved:

- `tests/test_point_in_time.py` changes and removes events dated on or after a chosen week and shows that the
  week's usual days, levels and counts stay identical. A change in the past does move them.
- The same check runs on the real data when the warehouse exists.
- The model trains only on orders delivered before its training date. A margin reads only events before its week:
  an order not delivered by then counts as still on the way. Tests cover both.
- An order's travel time is used only when both its handover and its delivery happened before the week. A test
  holds this for an order marked delivered before it was handed over (20 such orders in all).

Release checks (a failure keeps the old release): the counts match and no week is missing, the shipped model is
the one the rule picks, plain-Python scores equal LightGBM on the last week, and every likely date is sensible
with no promise before it.

## 6. Model and decisions

- **Baseline:** seller's usual handling days (else seller state, else country) plus the route's usual travel days
  (else customer state, else country), from the last 60 days.
- **Model:** LightGBM learns real days minus baseline days, from 17 number inputs, with 150 trees of 15 leaves.
  Newer orders weigh more. It retrains every four weeks.
- **Serving:** the trees are stored as JSON and scored in plain Python, so the public API needs no model library.
- **Safety margin:** how many days later than the likely date the slow orders of the last 60 days came: enough
  to cover 94 in 100 ("balanced") or 97 in 100 ("careful"). An order still on the way counts as at least as late
  as it already is (Kaplan-Meier), so slow orders are not forgotten. One on the way for more than 40 days is
  treated as lost and left out. A state with 100 or more such orders gets its own margin.
- **Decision rule, fixed in advance:** ship the model only if it cuts the error by at least 0.30 days in
  January to April 2018 and the 95% range is above 0. The range resamples whole weeks.
- **Order of work:** the code makes the decision before it measures the final period. The report file itself is
  written once, after all release checks.

Tried and dropped:

- A future-data test that only added new orders: it still passed with the date cut-offs removed.
- A margin from delivered orders only: it forgot the slow orders still on the way, so promises were late far more
  often than their level said.
- Training only on older orders, so that slow ones had arrived (ages from two to nine weeks): no age cut the
  January to April error enough without raising the 2017 error.
- A model input for the recent share of orders still open past their usual days: the best version cut the January
  to April error but raised the 2017 error very slightly, so the rule drops it.

## 7. Results

Error is the average number of days between the likely and the real delivery date. Only delivered orders count.
Late means the real days are more than the promised days.

| Period | Orders | Baseline error | Model error | Marketplace promise | Balanced (target 6% late) | Careful (target 3% late) |
|---|---|---|---|---|---|---|
| Tune: Jul-Dec 2017 | 29,315 | 5.388 | 4.857 | 24.4 days, 6.5% late | 23.3 days, 7.1% late | 30.9 days, 3.3% late |
| Decide: Jan-Apr 2018 | 27,425 | 6.249 | 5.790 | 24.8 days, 10.8% late | 30.6 days, 5.3% late | 36.2 days, 3.0% late |
| Final period: May-Aug 2018 | 25,352 | 3.572 | 3.486 | 22.0 days, 4.4% late | 20.2 days, 4.0% late | 26.1 days, 1.5% late |

The new margin was chosen only on tune and decide. The final period was also measured earlier, with the first
margin, so these are not its first results.

| Model gain over baseline | Days | 95% range | Weeks better |
|---|---|---|---|
| Tune | 0.532 | 0.465 to 0.594 | 26 of 26 |
| Decide | 0.459 | 0.352 to 0.581 | 18 of 18 |
| Final period | 0.085 | -0.082 to 0.240 | 13 of 18 |

**At the marketplace's own late share.** Every Balanced promise is moved by the same number of days until no
more orders are late than under the marketplace's promise. The move is picked after the fact, so this compares
how well the two rank orders. It is not a promise that could have been given.

| Period | Marketplace | Ours, moved | Move |
|---|---|---|---|
| Tune | 24.4 days, 6.5% late | 24.3 days, 6.2% late | 1 day later |
| Decide | 24.8 days, 10.8% late | 24.6 days, 10.7% late | 6 days earlier |
| Final period | 22.0 days, 4.4% late | 20.2 days, 4.0% late | none |

Where it falls short:

- **The final-period gain is not proven.** The range includes 0. The ends move slightly with the order of weeks.
- **Balanced missed its target in 2017:** 7.1% late against 6%.
- **Promises are longer than with the first margin**, five to six days for Balanced in 2017 and early 2018
  and about three in the final period. In January to April 2018 it promised 30.6 days against the marketplace's 24.8,
  and was late for 5.3% of orders against 10.8%.
- **The margin was too careful in the final period:** 4.0% late against a target of 6% and 1.5% against 3%.
  Careful promised 26.1 days there against the marketplace's 22.0.
- **At the same late share the difference is small** in 2017 and early 2018.
- May to August 2018 was already looked at during planning. It is a final period, not an untouched test.

## 8. Monitoring

For each week: the share of placed orders not delivered within 14 days. Orders that never arrived count as late.
Normal is the average of the weeks from 2017-07-31 to 2017-10-23, which is 25.8%. An alert is 1.5 times that.

Alert weeks: 2017-11-20, 11-27, 12-04, 12-11, 12-18, 2018-01-29, 02-05, 02-12, 02-19, 02-26, 03-05, 03-12,
03-19 and 05-14.

Limits:

- A week can only be judged 14 days after it ends.
- The 1.5 rule was chosen after seeing this data.
- Weeks before 2017-07-31 are not judged. Of the 30 weeks from 2017-01-02 to then, 5 were also above the limit.

## 9. API, page, deployment

To run it, see [README.md](README.md#run-it).

| Route | Purpose |
|---|---|
| `POST /api/promise` | likely date, promise date, days, data levels used, model version |
| `GET /api/examples` | 12 real orders placed in the week from 2018-08-27, with what happened |
| `GET /api/report` | the backtest report |
| `GET /api/health` | data date and model version |

Input: `seller_id`, `customer_zip`, `weight_g`, `volume_cm3`, `price`, `freight`, `item_count`,
`pays_by_boleto`, `placed_at`, `safety`. Price, freight, weight and volume are totals for the order.

Limits:

- `placed_at` must be from 2018-08-27 to 2018-09-02, because the release knows nothing later.
- Price and freight from 0 to 100,000, item count from 1 to 50, a 5-digit postcode. Wrong input gets status 422.
  A body that cannot be read at all gets status 400.
- Numbers must be numbers: a text such as "12", or `true`, is refused and not guessed at.
- An unknown seller or postcode is answered from wider groups; `handling_level` and `travel_level` say which.
- No accounts and no rate limit.

Deployment: Vercel Hobby (free), FastAPI entry point in `pyproject.toml`, `public/` served by Vercel.

## 10. What broke and how it was fixed

| Symptom | Cause | Fix |
|---|---|---|
| Order counts and baseline errors did not match planning | DuckDB `least` and `greatest` skip NULL, so undelivered orders counted as delivered in 0 days | Real days are set only when there is a delivery date |
| A corrected event that moved to another month's file was lost for good | The new file loaded while the old file still held the event, so it was rejected as a repeat | All changed files drop their old rows first and load in one transaction |
| A failed file move left new tables next to an old model | The three release files were moved one by one | The old files are put back if any move fails |
| A week could read a handover date still in its future | For an order delivered before its handover, the query checked only the delivery date | Travel time now needs both dates to be before the week; a test holds it |
| A half-typed number on the page was answered as if blank | The browser reports an empty value for invalid number input | The page asks for a valid value and shows no answer |
| Promises were late far more often than their level said | The margin used only delivered orders, so slow orders still on the way were missing | An order still on the way counts as at least as late as it already is |
| A price of `true` was answered as a price of 1 | The API turned texts and booleans into numbers | Numbers and the boleto flag are strict |
| A valid copy of an event was lost when the first copy was corrected away | Its own file was unchanged, so it was skipped | Files with turned-away copies are reloaded with the changed ones |
| A missing price, a negative weight or a short postcode loaded without a word | The loader checked few columns | Each is rejected with its reason |
| Switching the safety setting while the first answer loaded showed the other setting's date | The page asked again only after an answer had arrived | It asks again after any request |
| For some postcodes the API promised another date than the backtest | The location file lacks them, so the API did not know their state | The release lists them with the state on their orders |

## 11. Limits and next steps

- One country, one marketplace. No retraining in production.
- Holidays, strikes and carrier capacity are not inputs.
- The gain in calm months is small; the simpler baseline may be good enough there.
- The margin still reacts with a delay to a sudden slowdown: an order has to be late before it raises it.
- The two margin levels were set before orders still on the way were counted, and were not re-tuned.
- Next: in the final period both settings were late less often than their target, so the margin could be
  smaller in calm months.

## 12. Interview guide

**1. Why a baseline first?**
It is easy to explain, and it shows what the model really adds.
Here the model ships only because it passed a rule fixed before the final period.

**2. How do you know there is no data leak?**
Every feature uses events dated before the week.
A test changes the future and shows the features do not move.

**3. Is the model worth it?**
It gains 0.459 days in the decide period, better in 18 of 18 weeks.
In the final period it gains 0.085 days with a range that includes 0, so that gain is not proven.

**4. Why not use the marketplace's promised date as an input?**
It is the thing being compared against.
Using it would copy the old system instead of testing a new one.

**5. How is the safety margin chosen?**
From how late recent orders were: enough days to cover 94 or 97 in 100.
Orders still on the way count too (Kaplan-Meier), or the slow ones would be missing.

**6. What happens if a file is loaded twice?**
Nothing: its fingerprint is already in `load_log`.
A copy under a new name is refused because its events are already loaded.

**7. Why score the trees in plain Python?**
The serverless host may lack the system library LightGBM needs.
A test and a release check show the scores are equal.

**8. How does the monitor avoid hiding slow orders?**
It judges every week at the same age, 14 days.
Waiting for deliveries would drop the slowest orders from recent weeks.

**9. Why no Spark, Airflow or database server?**
There are 98,666 orders and the whole run takes under 2 minutes on a laptop.
More tools would add parts to break without adding results.

**10. What would you change for real use?**
Read live events, refresh the release daily and watch late promises, not only open orders.
Test the dates on shoppers before trusting them.
