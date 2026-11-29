"""Thread pool whose workers keep Streamlit's script context, so they can use st.cache_data and st.session_state."""

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx


def run_parallel(fn, items, max_workers):
    """Yield (item, fn(item)) as each call finishes; a call that raised yields its exception as the result.

    If the script is interrupted (a Streamlit rerun), running calls finish in the background and their
    cached results are reused by the next run."""
    ctx = get_script_run_ctx()
    pool = ThreadPoolExecutor(max_workers=max_workers,
                              initializer=lambda: ctx and add_script_run_ctx(threading.current_thread(), ctx))
    try:
        futures = {pool.submit(fn, item): item for item in items}
        for future in as_completed(futures):
            try:
                yield futures[future], future.result()
            except Exception as exc:
                yield futures[future], exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
