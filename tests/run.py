#!/usr/bin/env python3
"""Run the offline tests in parallel: the same tests as `python3 -B -m unittest discover -s tests`.

Run from the repo root:  python3 -B tests/run.py

Most tests wait on a timer, so there are more workers than a small machine has cores. Each worker is a fresh process
that loads the tests itself: guard is active in it, and it has its own CTUNE_DATA.
"""
import io
import multiprocessing
import os
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool

sys.dont_write_bytecode = True
TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TESTS)
import guard  # noqa: E402,F401  (offline tests may not start podman, root helpers or stress tools)

WORKERS = 8
KINDS = ("failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses")
_tests = []   # in a worker: every test, in discovery order


def _flat(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from _flat(t)
        else:
            yield t


def _exit_with_parent():
    multiprocessing.parent_process().join()
    os._exit(1)


def _load():
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    os.environ["CTUNE_DATA"] = tempfile.mkdtemp(prefix="ctune-test-data-")
    _tests.extend(_flat(unittest.defaultTestLoader.discover(TESTS)))


def _ids():
    return [t.id() for t in _tests]


def _run(i, name):
    test = _tests[i]
    if test.id() != name:
        raise RuntimeError(f"the workers loaded different tests: {test.id()} is not {name}")
    out = io.StringIO()
    r = unittest.TextTestRunner(stream=out).run(unittest.TestSuite([test]))   # the suite runs setUpClass and setUpModule
    out.seek(0)
    out.truncate()
    r.printErrors()   # only the failures, without the summary of a one-test run
    return r.testsRun, r.wasSuccessful(), Counter({k: len(getattr(r, k)) for k in KINDS}), out.getvalue()


def main():
    t0 = time.monotonic()
    ran, ok, counts, lost = 0, True, Counter(), []
    with tempfile.TemporaryDirectory(prefix="ctune-tests-", ignore_cleanup_errors=True) as d:
        os.environ["TMPDIR"] = d   # for the workers
        with ProcessPoolExecutor(WORKERS, multiprocessing.get_context("spawn"), _load) as pool:
            names = [pool.submit(_ids) for _ in range(WORKERS)][0].result()   # one call each starts all workers
            futures = {pool.submit(_run, i, name): i for i, name in enumerate(names)}
            for f in as_completed(futures):
                try:
                    n, passed, c, text = f.result()
                except BrokenProcessPool:
                    lost.append(futures[f])
                    continue
                ran, ok, counts = ran + n, ok and passed, counts + c
                if not passed:
                    print(text.strip() + "\n", flush=True)
    if lost:   # tests start in order, so the one that killed its worker is among the first without a result
        print(f"A worker process died and {len(lost)} tests have no result. It was running one of:")
        print("".join(f"  {names[i]}\n" for i in sorted(lost)[:WORKERS]))
    ok = ok and ran == len(names) > 0
    detail = ", ".join(f"{k}={counts[k]}" for k in KINDS if counts[k])
    print(f"Ran {ran} of {len(names)} tests in {time.monotonic() - t0:.1f}s with {WORKERS} workers\n")
    print(("OK" if ok else "FAILED") + (f" ({detail})" if detail else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
