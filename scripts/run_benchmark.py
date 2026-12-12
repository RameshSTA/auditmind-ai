"""Runs the rule-engine benchmark and writes docs/engineering/RULE_BENCHMARK.md.

python scripts/run_benchmark.py            # default seed
python scripts/run_benchmark.py 42         # another seed
"""

from __future__ import annotations

import sys
from pathlib import Path

from auditmind_api.risk.application.benchmark import (
    generate_benchmark,
    render_markdown,
    run_benchmark,
)

DEFAULT_SEED = 20261210


def main() -> None:
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SEED
    bench = generate_benchmark(seed=seed)
    result = run_benchmark(bench)
    text = render_markdown(result, seed=seed, n_transactions=len(bench.transactions))
    out = Path(__file__).resolve().parents[1] / "docs" / "engineering" / "RULE_BENCHMARK.md"
    out.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
