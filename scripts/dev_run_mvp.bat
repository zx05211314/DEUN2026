@echo off
setlocal

set BOOK=%1
if "%BOOK%"=="" set BOOK=DEMO

set NOVEL=%2
if "%NOVEL%"=="" set NOVEL=novels\%BOOK%.txt

python -m scripts.clean_output --book-name %BOOK% --wipe-runs --wipe-legacy
python -m scripts.run_pipeline --preset mvp --book-name %BOOK% --novel-path %NOVEL%
streamlit run streamlit_app.py

endlocal
