"""Small stdlib-only load test. Run inside the api container so it needs no installs:

    docker compose run --rm -T -v "$PWD/scripts:/scripts:ro" --entrypoint python api \
        /scripts/load_test.py http://api:8000/readyz 20 400

Arguments: url, concurrency, total requests. Prints throughput, error count and latency
percentiles, and exits non-zero if p95 exceeds the budget (default 300 ms, override with
LOAD_P95_BUDGET_MS) or any request fails.
"""

from __future__ import annotations

import os
import statistics
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def one(url: str) -> tuple[float, bool, str]:
    start = time.perf_counter()
    detail = "200"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - test URL we control
            ok = resp.status == 200
            detail = str(resp.status)
            resp.read()
    except Exception as exc:
        ok = False
        detail = getattr(exc, "code", type(exc).__name__)
        detail = str(detail)
    return (time.perf_counter() - start) * 1000, ok, detail


def main() -> int:
    url = sys.argv[1]
    concurrency = int(sys.argv[2])
    total = int(sys.argv[3])
    budget = float(os.environ.get("LOAD_P95_BUDGET_MS", "300"))
    one(url)  # warm up
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(lambda _: one(url), range(total)))
    elapsed = time.perf_counter() - started
    latencies = sorted(r[0] for r in results)
    errors = sum(1 for r in results if not r[1])
    q = statistics.quantiles(latencies, n=100)
    print(f"requests={total} concurrency={concurrency} elapsed={elapsed:.2f}s")
    failures = sorted({r[2] for r in results if not r[1]})
    print(f"throughput={total / elapsed:.1f} req/s errors={errors} {failures if failures else ''}")
    print(f"p50={q[49]:.1f}ms p95={q[94]:.1f}ms p99={q[98]:.1f}ms max={latencies[-1]:.1f}ms")
    ok = errors == 0 and q[94] <= budget
    print("PASS" if ok else f"FAIL (budget p95 {budget:.0f}ms, errors {errors})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
