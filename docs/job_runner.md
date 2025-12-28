# Job Runner (D4)

The job runner schedules pipeline executions via a SQLite queue and emits pipeline
events directly from control flow (no log parsing). Each job runs in its own subprocess
and writes a per-job log file.

## Path contract
- DB: `.jobs/deun_jobs.sqlite`
- Per-job log: `output/<book>/.work/logs/job_<job_id>.log`
- Manifest: `output/<book>/manifest.json`

All paths above are used consistently by the CLI (enqueue/show/tail-events/tail-log)
and validated by smoke tests.

## Defaults
- lease_seconds: 600
- timeout_sec: 7200
- mutex_delay_sec (same-book bump): 60
- retry_backoff_base_sec: 60
- retry_backoff_factor: 2
- retry_backoff_max_sec: 1800
- idle_sleep_backoff: 1 -> 2 -> 4 -> 5 (max)

## Job status
- queued
- running
- succeeded
- failed
- canceled

## Event stream (job_events)
Core events:
- job_enqueued
- job_claimed
- job_mutex_blocked (same-book mutex; includes bumped next_run_at)
- pipeline_start
- stage_start
- stage_done (includes cache_hit/cache_reason)
- stage_fail
- pipeline_exit (includes return_code)
- job_succeeded
- job_retry_scheduled
- job_failed

Timeout/cancel events:
- job_timeout
- job_kill_requested
- job_killed
- job_cancel_requested
- job_canceled

Optional error signal:
- pipeline_error (emitted on uncaught exception in the child process)

### Event payload minimums
- pipeline_exit: `{ "return_code": int }`
- stage_done: `{ "stage_id": str, "cache_hit": bool, "cache_reason": str }`
- job_mutex_blocked: `{ "book_name": str, "bumped_next_run_at": int }`
- job_retry_scheduled: `{ "attempts": int, "next_run_at": int, "delay_sec": int }`
- job_timeout: `{ "timeout_sec": int, "elapsed_sec": int }`

## CLI quickstart
Initialize DB:
```
python -m scripts.job_runner init-db
```

Enqueue:
```
python -m scripts.job_runner enqueue --book-name=<BOOK> --novel-path="<PATH>" --resume --prompt-version v2
```

Run one scheduling tick:
```
python -m scripts.job_runner worker --once --max-workers 1
```

Tail events:
```
python -m scripts.job_runner tail-events <job_id> --n 200
```

Tail log:
```
python -m scripts.job_runner tail-log <job_id> --book-name <BOOK> --n 200
```

Validate outputs:
```
python -m scripts.validate_output_dir output/<book>
```

Output semantics:
- `ok: true` means validation passed
- `stats.missing_required` lists missing required files (non-empty implies fail)

Cancel:
```
python -m scripts.job_runner cancel <job_id>
```

## Same-book mutex
Only one job per book_name may be running at a time. If a queued job is blocked by a
running job of the same book, it will emit job_mutex_blocked and bump next_run_at by
mutex_delay_sec (default 60s).

## Retry / backoff
On non-zero pipeline exit:
- if attempts < max_attempts: job is re-queued with exponential backoff
- else: job becomes failed

Backoff (defaults):
```
delay = min(retry_backoff_max_sec, retry_backoff_base_sec * 2^(attempts-1))
```

## Timeout watchdog
If a running job exceeds timeout_sec (default 7200s):
- job_timeout is emitted
- graceful cancel is requested
- if not stopped within grace period, the child process is terminated (job_kill_requested -> job_killed)
- job is retried (or failed if max_attempts reached)

## Release gate: what must be true before shipping
- `python -m scripts.validate_output_dir output/<book>` returns `ok: true`
- `output/` root has no JSON files (only `output/<book>/...`)
- job_events include: job_claimed, pipeline_start, stage_done, pipeline_exit, job_succeeded
- worker_events capture idle backoff (optional)

## Verification checklist
The following scenarios were validated:

1) M1 same-book mutex:
- only one running job for the same book_name

2) SL3 mutex bump:
- blocked job emits job_mutex_blocked
- next_run_at is bumped by 60s

3) T3 timeout kill:
- job_timeout -> job_kill_requested -> job_killed
- job_retry_scheduled emitted (when attempts remain)

4) Retry/backoff:
- attempts increment
- delay increases (observed: +60s, +120s)
- job becomes failed after max_attempts

## Worker idle visibility
Idle backoff is recorded in `worker_events` (table in `.jobs/deun_jobs.sqlite`).
Use:
```
python -m scripts.job_runner tail-worker --worker-id worker-123 --n 200 --follow
```
