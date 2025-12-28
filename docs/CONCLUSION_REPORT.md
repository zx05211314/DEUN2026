# CONCLUSION REPORT

## Architecture Summary
- Streamlit UI reads outputs under `output/<book>/`, with run-aware resolution via `app/utils/resolver.py`.
- Pipeline stages live in `scripts/run_pipeline.py`, writing artifacts to `output/<book>/_runs/<run_id>/artifacts/` plus per-run `metadata.json` and root `metadata_summary.json`.
- Output contract (`app/utils/output_contract.py`) drives required/optional artifact lists for validation and manifests.
- Jobs dashboard reads run/job manifests from `.jobs/deun_jobs.sqlite` and `output/<book>/_runs/<run_id>/`.

## Key Issues Found
### P1
- UI validation blocked on optional artifacts because warnings were treated as hard failures.
- Clearing outputs left legacy root-level JSON files, causing resolver to show stale data.
- `load_outputs()` and `validate_outputs()` could select different runs when given run-path inputs.

### P2
- Skip-flag lists were duplicated across UI and pipeline, risking drift.
- Output contract listed `debug_report.json` but no pipeline stage produced it.

## Changes Made (and Why)
- Added ASCII Streamlit entrypoint `streamlit_app.py` and updated README to avoid Unicode filename issues on Windows.
- Centralized skip flags in `app/utils/pipeline_flags.py` and reused in pipeline + UI launchers for consistency.
- Improved resolver/validation alignment: explicit run selection, legacy-required handling, and file-path edge cases.
- Added `--wipe-legacy` to `scripts/clean_output.py` and used it in UI clears to avoid stale legacy artifacts.
- Adjusted UI validation gating to block only on required/invalid artifacts.
- Added `scripts/smoke_check_ui_contract.py` to check contract vs stages and resolver behavior.
- Added `--preset mvp` support, latest-run selection via `latest_run_id.txt`, and a one-click MVP UI run.
- Added `scripts/smoke_check_all.py` and `scripts/dev_run_mvp.bat` for repeatable MVP loops.
- Removed `debug_report.json` from the output contract (no producer).

## MVP Run Commands
```bash
pip install -r requirements.txt
streamlit run streamlit_app.py
```
CLI preset:
```bash
python -m scripts.run_pipeline --preset mvp --book-name=DEMO --novel-path=novels/DEMO.txt
```

## Output Verification
- Validate artifacts:
  - `python -m scripts.validate_output_dir output/<book>`
  - `python scripts/smoke_check_all.py`
  - `python scripts/smoke_check_ui_contract.py`
- Manifest checks:
  - `output/<book>/_runs/<run_id>/manifest.json`
  - `output/<book>/_runs/<run_id>/run_manifest.json`
  - `output/<book>/_runs/<run_id>/metadata.json`
  - `output/<book>/metadata_summary.json`
