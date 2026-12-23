"""Flatten a symbol's drawn SVG into straight segments."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from functools import lru_cache

Point = tuple[float, float]
Segment = tuple[Point, Point]
#: An affine transform's ``a b c d e f``, in SVG order.
Matrix = tuple[float, float, float, float, float, float]

IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

_NUM = r"-?\d*\.?\d+(?:[eE][-+]?\d+)?"
_PATH_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}
_PATH_TOKEN = re.compile(r"[MLHVCSQTAZ]|" + _NUM, re.I)

#: Straight pieces an arc and a whole ellipse are cut into.
_ARC_STEPS, _ELLIPSE_STEPS = 12, 48


def compose(parent: Matrix, child: Matrix) -> Matrix:
    """Return the transform that applies one transform inside another.

    Parameters
    ----------
    parent : Matrix
        Transform applied last.
    child : Matrix
        Transform applied first.

    Returns
    -------
    Matrix
        Both in one.
    """
    a, b, c, d, _, _ = parent
    ca, cb, cc, cd, ce, cf = child
    return (a * ca + c * cb, b * ca + d * cb, a * cc + c * cd, b * cc + d * cd,
            *apply(parent, ce, cf))


def apply(m: Matrix, x: float, y: float) -> Point:
    """Return a point moved by a transform.

    Parameters
    ----------
    m : Matrix
        Transform.
    x, y : float
        Point.

    Returns
    -------
    Point
        The moved point.
    """
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _numbers(text: str) -> list[float]:
    """Return the numbers in an attribute.

    Parameters
    ----------
    text : str
        SVG attribute.

    Returns
    -------
    list[float]
        Each number, in order.
    """
    return [float(n) for n in re.findall(_NUM, text)]


def parse_transform(text: str) -> Matrix:
    """Return the transform a ``transform`` attribute states.

    Parameters
    ----------
    text : str
        SVG ``translate``, ``scale``, ``rotate`` and ``matrix`` calls;
        any other call is skipped.

    Returns
    -------
    Matrix
        All of them in one.
    """
    m = IDENTITY
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", text):
        v = _numbers(args)
        if name == "translate" and v:
            m = compose(m, (1.0, 0.0, 0.0, 1.0, v[0], v[1] if len(v) > 1 else 0.0))
        elif name == "scale" and v:
            m = compose(m, (v[0], 0.0, 0.0, v[1] if len(v) > 1 else v[0], 0.0, 0.0))
        elif name == "rotate" and v:
            turn = math.radians(v[0])
            co, si = math.cos(turn), math.sin(turn)
            cx, cy = v[1:3] if len(v) >= 3 else (0.0, 0.0)
            m = compose(m, (co, si, -si, co, cx - co * cx + si * cy, cy - si * cx - co * cy))
        elif name == "matrix" and len(v) >= 6:
            m = compose(m, (v[0], v[1], v[2], v[3], v[4], v[5]))
    return m


def _arc_points(start: Point, args: list[float], end: Point) -> list[Point]:
    """Return points along an SVG elliptical arc, ends included.

    Parameters
    ----------
    start : Point
        Where it starts.
    args : list[float]
        Radii, turn in degrees, large-arc flag and sweep flag.
    end : Point
        Where it ends.

    Returns
    -------
    list[Point]
        The points; the two ends alone for a zero radius.
    """
    rx, ry, turn, large, sweep = args[:5]
    if rx == 0 or ry == 0 or start == end:
        return [start, end]
    rx, ry, turn = abs(rx), abs(ry), math.radians(turn)
    co, si = math.cos(turn), math.sin(turn)
    # Work on the unit circle: turned back, and scaled by the radii.
    dx, dy = (start[0] - end[0]) / 2, (start[1] - end[1]) / 2
    ux, uy = (co * dx + si * dy) / rx, (co * dy - si * dx) / ry
    half = math.hypot(ux, uy)
    if half > 1:
        rx, ry, ux, uy, half = rx * half, ry * half, ux / half, uy / half, 1.0
    lift = math.sqrt(max(0.0, 1 - half * half)) / half * (-1 if bool(large) == bool(sweep) else 1)
    cx, cy = lift * uy, -lift * ux
    first, last = math.atan2(uy - cy, ux - cx), math.atan2(-uy - cy, -ux - cx)
    if sweep and last < first:
        last += 2 * math.pi
    elif not sweep and last > first:
        last -= 2 * math.pi
    mx, my = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
    points = []
    for k in range(_ARC_STEPS + 1):
        angle = first + (last - first) * k / _ARC_STEPS
        x, y = rx * (cx + math.cos(angle)), ry * (cy + math.sin(angle))
        points.append((mx + co * x - si * y, my + si * x + co * y))
    return points


def _path_segments(d: str) -> list[Segment]:
    """Return a path's segments, each curve but an arc as its chord.

    Parameters
    ----------
    d : str
        SVG path data.

    Returns
    -------
    list[Segment]
        The segments.
    """
    tokens = _PATH_TOKEN.findall(d)
    segments: list[Segment] = []
    at = start = (0.0, 0.0)
    command, i = "", 0
    while i < len(tokens):
        if tokens[i].upper() in _PATH_ARGS:
            command = tokens[i]
            i += 1
        upper = command.upper()
        count = _PATH_ARGS.get(upper, 0)
        if upper == "Z":
            segments.append((at, start))
            at, command = start, ""
            continue
        if not count or i + count > len(tokens):
            break
        args = [float(t) for t in tokens[i:i + count]]
        i += count
        ox, oy = at if command.islower() else (0.0, 0.0)
        to = {"H": (ox + args[0], at[1]), "V": (at[0], oy + args[0])}.get(
            upper, (ox + args[-1 if count == 1 else -2], oy + args[-1]))
        if upper == "M":
            start, command = to, "l" if command.islower() else "L"
        elif upper == "A":
            points = _arc_points(at, args, to)
            segments += zip(points, points[1:])
        else:
            segments.append((at, to))
        at = to
    return segments


def _ellipse_segments(cx: float, cy: float, rx: float, ry: float) -> list[Segment]:
    """Return an ellipse's segments.

    Parameters
    ----------
    cx, cy : float
        Centre.
    rx, ry : float
        Radii.

    Returns
    -------
    list[Segment]
        The segments.
    """
    turns = [2 * math.pi * k / _ELLIPSE_STEPS for k in range(_ELLIPSE_STEPS)]
    points = [(cx + rx * math.cos(t), cy + ry * math.sin(t)) for t in turns]
    return list(zip(points, points[1:] + points[:1]))


@lru_cache(maxsize=512)
def svg_segments(svg: str) -> tuple[Segment, ...]:
    """Return every line an SVG fragment draws, as straight segments.

    Parameters
    ----------
    svg : str
        One SVG element with its children.

    Returns
    -------
    tuple[Segment, ...]
        Segments in the fragment's own coordinates.
    """
    segments: list[Segment] = []

    def walk(el: ET.Element, m: Matrix) -> None:
        """Add an element's segments and its children's.

        Parameters
        ----------
        el : Element
            SVG element.
        m : Matrix
            Transform it is drawn under.
        """
        tag = el.tag.split("}")[-1]
        m = compose(m, parse_transform(el.get("transform", "")))

        def number(*names: str) -> list[float]:
            """Return attributes as numbers, 0 where one is missing.

            Parameters
            ----------
            *names : str
                Attribute names.

            Returns
            -------
            list[float]
                Their values.
            """
            return [float(el.get(name, 0)) for name in names]

        drawn: list[Segment] = []
        if tag == "path":
            drawn = _path_segments(el.get("d", ""))
        elif tag == "rect":
            x, y, w, h = number("x", "y", "width", "height")
            corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
            drawn = list(zip(corners, corners[1:] + corners[:1]))
        elif tag == "ellipse":
            cx, cy, rx, ry = number("cx", "cy", "rx", "ry")
            drawn = _ellipse_segments(cx, cy, rx, ry)
        elif tag == "circle":
            cx, cy, r = number("cx", "cy", "r")
            drawn = _ellipse_segments(cx, cy, r, r)
        elif tag == "line":
            x1, y1, x2, y2 = number("x1", "y1", "x2", "y2")
            drawn = [((x1, y1), (x2, y2))]
        elif tag in ("polygon", "polyline"):
            values = _numbers(el.get("points", ""))
            points = list(zip(values[::2], values[1::2]))
            drawn = list(zip(points, points[1:]))
            if tag == "polygon" and len(points) > 2:
                drawn.append((points[-1], points[0]))
        segments.extend((apply(m, *a), apply(m, *b)) for a, b in drawn)
        for child in el:
            walk(child, m)

    walk(ET.fromstring(svg), IDENTITY)
    return tuple(segments)
