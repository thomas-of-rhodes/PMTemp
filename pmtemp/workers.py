"""Runs heavy file work (indexing, reading history, making zips) in separate processes.

Python runs only one thread at a time, and reading the ADC takes dozens of tiny system
calls per sample, each of which can lose its turn. One busy thread is enough to wreck
the sample rate, so nothing that chews through a CSV may run in the main process.
"""
import multiprocessing
import os
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

_lock = threading.Lock()
_pool = None


def _be_nice():
    if hasattr(os, "nice"):
        os.nice(10)


def run(fn, *args):
    """fn(*args) in a worker process; waits for the result. fn must be a module-level function."""
    global _pool
    for last_try in (False, True):
        with _lock:
            if _pool is None:
                # spawn, not fork: forking a program with running threads can lock up
                _pool = ProcessPoolExecutor(2, multiprocessing.get_context("spawn"), _be_nice)
            pool = _pool
        try:
            return pool.submit(fn, *args).result()
        except BrokenProcessPool:  # a worker was killed, e.g. out of memory: start afresh
            with _lock:
                if _pool is pool:
                    _pool = None
            if last_try:
                raise RuntimeError("The file reader stopped unexpectedly")
