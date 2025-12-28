Stage-based Pipeline & Manifest Contract (D1 + D2)
Scope

本文件定義 DEUN 小說語意圖譜系統的：

Stage-based pipeline 行為規格

每個 stage 的 input/output contract

.work/<stage>/.done 的語意

manifest.json 作為 UI / Validator / API 的唯一事實來源（Single Source of Truth）

1. Pipeline Core Principles
1.1 Path Isolation（硬規格）

最終輸出：output/<book_name>/

中介 / 暫存：output/<book_name>/.work/<stage_id>/

禁止事項：

任一 stage 寫入 output/*.json（root-level shared files），metadata_summary.json 例外

任一 stage 讀取其他 book 的 .work 或輸出

1.2 Deterministic & Resumable

每個 stage 完成後必須產生 .done

--resume 只會跳過「已完成且輸出存在」的 stage

Stage 必須是 idempotent（同樣 input → 同樣 output）

2. Stage Execution Model (D1)
2.1 Stage 定義（抽象介面）

每個 stage 必須定義以下資訊（不論寫在 code 或文件）：

欄位	說明
id	唯一 stage ID（例：40_inference）
description	人類可讀描述
inputs	依賴檔案（相對於 output/<book>/ 或 .work/）
outputs	產出檔案
optional_outputs	若存在則使用，不存在不視為錯誤
on_missing_input	fail / skip / warn
2.2 Canonical Stage Table
Stage ID	Description	Inputs	Outputs	Optional	Missing Input
00_ingest	Parse novel text	novels/<book>.txt	.work/00_ingest/chapters.json	–	fail
10_items	Extract entities	chapters	items.json	–	fail
20_relations	Base relations	items	relations.json	–	fail
30_context	Context enrich	relations + chapters	relations_with_context.json	–	fail
40_inference	Infer relations	relations_with_context	inferred_relations.json	–	fail
50_semantic	Semantic classify	inferred_relations	semantic_relations.json	–	fail
60_timeline	Build timeline	semantic_relations + .work/00_ingest/chapters.json	timeline_base.json	–	fail
65_speaker	Speaker perspective	timeline_base + semantic_relations	timeline_speaker.json	–	warn
66_timeline_merge	Timeline merge	timeline_base (+ timeline_speaker)	timeline.json	–	fail
70_mission_timeline	Mission view	semantic_relations	mission_timeline.json	✓	skip
75_character_relations	Char graph	novels/<book>.txt	character_relations.json	✓	skip
80_graphs	Graph exports	relations / semantic	graph.json, semantic_graph.json	✓	skip
90_metadata	Run metadata	–	_runs/<run_id>/metadata.json	–	fail
99_manifest	Final manifest	all outputs	_runs/<run_id>/manifest.json	–	fail
3. CLI Semantics & Precedence
3.1 Supported Flags

--list-stages

--stages "10_items,20_relations"

--from-stage 40_inference

--to-stage 80_graphs

--resume

3.2 Precedence Rules（必須寫死並文件化）

若指定 --stages → 只跑指定 stages（忽略 from/to）

否則若指定 --from-stage / --to-stage → 跑閉區間

否則 → 跑完整 pipeline

--resume 只影響「將被執行的 stage 集合」

4. .done File Contract
4.1 Purpose

.done 用於：

Resume 判斷

Debug / Trace

未來 cache / hash-based skip

4.2 Schema（JSON，非空檔）
{
  "stage_id": "40_inference",
  "status": "done",
  "started_at": "2025-12-20T21:10:00+08:00",
  "finished_at": "2025-12-20T21:11:30+08:00",
  "inputs": {
    "relations_with_context.json": "sha256:..."
  },
  "outputs": {
    "inferred_relations.json": "sha256:..."
  },
  "warnings": [],
  "notes": []
}

4.3 Resume Rule

Stage 可被視為「可跳過」需同時滿足：

.done 存在

status == "done"

outputs 中列出的檔案實際存在

5. Manifest Contract (D2)
5.1 Role

manifest.json 是：

UI 顯示能力的依據

Validator 判斷缺檔/可選的依據

API 列出可用成果的依據

5.2 Manifest 是「事實紀錄」，不是推論

不應假設未跑 stage 的輸出「應該存在」

只記錄：已完成什麼、實際存在什麼

5.3 Schema（推薦）
{
  "schema_version": "1.0",
  "book_name": "ExampleBook",
  "pipeline_version": "git:abcdef",
  "started_at": "...",
  "finished_at": "...",
  "stages": [
    {
      "id": "40_inference",
      "status": "done",
      "outputs": ["inferred_relations.json"]
    }
  ],
  "files": {
    "items.json": { "bytes": 1234, "sha256": "...", "mtime": 1734700000 }
  },
  "optional_features": {
    "graphs": true,
    "mission_timeline": false,
    "speaker_summary": false
  },
  "warnings": []
}

5.4 Files Rule

files 只列 output/<book>/ 直屬檔案

.work/ 一律排除

5.5 Metadata Summary & Per-run Metadata

metadata_summary.json（book-level）：

只做 run index（latest_run_id / runs list），不保存 per-run artifacts 統計。

_runs/<run_id>/metadata.json（per-run）：

由 run_manifest + filesystem 推導產生，供 UI 顯示用。

required/missing 仍以 run_manifest + contract 為準，metadata 不能當事實來源。

6. Validator / UI Integration Rules
6.1 Validator

不再硬編碼 REQUIRED_FILES

判斷邏輯：

若 manifest 存在 → 以 manifest 為準

graph / mission / speaker 類皆為 optional

6.2 UI

UI 功能顯示以 manifest.optional_features 決定

缺 optional 檔只顯示 warning，不 crash

7. Acceptance Checklist（人工驗收）

 跑兩本書後，output/<book>/ 根目錄只有 metadata_summary.json

 --resume 會跳過已完成 stage

 --from-stage 不會觸發 earlier stage

 manifest.json 可被 UI 與 validator 使用

 graph 缺失不造成 validation fail

結語（設計定位）

完成本文件後：

D1（Stage 化）與 D2（Manifest）即視為 設計完成

後續 D3（cache）、D4（job runner）、D5（API service）都能在不破壞 contract 下擴充

Implementation Notes (current code)
- 00_ingest writes `.work/00_ingest/chapters.json`
- 20_relations reads `items.json` + `.work/00_ingest/chapters.json`
- 65_speaker annotates `timeline_base.json` into `timeline_speaker.json`
- 66_timeline_merge merges base + speaker into `timeline.json`
- 70_mission_timeline reads `semantic_relations.json`
- 75_character_relations reads `novels/<book>.txt`

D3 Addendum (Strict Cache)

D3-R1 Version Fingerprint (Strict Mode Enabled)
- version_fingerprint must include: pipeline_version (git commit), python_version, dependency_snapshot
- dependency_snapshot must be deterministic (sorted keys), with missing deps marked as "missing" or null
- minimum deps: torch, transformers, jieba, spacy, LAC, sentencepiece, tokenizers
- acceptance: any change in python or deps must change version_fingerprint and force cache miss

D3 Prompt Version (for inference-class stages)
- stages: 40_inference, 50_semantic, 75_character_rel
- prompt_version source of truth: flags["prompt_version"], default "none"
- acceptance: changing prompt_version alone must cause cache miss for those stages only

D3 Normalization Version
- normalization_version is a fixed constant in `app/utils/normalize.py`
- any change in normalization rules must bump the version
- acceptance: changing normalization_version forces cache miss for dependent stages

D3-R3 Metadata Inputs Must Be Acyclic
- 90_metadata inputs must exclude metadata.json and manifest.json
- manifest is always refreshed and must not be part of metadata inputs

## D4 Integration: Pipeline hooks

The pipeline exposes optional callbacks used by the job runner:

- event_callback(event: dict): emits pipeline_start/pipeline_exit and stage_start/stage_done/stage_fail.
- cancel_callback() -> bool: checked at stage boundaries for graceful cancellation.

These hooks do not change inference/counting logic; they only report control-flow events
and allow cooperative cancellation.
