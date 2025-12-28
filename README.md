# DEUN – Semantic Novel Explorer

Streamlit UI and offline pipeline for extracting and visualizing semantic relations, interactions, timelines, and graphs from novel text.

## Quickstart (local)
1. Python 3.10+  
2. Install deps: `pip install -r requirements.txt`  
3. Run UI: `streamlit run streamlit_app.py`  
   - Place novel text under `novels/<book>.txt` or upload from the sidebar.
   - Outputs are written to `output/<book>/`.
   - Use the `Run MVP` button for a one-click preset run.

## Pipeline CLI (stage-based)
List stages:
```bash
python -m scripts.run_pipeline --list-stages
```
Run full pipeline:
```bash
python -m scripts.run_pipeline \
  --book-name=DEMO \
  --novel-path=novels/DEMO.txt \
  --limit-chapters=100 \
  --limit-sentences=10000
```
MVP preset:
```bash
python -m scripts.run_pipeline --preset mvp --book-name=DEMO --novel-path=novels/DEMO.txt
```
Progress smoke:
```bash
python -m scripts.run_pipeline --preset mvp --book-name=DEMO --run-id=manual_progress_test
```
Partial or resume:
```bash
# only inference->timeline
python -m scripts.run_pipeline --from-stage 40_inference --to-stage 60_timeline --book-name=DEMO --novel-path=novels/DEMO.txt
# resume existing run
python -m scripts.run_pipeline --book-name=DEMO --novel-path=novels/DEMO.txt --resume
```
All intermediates and final artifacts stay under `output/<book>/` with per-stage `.work/` markers and `manifest.json`.

## Docker
Build: `docker build -t deun .`  
Run: `docker run --rm -p 8501:8501 -v "$PWD:/app" deun`

## API (optional)
Serve an existing output directory via FastAPI:
```bash
uvicorn api.server:app --reload --host 0.0.0.0 --port 8000
```

## Tests / Self-checks
- `python -m compileall .`
- `python scripts/smoke_check_all.py`
- `python scripts/smoke_check_ui_contract.py`
- `python scripts/selfcheck_interaction.py`
- `python scripts/selfcheck_causality.py`

## Dev Workflow
- `scripts/dev_run_mvp.bat` (Windows): clean, run MVP, launch Streamlit.
