"""Choose where a balloon taps its host.

A tap line that runs along a pipe, through its host's motor or through
another unit reads as measuring that instead. This module finds those
taps, and the spots each could tap at instead.
"""

from __future__ import annotations

import math
from functools import cache
from typing import TYPE_CHECKING

from pandid.layout.attach import (
    RESOLVED_CLEARANCE, TOUCHING, Point, Spot, _on_body, free_face, is_attached,
    logical_stream_path, senses_fluid, spot_point)

if TYPE_CHECKING:
    from collections import Counter

    from pandid.flowsheet import Flowsheet
    from pandid.streams import Stream
    from pandid.units import Instrument, Unit

#: Clearance between a tap on a line and the units, corners and ends
#: along it.
TAP_CLEARANCE = 10.0

#: Gap between a tap line and a pipe beside it below which the tap reads
#: as on the pipe, and between two spots tried on a unit.
TAP_APART = 10.0

#: Step between a face's two halves that marks a part on one of them.
PROUD = 2.0

#: Spots tried for each tap.
MAX_SPOTS = 4

#: Balloons on a sheet tried with every balloon and line drawn again.
MAX_WHOLE = 2


def misread_taps(fs: "Flowsheet") -> "list[tuple[Instrument, Stream | Unit]]":
    """Return each tap line drawn on something it does not measure.

    Parameters
    ----------
    fs : Flowsheet
        Routed sheet.

    Returns
    -------
    list[tuple[Instrument, Stream or Unit]]
        Each balloon with the process line its tap line runs along or
        within :data:`TAP_APART` of, its host where the tap line runs
        through the host's motor, or the other unit its tap line runs
        through.
    """
    from pandid.layout.attach import stream_path
    from pandid.layout.conflicts import polyline_crosses_box
    from pandid.portgeom import motor_box, unit_box
    from pandid.render.svg import tap_lines, tap_route
    from pandid.streams import SIGNAL_KINDS, Stream

    taps = tap_lines(fs)
    if not taps:
        return []
    paths = [(s, stream_path(s)) for s in fs.streams
             if s.route is not None and s.kind not in SIGNAL_KINDS]
    boxes = [(u, unit_box(u, u.frame)) for u in fs.units if u.frame is not None]
    out: list[tuple[Instrument, Stream | Unit]] = []
    for inst, tap, centre in taps:
        host, route = inst.host, tap_route(inst, tap, centre)
        legs = list(zip(route, route[1:]))
        if isinstance(host, Stream):
            own = host._logical_segments or [host]
        else:
            # A boundary flag stands for the line it ends.
            own = [port.stream for port in host.ports.values()
                   if host.kind in ("feed", "product")] if host is not None else []
        out += [(inst, s) for s, path in paths if not any(s is o for o in own)
                and any(_beside(a, b, c, d) for a, b in legs for c, d in zip(path, path[1:]))]
        if host is not None and not isinstance(host, Stream) and senses_fluid(inst):
            motor = motor_box(host, host.frame)
            if motor is not None and polyline_crosses_box(route, motor):
                out.append((inst, host))
        out += [(inst, u) for u, box in boxes if u is not inst and u is not host
                and polyline_crosses_box(route, box)]
    return out


def _beside(a: Point, b: Point, c: Point, d: Point, apart: float = TAP_APART) -> bool:
    """Return whether two square runs overlap side by side.

    Parameters
    ----------
    a, b : Point
        Ends of the first run.
    c, d : Point
        Ends of the second run.
    apart : float, default=TAP_APART
        Gap they are closer than.

    Returns
    -------
    bool
        True if they are parallel, less than ``apart`` apart, and
        overlap by more than 1.
    """
    for k in (0, 1):
        if (max(abs(a[1 - k] - b[1 - k]), abs(c[1 - k] - d[1 - k])) < 1
                and abs(a[1 - k] - c[1 - k]) < apart):
            return (min(max(a[k], b[k]), max(c[k], d[k]))
                    - max(min(a[k], b[k]), min(c[k], d[k])) > 1)
    return False


def taps_over_lines(fs: "Flowsheet") -> "Counter[str]":
    """Count what tap lines cross, and the signals they run along.

    Parameters
    ----------
    fs : Flowsheet
        Routed sheet.

    Returns
    -------
    Counter[str]
        ``tap-over-line`` and ``tap-over-tap`` for each line and each
        other tap line crossed; ``tap-along-signal`` for each run of a
        tap line drawn on a signal line.
    """
    from collections import Counter

    from pandid.layout.attach import stream_path
    from pandid.render.svg import tap_lines, tap_route
    from pandid.streams import SIGNAL_KINDS

    taps = [list(zip(route, route[1:])) for route in (tap_route(*t) for t in tap_lines(fs))]
    lines = [(s, list(zip(path, path[1:]))) for s in fs.streams if s.route is not None
             for path in [stream_path(s)]]
    return Counter({
        "tap-over-line": sum(_crossed(*p, *q) for tap in taps for _, line in lines
                             for p in tap for q in line),
        "tap-over-tap": sum(_crossed(*p, *q) for i, tap in enumerate(taps)
                            for other in taps[i + 1:] for p in tap for q in other),
        "tap-along-signal": sum(_beside(*p, *q, TOUCHING) for tap in taps for s, line in lines
                                if s.kind in SIGNAL_KINDS for p in tap for q in line)})


def kept_spot(inst: "Instrument") -> Spot | None:
    """Return the spot that keeps a balloon's tap where it was on its line.

    Parameters
    ----------
    inst : Instrument
        Balloon hung from a line drawn again since it was placed.

    Returns
    -------
    Spot or None
        The spot on the line nearest the balloon's tap; ``None`` for a
        balloon with a stated ``at=`` or not hung from a line.
    """
    from pandid.streams import Stream

    if not isinstance(inst.host, Stream) or inst._at_stated or inst.tap is None:
        return None
    points, walked, near = logical_stream_path(inst.host), 0.0, (math.inf, 0.0)
    for a, b in zip(points, points[1:]):
        length = math.dist(a, b)
        # How far along this run the tap is level with.
        t = sum((q - p) * (r - p) for p, q, r in zip(a, b, inst.tap)) / (length or 1.0)
        t = min(max(t, 0.0), length)
        foot = tuple(p + (q - p) * t / (length or 1.0) for p, q in zip(a, b))
        near = min(near, (math.dist(foot, inst.tap), walked + t))
        walked += length
    return (None, near[1] / walked) if walked else None


def tap_marks(fs: "Flowsheet") -> "Counter[str]":
    """Count what lettering, marks, tap lines and balloons share.

    Parameters
    ----------
    fs : Flowsheet
        Routed sheet.

    Returns
    -------
    Counter[str]
        ``over-label`` for each tap line or balloon on a tag or other
        lettering, or on a signal line's mark, a pipe mark or a line
        marker; ``label-over-line`` for each piece of line under
        lettering; and ``label-over-mark`` for each such mark under it.
    """
    from collections import Counter

    from pandid.layout.conflicts import boxes_overlap, polyline_crosses_box
    from pandid.portgeom import unit_box
    from pandid.render.line_markers import line_markers
    from pandid.render.pipe_marks import pipe_marks
    from pandid.render.svg import (
        _erases, _ink, _unit_label_box, hatch_boxes, quadrant_labels, tap_lines, tap_route,
        unit_tags)

    routes = [tap_route(*tap) for tap in tap_lines(fs)]
    items = [item for _, _, items in unit_tags(fs, None, "vertical") for item in items]
    labels = [box for item in items + quadrant_labels(fs, "vertical")
              if (box := _unit_label_box(item)) is not None]
    marks = [*hatch_boxes(fs), *(m.box for m in pipe_marks(fs)),
             *(m.box for m in line_markers(fs))]
    ink = _ink(fs, "vertical")
    balloons = [unit_box(u, u.frame) for u in fs.units if is_attached(u) and u.frame is not None]
    return Counter({
        "over-label": sum(sum(polyline_crosses_box(route, box) for route in routes)
                          + sum(boxes_overlap(box, balloon, -TOUCHING) for balloon in balloons)
                          for box in labels + marks),
        "label-over-line": sum(sum(_erases(box, ink)[1:]) for box in labels),
        "label-over-mark": sum(boxes_overlap(box, mark, -TOUCHING)
                               for box in labels for mark in marks)})


def _crossed(a: Point, b: Point, c: Point, d: Point) -> bool:
    """Return whether two square runs cross away from their ends.

    Parameters
    ----------
    a, b : Point
        Ends of the first run.
    c, d : Point
        Ends of the second run.

    Returns
    -------
    bool
        True if one is level, the other upright, and each passes the
        other by more than 0.5 on both sides.
    """
    for (p, q), (r, s) in (((a, b), (c, d)), ((c, d), (a, b))):
        if abs(p[1] - q[1]) < 0.01 and abs(r[0] - s[0]) < 0.01:
            return (min(p[0], q[0]) + 0.5 < r[0] < max(p[0], q[0]) - 0.5
                    and min(r[1], s[1]) + 0.5 < p[1] < max(r[1], s[1]) - 0.5)
    return False


def tap_spots(inst: "Instrument") -> list[Spot]:
    """Return the spots to try a balloon's tap at, best first.

    Parameters
    ----------
    inst : Instrument
        Attached balloon with a tap line.

    Returns
    -------
    list[Spot]
        On a line with no stated ``at=``, spots clear of what is along
        it. On a unit, spots on the stated face, or on any face where
        none is stated, clear of its nozzles and motor, each face's best
        before any face's second. A level tag takes the side faces
        first, below their middle unless it is a high one; a low one
        takes no spot above, nor a high one any below. The first
        :data:`MAX_SPOTS`, less those
        on a unit within :data:`TAP_APART` of one before. Empty for a
        balloon with ``taps=`` or hung from a balloon.
    """
    from pandid.streams import Stream

    host = inst.host
    if host is None or getattr(inst, "taps", None) or inst.relation == "near":
        return []
    if isinstance(host, Stream):
        return [] if inst._at_stated else _line_spots(inst, host)[:MAX_SPOTS]
    if host.frame is None or is_attached(host):
        return []
    faces = [inst.face or "E"] if inst._face_stated else sorted(
        "ENSW", key=lambda face: face != (free_face(inst) or "E"))
    ranked: list[tuple[tuple, Spot]] = [
        ((rank,), spot) for face in faces
        for rank, spot in enumerate(_face_spots(inst, host, face))]
    if inst.type[:1].upper() == "L":
        # Fractions along a side face run down the sheet.
        low, high = ("L" in inst.type[1:].upper(), "H" in inst.type[1:].upper())
        up = high and not low
        ends = {"N": 0.0, "S": 1.0}
        heights = [(ends.get(spot[0] or "", spot[1]), rank, spot) for rank, spot in ranked]
        ranked = [((spot[0] == "N" and not up, spot[0] in ends, (at < 0.5) != up, *rank), spot)
                  for at, rank, spot in heights
                  if inst._face_stated and spot[0] in ends or low == high
                  or (at <= 0.5 if up else at >= 0.5)]
    apart: list[tuple[Point, Spot]] = []
    for _, spot in sorted(ranked, key=lambda r: r[0])[:MAX_SPOTS]:
        point = spot_point(host, spot)
        if point is not None and all(math.dist(point, p) >= TAP_APART for p, _ in apart):
            apart.append((point, spot))
    return [spot for _, spot in apart]


def _taken(inst: "Instrument", host: "Unit", face: str) -> list[tuple[float, float]]:
    """Return what is on one face of a unit, as stretches along it.

    Parameters
    ----------
    inst : Instrument
        Balloon hung from ``host``.
    host : Unit
        Placed unit.
    face : str
        Face to measure.

    Returns
    -------
    list[tuple[float, float]]
        Ends of the stretch each connected or closed nozzle, motor and
        other balloon's tap takes.
    """
    from pandid.portgeom import body_box, motor_box, resolve_port
    from pandid.units import _closer

    frame = host.frame
    k = 1 if face in ("W", "E") else 0
    box = body_box(host, frame, bare=True)
    taken = []
    for name, port in host.ports.items():
        if port.stream is not None or _closer(port) is not None:
            at = resolve_port(host, frame, name)
            if at.face == face:
                taken.append((at.point[k], at.point[k]))
    motor = motor_box(host, frame) if senses_fluid(inst) else None
    if motor is not None and (motor[1 - k] < box[1 - k] if face in ("W", "N")
                              else motor[3 - k] > box[3 - k]):
        taken.append((motor[k], motor[k + 2]))
    fs = inst.flowsheet
    for other in fs.units if fs is not None else ():
        tap = getattr(other, "tap", None)
        if (other is not inst and getattr(other, "host", None) is host and tap is not None
                and math.dist(tap, _on_body(inst, host, face, tap)) < 0.5):
            taken.append((tap[k], tap[k]))
    return taken


def _face_spots(inst: "Instrument", host: "Unit", face: str) -> list[Spot]:
    """Return the spots on one face of a unit clear of its nozzles and motor.

    Parameters
    ----------
    inst : Instrument
        Balloon hung from ``host``.
    host : Unit
        Placed unit.
    face : str
        Face to tap.

    Returns
    -------
    list[Spot]
        Spots that leave the balloon room beside each connected nozzle,
        motor and other balloon's tap on the face, then those a nozzle
        pitch off them, each the furthest out and nearest the middle
        first.
    """
    from pandid.portgeom import body_box, drawn_point, resolve_size
    from pandid.render.symbols import MIN_NOZZLE_PITCH

    frame = host.frame
    k = 1 if face in ("W", "E") else 0
    box = body_box(host, frame, bare=True)
    lo, hi = box[k], box[k + 2]
    taken = _taken(inst, host, face)
    middle, room = (lo + hi) / 2, resolve_size(inst)[k] / 2 + RESOLVED_CLEARANCE
    inward = 1 if face in ("W", "N") else -1

    @cache
    def depth(level: float) -> float:
        """Return how far in from the face the unit is drawn at a level.

        Parameters
        ----------
        level : float
            Sheet coordinate along the face.

        Returns
        -------
        float
            Distance, growing inward; infinite where nothing is drawn.
        """
        point = drawn_point(host, frame, face, level)
        return math.inf if point is None else inward * point[1 - k]

    ranked = []
    for gap in (room, MIN_NOZZLE_PITCH):
        for level in {middle, *(a - gap for a, _ in taken), *(b + gap for _, b in taken)}:
            if (lo < level < hi and depth(level) < math.inf
                    and all(level <= a - gap + 0.01 or level >= b + gap - 0.01 for a, b in taken)):
                # A part drawn on one side alone, such as an arrow, stands
                # out of the body; a gently sloped shell does not.
                if (depth(lo + hi - level) - depth(level) <= PROUD
                        or depth(middle) - depth(level) <= PROUD
                        and abs(depth(level + 1) - depth(level - 1)) < 1):
                    ranked.append((gap != room, round(depth(level)), abs(level - middle), level))
    return list(dict.fromkeys((face, (level - lo) / (hi - lo)) for *_, level in sorted(ranked)))


def open_face(inst: "Instrument", host: "Unit") -> str | None:
    """Return another face of a unit with room for a balloon as drawn.

    Parameters
    ----------
    inst : Instrument
        Balloon hung from ``host``.
    host : Unit
        Placed unit.

    Returns
    -------
    str or None
        The first face but the balloon's own, those carrying no nozzle,
        motor or tap first, with a spot whose balloon and tap line are
        clear of every other unit and line; ``None`` if there is none.
    """
    from pandid.layout.attach import stream_path
    from pandid.layout.conflicts import boxes_overlap, polyline_crosses_box
    from pandid.portgeom import resolve_size, unit_box

    fs = inst.flowsheet
    if fs is None:
        return None
    size = resolve_size(inst)
    boxes = [unit_box(u, u.frame) for u in fs.units
             if u.frame is not None and u is not inst and u is not host]
    lines = [stream_path(s) for s in fs.streams
             if s.route is not None and inst not in (s.source.owner, s.dest.owner)]

    def clear(spot: Spot) -> bool:
        """Return whether a balloon tapping a spot straight out has room.

        Parameters
        ----------
        spot : Spot
            Spot on one of the host's faces.

        Returns
        -------
        bool
            Whether nothing is drawn between the spot and the balloon's
            far side.
        """
        point = spot_point(host, spot)
        if point is None:
            return False
        k = 0 if spot[0] in ("W", "E") else 1
        sign = -1 if spot[0] in ("W", "N") else 1
        ends = sorted((point[k] + sign, point[k] + sign * (inst.offset + size[k] / 2)))
        half = size[1 - k] / 2
        lo, hi = [0.0, 0.0], [0.0, 0.0]
        lo[k], hi[k] = ends
        lo[1 - k], hi[1 - k] = point[1 - k] - half, point[1 - k] + half
        seat = (lo[0], lo[1], hi[0], hi[1])
        return not (any(boxes_overlap(seat, box) for box in boxes)
                    or any(polyline_crosses_box(line, seat) for line in lines))

    faces = sorted((f for f in "ENSW" if f != inst.face),
                   key=lambda face: bool(_taken(inst, host, face)))
    return next((face for face in faces if any(map(clear, _face_spots(inst, host, face)))), None)


def _line_spots(inst: "Instrument", host: "Stream") -> list[Spot]:
    """Return the spots along a line clear of what is drawn on it.

    Parameters
    ----------
    inst : Instrument
        Balloon hung from ``host``.
    host : Stream
        Drawn line.

    Returns
    -------
    list[Spot]
        On each clear stretch, the spot nearest the balloon's own that
        leaves the balloon room, and the middle; those upstream of its
        own first, nearest first, then those downstream.
    """
    from pandid.portgeom import resolve_size, unit_box

    points, fs = logical_stream_path(host), inst.flowsheet
    total = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
    if fs is None or total <= 0:
        return []
    boxes = [unit_box(u, u.frame) for u in fs.units
             if u.frame is not None and u is not inst and not is_attached(u)]
    taps = [(u.tap, resolve_size(u)) for u in fs.units if u is not inst
            and getattr(u, "host", None) is host and getattr(u, "tap", None) is not None]
    own, size = (inst.at if inst.at is not None else 0.5) * total, resolve_size(inst)
    near, walked = [], 0.0
    for a, b in zip(points, points[1:]):
        length = math.dist(a, b)
        k = 0 if abs(a[0] - b[0]) >= abs(a[1] - b[1]) else 1
        sign = 1.0 if b[k] >= a[k] else -1.0
        blocked = []
        for box in boxes:
            if (box[1 - k] - TAP_CLEARANCE < a[1 - k] < box[3 - k] + TAP_CLEARANCE):
                blocked.append((box[k] - TAP_CLEARANCE, box[k + 2] + TAP_CLEARANCE))
        for tap, other in taps:
            if abs(tap[1 - k] - a[1 - k]) < 0.5:
                gap = (size[k] + other[k]) / 2 + RESOLVED_CLEARANCE
                blocked.append((tap[k] - gap, tap[k] + gap))
        # Clear stretches, as distances along this run.
        cuts = sorted(sorted((sign * (lo - a[k]), sign * (hi - a[k]))) for lo, hi in blocked)
        start = TAP_CLEARANCE
        for lo, hi in [*cuts, [length - TAP_CLEARANCE, math.inf]]:
            if min(lo, length - TAP_CLEARANCE) > start:
                near.append((walked + start, walked + min(lo, length - TAP_CLEARANCE)))
            start = max(start, hi)
        walked += length
    out = []
    for lo, hi in near:
        inset = min((hi - lo) / 2, size[0] / 2 + RESOLVED_CLEARANCE)
        spot = min(max(own, lo + inset), hi - inset)
        out += [spot, (lo + hi) / 2] if hi - lo > 4 * inset else [spot]
    out.sort(key=lambda s: (s > own, abs(s - own)))
    return [(None, s / total) for s in out]
