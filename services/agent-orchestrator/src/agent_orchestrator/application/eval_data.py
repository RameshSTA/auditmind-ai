"""Where the fixed evaluation sets live on disk.

``tests/eval/*.json`` sits next to the source in a checkout, but once the service is pip-installed
into the image, ``Path(__file__).parents[3]`` points at the interpreter's ``lib`` directory, not
the service root, so a path derived only from ``__file__`` finds nothing (the standing-cases
endpoint returned HTTP 500 for this reason). The image copies ``tests/eval`` into the working
directory, so the working directory is checked as well.
"""

from pathlib import Path


def eval_data_path(filename: str) -> Path:
    """First existing location of an evaluation data file; the checkout path if none exists."""
    candidates = (
        Path(__file__).resolve().parents[3] / "tests" / "eval" / filename,
        Path.cwd() / "tests" / "eval" / filename,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]
