"""The DPR being reviewed: document paths from config/project.yaml (or the file named by DPR_PROJECT).

Every reader takes its input paths from here, so reviewing another DPR means writing another project file,
not editing code.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def project() -> dict:
    path = ROOT / os.environ.get("DPR_PROJECT", "config/project.yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def path(code: str) -> Path:
    """Absolute path of a document by its code (schA, rfDWG, costXL, ...)."""
    return ROOT / project()["documents"][code][0]


def paths(*codes: str) -> dict[str, Path]:
    return {c: path(c) for c in codes if c in project()["documents"]}


def documents() -> list[dict]:
    """Every configured document with whether it exists and its size (for the intake view)."""
    out = []
    for code, (rel, what) in project()["documents"].items():
        p = ROOT / rel
        out.append({"code": code, "name": what, "file": Path(rel).name, "exists": p.exists(),
                    "size_mb": round(p.stat().st_size / 1e6, 1) if p.exists() else None})
    return out
