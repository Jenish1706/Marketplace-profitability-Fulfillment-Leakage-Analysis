# Working rules: Delivery Promise Engine

Read by Claude Code, Codex and Antigravity. These rules hold for the whole build and for later edits.
The full plan is in `BUILD_PROMPT_DELIVERY_PROMISE.md`. Progress is in `PROJECT_REPORT.md`, section 1.

## 1. What we are building
A small system that tells a shopper when an order will arrive, and notices when its own promise stops being reliable.
One data pipeline, one model, one API, one page. Nothing else.

## 2. Hard limits
- Python files: at most 15 in total, tests included. SQL files: 1. HTML files: 1.
- Markdown files: exactly 3 tracked (`README.md`, `PROJECT_REPORT.md`, `AGENTS.md`).
- No code file over 300 lines (`PROJECT_REPORT.md` may have 400). No function over 50 lines.
- No notebooks, no experiment folders, no `utils.py`, no `v2` files, no commented-out code.
- Do not save failed experiments, trial outputs, logs or old versions. Keep only the final way. One line in `PROJECT_REPORT.md` says what was tried and why it was dropped.
- No new folder and no new file outside the plan's folder list. Temporary files go to the system temp folder and are deleted.
- Add a dependency only if the plan lists it.
- Names say what the file does: `load_event_warehouse.py`, not `loader.py`.

## 3. Save tokens
1. Start of a session: read this file, section 1 of `PROJECT_REPORT.md`, and the plan sections for the part you are building.
2. Search first, then read only the lines you need. Never re-read a file you just wrote.
3. Never print data files, CSV rows, model files or lock files. Print counts and short summaries.
4. Keep command output under 40 lines: use `pytest -q --tb=short -x` and `| tail -20`.
5. Run the one test you are working on. Run the full suite only when a part is finished.
6. Edit the changed lines. Do not rewrite whole files.
7. Do not repeat the plan, your thinking or finished work in messages. Report result, number, next step.
8. Do not research anything the plan marks as settled.
9. Use a cheaper model for boilerplate and tests, the strongest one for weekly features, reviews and bug hunts.

## 4. Work loop (for every part)
```
BUILD -> CHECK -> REVIEW -> FIX -> CHECK -> RECORD -> COMMIT
```
- CHECK means running the part's exact check. A claim without command output does not count.
- REVIEW is done by a fresh reviewer that did not write the code (template in the plan, section 10).
- Reproduce a finding before fixing it. Drop findings you cannot reproduce.
- Commit messages are plain sentences, for example `Load event files without duplicates`. Do not copy the letter and number codes used in old commits.
- At most 3 rounds per part. Same failure twice: change the approach. Three times: write "stuck" with the exact error and go on with work that does not depend on it.
- Never pass a check by changing the expected number, weakening a test, or catching and hiding an error.

## 5. Parallel work
- The main agent plans, merges, runs the checks and commits. Helpers build.
- At most 3 helpers at once. Each file has one owner at a time (table in the plan).
- Shared names and function signatures are fixed before helpers start. Changing one is the main agent's job.
- Helpers do not commit, install packages or edit Markdown. They reply in 10 lines or fewer.
- Do not use separate Git worktrees for helpers: they can start from the default branch and miss this rebuild.
- If your tool has no helpers, build the parts one after another, following "Needs first".

## 6. Code rules
- Python 3.12. Type hints on public functions. One short docstring that says why, not what.
- Push heavy data work into one set-based DuckDB query, not Python loops over rows.
- DuckDB 2.0: a result read with `fetchone()` stays open and blocks the next statement. Use `fetchall()` or `.df()`.
- DuckDB: give every `read_csv(...)` in a join its own alias.
- Dates that pass through pandas come back as timestamps. Cast them to `DATE` when you write them back.
- One function does one job. If two files need the same code, it lives in the file that owns the topic.
- Fail loudly with a clear message. Catch only errors you can handle.
- Settings live in `settings.py`. No magic numbers elsewhere.
- Format and lint: `uv run ruff format . && uv run ruff check .`

## 7. Data rules that must never break
- A prediction for week W may use only events dated before W.
- Final order status, reviews, `shipping_limit_date` and this order's own later events are never inputs.
- The marketplace's promised date is only for comparison, never an input.
- Postcodes are text. 24% of customer postcodes start with 0.
- Loading the same file twice changes nothing.

## 8. Honesty rules
- Every number in Markdown or on the page comes from `release/backtest_report.json`.
- Report bad results too. Never write "real users", "revenue" or "savings".
- May to August 2018 was already looked at during planning. Call it the "final period", not an "untouched test".

## 9. Ask the user first
Deleting anything Git does not track, pushing, the first Vercel deployment (it is public), logging in, and anything that costs money.
Never read, print or commit secrets.
