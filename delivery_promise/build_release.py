"""Write the three small JSON files the API reads, only when every release check passes.

promise_tables.json
  data_as_of        "2018-08-27"
  sellers           {seller_id: [state, lat|null, lng|null, order_count, usual_days|null]}   every seller
  seller_states     {state: [order_count, usual_days|null]}
  routes            {"SP>RJ": [order_count, usual_days|null]}          seller state > customer state
  customer_states   {state: [order_count, usual_days|null]}
  country           {"handling": [order_count, days], "travel": [order_count, days]}
  places            {zip: [state, lat, lng]}
  margins           {"country": {"balanced": int, "careful": int}, "states": {state: {same keys}}}
  examples          [{order_id, seller_id, customer_zip, weight_g|null, volume_cm3|null, price, freight,
                      item_count, pays_by_boleto, placed_at "2018-08-27T14:00:00", marketplace_promise_days,
                      real_days|null}]
delay_model.json
  {model_version, features: [names], trees: [...]}                     trees [] = baseline only
backtest_report.json
  data_as_of
  counts            the keys of load_event_warehouse.warehouse_counts
  decision          {period, required_gain_days, gain_days, gain_range [low, high], weeks_better, weeks,
                     ship "lightgbm" | "baseline"}
  periods           {tune|decide|final: {from, to, orders, baseline_error, model_error, gain_days, gain_range,
                     weeks_better, weeks, marketplace|balanced|careful: {promise_days, late_share}}}
  weeks             [{week "2017-07-03", orders, baseline_error, model_error, open_share, alert}]
  monitor           see monitor_deliveries.monitor_deliveries
Shares are fractions (0.065), errors are days.
"""

from pathlib import Path

import duckdb

from delivery_promise.settings import RELEASE_DIR


class ReleaseCheckError(RuntimeError):
    """A release check failed. The old release stays in place."""


def build_release(
    connection: duckdb.DuckDBPyConnection, backtest: dict, monitor: dict, booster, release_dir: Path = RELEASE_DIR
) -> dict[str, int]:
    """Check, then replace the release files. Returns the size of each file in bytes."""
    raise NotImplementedError
