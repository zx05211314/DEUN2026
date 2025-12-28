# E2E Regression Matrix (Phase 1/2/3)

This suite runs CLI-only end-to-end checks to prevent regressions across default run handling, taxonomy, replay, compare, quality, and caching. UI checks are manual.

## Data prerequisites
- Small book: short input file (under ~5k lines).
- Large book: long input file (100k+ lines) to trigger sampling.

## Environment variables
- `E2E_BOOK_SMALL` (default: `book_small`)
- `E2E_SMALL_PATH` (default: `novels/book_small.txt`, falls back to `tests/fixtures/book_small.txt` or `novels/DEMO.txt` if missing)
- `E2E_BOOK_LARGE` (default: `book_large`)
- `E2E_LARGE_PATH` (default: `novels/book_large.txt`)
- `E2E_REQUIRE_LARGE` (set to `1` to fail instead of skipping if the large input is missing)
- `E2E_LOW_CONFIDENCE_THRESHOLD` (default: `0.5`)
- `E2E_LIMIT` (default: `50000`)
- `E2E_SAMPLE_MODE` (default: `stride`)
- `E2E_SEED` (default: `0`)
- `E2E_MAX_BYTES` (default: `50`)
- `E2E_FORCE_RUNS` (set to `1` to always generate new runs instead of reusing existing ones)

## Tests and coverage
- T1 Normal Run: `tests/e2e/test_e2e_normal.py::test_t1_normal_run`
- T2 DATA taxonomy + fallback: `tests/e2e/test_e2e_errors.py::test_t2_data_error`
- T3 SYSTEM taxonomy: `tests/e2e/test_e2e_errors.py::test_t3_system_error`
- T4 SCHEMA taxonomy: `tests/e2e/test_e2e_errors.py::test_t4_schema_error`
- T5 Replay + input hash gate: `tests/e2e/test_e2e_normal.py::test_t5_replay`
- T6 Compare cache + sampling: `tests/e2e/test_e2e_compare.py::test_t6_compare_cache_and_sampling`
- T7 Quality per-run + all-runs cache: `tests/e2e/test_e2e_quality.py::test_t7_quality_cache`

Taxonomy expectations use the new enum (`SYSTEM`, `DATA`, `SCHEMA`); legacy values ending in `_ERROR` are normalized in the tests.

## Running locally
```bash
python -m unittest tests.e2e.test_e2e_normal
python -m unittest tests.e2e.test_e2e_errors
python -m unittest tests.e2e.test_e2e_compare
python -m unittest tests.e2e.test_e2e_quality
```

## Minimal CI set (fast)
Recommended subset:
- T1, T2, T4, T6

You can shrink sampling limits for CI via `E2E_LIMIT=5000`.

## Manual UI spot checks
- Metadata/banner should show default/fallback with warnings when expected.
- Compare page should show SAMPLED tag and cache metadata.
- Quality page should show cache hit/miss and sampling summary.
