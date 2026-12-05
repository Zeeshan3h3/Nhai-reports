"""Stage E: read the alignment KMZ (Google Earth export of the design centre line from Civil 3D).

The KMZ's AutoCAD layers, told apart by colour and shape:
  station ticks   564 short (3 m) lines across the centre line, one per 100 m station
  station labels  564 points named "116+700" ...; placed beside the line (about 35 m off), so only their
                  names are used: each label is given to its nearest tick
  arcs            green polylines, one per circular curve
  tangents        cyan straight lines

stations()        [{ch, label, x, y}] on the centre line, chainage order, metres on a local plane
spacing_errors()  consecutive stations whose ground distance differs from their chainage difference
arcs()            [{ch_start, ch_end, radius, length}] for every circular arc, chainage from the stations
"""
from __future__ import annotations

import math
import re
import zipfile
from functools import lru_cache
from pathlib import Path

from project import path
ROOT = Path(__file__).resolve().parents[1]
KMZ = path("kmz")
R_EARTH = 6_371_008.8
ARC_COLOUR = "ff00a400"      # green: circular curves
TICK_COLOUR = "ff7e7efe"     # station ticks (and tiny text strokes, excluded by length)
TICK_LENGTH = (2.0, 4.0)     # station ticks are 3 m long


@lru_cache(maxsize=1)
def _kml() -> str:
    with zipfile.ZipFile(KMZ) as z:
        return z.read(next(n for n in z.namelist() if n.endswith(".kml"))).decode("utf-8", "replace")


@lru_cache(maxsize=1)
def _plane():
    """lon/lat -> local metres (equirectangular about the project's mean latitude; < 1 mm error per 100 m)."""
    first = re.search(r"<coordinates>\s*([-\d.]+),([-\d.]+)", _kml())
    lon0, lat0 = float(first.group(1)), float(first.group(2))
    k = math.cos(math.radians(lat0))
    return lambda lon, lat: (math.radians(lon - lon0) * k * R_EARTH, math.radians(lat - lat0) * R_EARTH)


def _lines():
    """Every LineString as (colour, [(x, y), ...])."""
    to_xy = _plane()
    for pm in re.findall(r"<Placemark>(.*?)</Placemark>", _kml(), re.S):
        colour = re.search(r"<color>(\w+)</color>", pm)
        for coords in re.findall(r"<LineString>.*?<coordinates>(.*?)</coordinates>", pm, re.S):
            pts = [to_xy(*map(float, p.split(",")[:2])) for p in coords.split()]
            yield (colour.group(1) if colour else ""), pts


def _length(pts):
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


@lru_cache(maxsize=1)
def stations() -> tuple[dict, ...]:
    if not KMZ.exists():
        return ()
    to_xy = _plane()
    ticks = [((p[0][0] + p[-1][0]) / 2, (p[0][1] + p[-1][1]) / 2) for c, p in _lines()
             if c == TICK_COLOUR and len(p) == 2 and TICK_LENGTH[0] <= _length(p) <= TICK_LENGTH[1]]
    labels = [(int(m.group(1)) * 1000 + float(m.group(2)), f"{m.group(1)}+{m.group(2)}",
               to_xy(float(m.group(3)), float(m.group(4))))
              for m in re.finditer(r"<name>\s*(\d{3})\+(\d{3}(?:\.\d+)?)\s*</name>.*?<Point>\s*<coordinates>"
                                   r"\s*([-\d.]+),([-\d.]+)", _kml(), re.S)]
    out, used = [], set()
    for ch, label, xy in sorted(labels):
        i = min(range(len(ticks)), key=lambda j: math.dist(ticks[j], xy))
        if i in used:  # two labels on one tick: keep the first, the drawing is ambiguous here
            continue
        used.add(i)
        out.append({"ch": ch, "label": label, "x": ticks[i][0], "y": ticks[i][1],
                    "label_offset": math.dist(ticks[i], xy)})
    return tuple(out)


def spacing_errors(tolerance: float = 1.0) -> list[dict]:
    """Consecutive stations whose plan distance differs from their chainage difference by more than tolerance (m).

    On a curve the chord is shorter than the arc, but for 100 m stations and R >= 200 m that is under 0.2 m.
    """
    st = stations()
    out = []
    for a, b in zip(st, st[1:]):
        d, dch = math.dist((a["x"], a["y"]), (b["x"], b["y"])), b["ch"] - a["ch"]
        if abs(d - dch) > tolerance:
            out.append({"from": a, "to": b, "distance": d, "chainage_diff": dch})
    return out


def chainage_at(x: float, y: float) -> float:
    """Chainage of a plan point: projection onto the nearest station-to-station chord."""
    st = stations()
    best = None
    for a, b in zip(st, st[1:]):
        dx, dy = b["x"] - a["x"], b["y"] - a["y"]
        L2 = dx * dx + dy * dy or 1.0
        t = max(0.0, min(1.0, ((x - a["x"]) * dx + (y - a["y"]) * dy) / L2))
        d = math.dist((x, y), (a["x"] + t * dx, a["y"] + t * dy))
        if best is None or d < best[0]:
            best = (d, a["ch"] + t * (b["ch"] - a["ch"]))
    return best[1]


def _circle_radius(p, q, r):
    a, b, c = math.dist(p, q), math.dist(q, r), math.dist(r, p)
    cross = abs((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]))
    return math.inf if cross < 1e-9 else a * b * c / (2 * cross)


@lru_cache(maxsize=1)
def arcs() -> tuple[dict, ...]:
    """Circular arcs of the alignment: radius from the circle through the first, middle and last vertex."""
    if not KMZ.exists():
        return ()
    out = []
    for colour, pts in _lines():
        if colour != ARC_COLOUR or len(pts) < 3:
            continue
        s, e = sorted((chainage_at(*pts[0]), chainage_at(*pts[-1])))
        out.append({"ch_start": s, "ch_end": e, "length": _length(pts),
                    "radius": _circle_radius(pts[0], pts[len(pts) // 2], pts[-1])})
    return tuple(sorted(out, key=lambda a: a["ch_start"]))


if __name__ == "__main__":
    st = stations()
    print(len(st), "stations", st[0]["label"], "to", st[-1]["label"])
    for e in spacing_errors():
        print("spacing", e["from"]["label"], e["to"]["label"], round(e["distance"], 2), e["chainage_diff"])
    a = arcs()
    print(len(a), "arcs; first:", {k: round(v, 1) for k, v in a[0].items()})
