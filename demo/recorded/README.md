# Recorded Demo Traces

These JSON files power `FRIDAY_MODE=recorded` in `server/app.py`. They were copied from verified live runs only (no live model call was made when creating these files).

## Source run details
- **Run date:** 21 Dec 2026 (`2026-12-21T14:42:01Z` to `2026-12-21T14:42:32Z` UTC / ~20:12 IST).
- **Source record filename:** These four files were copied from individual per-question trace files of the 21 Dec 2026 live golden run, **not** from a golden run record (`golden_run_<timestamp>.json`), because no golden run record existed for that run (the run finished just before `golden_run_<timestamp>.json` output was added to `tests/run_golden.py`). Source trace filenames:
  - `sg_palya_to_bommasandra.json` ← `traces/20261221T144201Z_be1038da.json`
  - `Q1.json` ← `traces/20261221T144213Z_9ad3c472.json`
  - `Q4.json` ← `traces/20261221T144219Z_7b31666d.json`
  - `Q3.json` ← `traces/20261221T144226Z_8641fe88.json`
- **Model recorded in source traces:** `gpt-6-luna`.
- **Provider field:** Set manually to `"openai"` from the run settings (`FRIDAY_PROVIDER=openai`), with a `provider_note` explaining that the individual trace files did not record the provider.
- **Skipped case:** `sir_m_visvesvaraya_to_swami_vivekananda_road` (`OPEN`) was not included because it has no recorded route trace.
- **Note on fares:** `Q1`, `Q4`, and `Q3` carry `fare_status: "provisional_interchange_rule"` in `tests/golden.json` (open item: interchange fare counting awaiting BMRCL confirmation).

## Matching rule (`server/app.py`)
In `recorded` mode, `server/app.py` scans `demo/recorded/*.json`, normalises `question` (lowercase, collapse whitespace, strip trailing `?.!`), returns `final_answer` as `answer`, and returns the full JSON object as `trace`.
