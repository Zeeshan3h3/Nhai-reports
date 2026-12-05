"""Cache a slow document reader's result on disk, tied to the exact source files it read.

    @cached("pavement_design", lambda: [REPORTS["pavRPT"]])
    def pavement_design() -> dict: ...

The cache file name carries a signature of every source (path, size, modification time), so a revised document or
another project's DPR is read afresh. Results must be JSON-serialisable; each call returns a fresh copy, so callers
may modify what they get.
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "out" / "cache"


def _signature(sources: list[Path]) -> str:
    parts = []
    for p in sources:
        p = Path(p)
        st = p.stat() if p.exists() else None
        parts.append(f"{p.resolve()}|{st.st_size if st else 0}|{st.st_mtime_ns if st else 0}")
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()[:10]


def cached(name: str, sources):
    """Decorator for a no-argument reader; `sources` is a callable returning the files it reads."""
    def wrap(fn):
        memo: dict[str, object] = {}

        @functools.wraps(fn)
        def inner():
            sig = _signature(sources())
            if sig not in memo:
                path = CACHE / f"{name}_{sig}.json"
                if path.exists():
                    memo[sig] = json.loads(path.read_text(encoding="utf-8"))
                else:
                    value = fn()
                    CACHE.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
                    memo[sig] = json.loads(json.dumps(value))  # same shape as a cache hit (tuples become lists)
            return copy.deepcopy(memo[sig])
        return inner
    return wrap
