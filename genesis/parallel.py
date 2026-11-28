"""Concurrent LLM calls with all sqlite work on the calling (main) thread.

    run_calls(llm, jobs, handle, workers=None)

- `jobs` is an iterable of (item, fn). It is consumed lazily ON THE MAIN THREAD, so a
  generator may read/write the database while preparing inputs (e.g. mark rule- or
  keyword-filtered rows) and yield only the rows that need a model call.
- `fn()` runs in a worker thread and must do nothing but the LLM call (llm.call_json),
  whose llm_calls log rows are buffered by `llm.buffer_logs(True)` and written here with
  `llm.flush_logs()`.
- `handle(item, result, error)` runs on the main thread in SUBMISSION order (results are
  deterministic regardless of which call finishes first). `error` is a non-fatal
  LLMError (result None) or None.
- A fatal LLMError (auth/credits) or any unexpected exception stops new submissions; the
  calls already in flight finish and their (non-fatal) results are handled and saved,
  then the first fatal error is re-raised.

Workers: env GENESIS_LLM_WORKERS (default 8). workers=1 runs everything inline.
"""
import collections
import os
from concurrent.futures import ThreadPoolExecutor

from .llm import LLMError

DEFAULT_WORKERS = 8


def worker_count(default=DEFAULT_WORKERS):
    try:
        n = int(os.getenv("GENESIS_LLM_WORKERS", "").strip() or default)
    except ValueError:
        n = default
    return max(1, n)


def run_calls(llm, jobs, handle, workers=None):
    workers = worker_count() if workers is None else max(1, int(workers))
    if workers == 1:
        for item, fn in jobs:
            try:
                result = fn()
            except LLMError as e:
                if e.fatal:
                    raise
                handle(item, None, e)
                continue
            handle(item, result, None)
        return

    llm.buffer_logs(True)
    stop = None
    try:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="genesis-llm") as ex:
            it = iter(jobs)
            inflight = collections.deque()
            exhausted = False

            def fill():
                nonlocal exhausted
                while stop is None and not exhausted and len(inflight) < workers * 2:
                    nxt = next(it, None)
                    if nxt is None:
                        exhausted = True
                        break
                    item, fn = nxt
                    inflight.append((item, ex.submit(fn)))

            fill()
            while inflight:
                item, fut = inflight.popleft()
                try:
                    result, error = fut.result(), None
                except LLMError as e:
                    result, error = None, e
                except BaseException as e:  # e.g. an assertion inside a test responder
                    result, error = None, e
                llm.flush_logs()
                if error is not None and (not isinstance(error, LLMError) or error.fatal):
                    stop = stop or error
                else:
                    handle(item, result, error)
                fill()
    finally:
        llm.buffer_logs(False)   # flushes anything left
    if stop is not None:
        raise stop
