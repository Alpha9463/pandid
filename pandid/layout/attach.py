"""Place attached instrument balloons from their hosts.

A balloon hangs from a tap point on its host stream or unit face, at a
standoff distance and branch angle.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from pandid.routing.visibility import MIN_ESCAPE
from pandid.streams import SHAFT_ROLES

if TYPE_CHECKING:
    from collections.abc import Collection

    from pandid.flowsheet import Flowsheet
    from pandid.streams import Stream
    from pandid.units import Instrument, Unit

Point = tuple[float, float]

#: Maximum placement and routing passes.
MAX_PLACEMENT_PASSES = 6

#: Outward step and step count for moving a colliding balloon.
STANDOFF_STEP = 22.0
STANDOFF_STEPS = 8

#: Largest swing either side of the branch angle, and its step, in
#: degrees.
SWEEP_LIMIT = 60.0
SWEEP_STEP = 15.0

#: Smallest angle, in degrees, between a swept branch and the host's
#: reference line.
MIN_BRANCH = 20.0

#: Clearance tested around a standoff other than the asked one.
RESOLVED_CLEARANCE = 6.0

#: Overlap two boxes may share before they count as colliding.
TOUCHING = 1.0

Box = tuple[float, float, float, float]

#: Where a balloon taps: the face of a unit host, or None on a line, and
#: the fraction along that face of the body, or along the line.
Spot = tuple[str | None, float]


def is_attached(unit: "Unit | None") -> bool:
    """Return whether a unit is positioned by a host.

    Parameters
    ----------
    unit : Unit or None
        Unit to test.

    Returns
    -------
    bool
        True if the unit has a host.
    """
    return unit is not None and getattr(unit, "host", None) is not None


def _rotate_ccw(vx: float, vy: float, degrees: float) -> Point:
    """Rotate a direction anticlockwise on the y-down canvas.

    Parameters
    ----------
    vx : float
        Direction x component.
    vy : float
        Direction y component.
    degrees : float
        Rotation angle.

    Returns
    -------
    Point
        Rotated direction.
    """
    rad = math.radians(degrees)
    c, s = math.cos(rad), math.sin(rad)
    return (vx * c + vy * s, -vx * s + vy * c)


def stream_path(stream: "Stream") -> list[Point]:
    """Return a stream's nozzles and waypoints as a polyline, or ``[]``.

    Parameters
    ----------
    stream : Stream
        Stream to trace.

    Returns
    -------
    list[Point]
        Source nozzle, waypoints and destination nozzle.
    """
    from pandid.portgeom import port_point

    src_u, dst_u = stream.source.owner, stream.dest.owner
    if src_u.frame is None or dst_u.frame is None:
        return []
    mid = list(stream.route.waypoints) if (stream.route and stream.route.waypoints) else []
    return ([port_point(src_u, src_u.frame, stream.source.name)] + mid
            + [port_point(dst_u, dst_u.frame, stream.dest.name)])


def logical_stream_path(stream: "Stream") -> list[Point]:
    """Return the polyline of a logical run through its segments.

    Parameters
    ----------
    stream : Stream
        Run handle, or a segment, which gives only its own path.

    Returns
    -------
    list[Point]
        Points along the segments and each station's main line only.
        ``[]`` if a run segment has no drawn path or a station's
        member chain breaks; an unplaced member adds no points.
    """
    segments = stream._logical_segments or [stream]
    root = stream._logical_root or stream
    fs = root.source.owner.flowsheet
    points: list[Point] = []
    for index, segment in enumerate(segments):
        physical = stream_path(segment)
        if not physical:
            return []
        points.extend(physical)
        if fs is None or index + 1 == len(segments):
            continue
        following = segments[index + 1]
        station = next((assembly.station for assembly in fs._station_assemblies
                        if assembly.run is root and assembly.station.inlet is segment.dest
                        and assembly.station.outlet is following.source), None)
        if station is None:
            continue
        unit = station.inlet.owner
        for _ in station.members:
            if unit is station.outlet.owner:
                break
            outgoing = unit.ports["outlet"].stream
            if outgoing is None or outgoing.dest.owner not in station.members:
                return []
            points.extend(stream_path(outgoing))
            unit = outgoing.dest.owner
    return points


def _along(points: list[Point], fraction: float) -> tuple[Point, Point]:
    """Return the point a fraction along a polyline, and its heading.

    Parameters
    ----------
    points : list[Point]
        Polyline of at least two points.
    fraction : float
        Position along the polyline, clamped to 0 to 1.

    Returns
    -------
    tuple[Point, Point]
        The point and its segment's unit heading, else ``(1, 0)``.
    """
    lengths = [math.dist(points[i], points[i + 1]) for i in range(len(points) - 1)]
    total = sum(lengths)
    if total <= 0.0:
        return points[0], (1.0, 0.0)
    target = max(0.0, min(1.0, fraction)) * total
    walked = 0.0
    for i, length in enumerate(lengths):
        if length <= 0.0:
            continue
        if walked + length >= target or i == len(lengths) - 1:
            a, b = points[i], points[i + 1]
            t = min(1.0, (target - walked) / length)
            return ((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t),
                    ((b[0] - a[0]) / length, (b[1] - a[1]) / length))
        walked += length
    return points[-1], (1.0, 0.0)


def _anchor(inst: "Instrument") -> tuple[Point, Point] | None:
    """Return a balloon's tap point and reference direction, or None.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    tuple[Point, Point] or None
        Tap point and direction, or None if the host is unplaced.
    """
    from pandid.portgeom import COMPASS, face_point
    from pandid.streams import Stream

    host = inst.host
    assert host is not None
    spot = chosen_spot(inst)
    if isinstance(host, Stream):
        points = logical_stream_path(host)
        if len(points) < 2:
            return None
        return _along(points, spot[1] if spot is not None else
                      float(inst.at if inst.at is not None else 0.5))
    if host.frame is None:
        return None
    taps = tap_points(inst)
    if len(taps) == 2:
        # Two taps: the balloon hangs off the middle of the pair.
        (ax, ay), (bx, by) = taps
        (_px, _py), (nx, ny) = face_point(host, host.frame, inst.face or "E")
        return ((ax + bx) / 2, (ay + by) / 2), (-ny, nx)
    moved_to = None if spot is None else spot_point(host, spot)
    if spot is not None and moved_to is not None:
        nx, ny = COMPASS[spot[0] or "E"]
        return moved_to, (-ny, nx)
    face = free_face(inst) or inst.face or "E"
    point, (nx, ny) = face_point(host, host.frame, face)
    fs = inst.flowsheet
    moved = nozzle_tap(inst) if fs is not None and fs._clear_taps else None
    axial = axial_start(inst) if fs is not None and fs._axial_taps else None
    if moved is None and axial is not None:
        return axial, (-ny, nx)
    return _on_body(inst, host, face, moved or point), (-ny, nx)


def chosen_spot(inst: "Instrument") -> Spot | None:
    """Return the spot route() moved a balloon's tap to, if it did.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    Spot or None
        The spot, or None if the tap was not moved or the balloon's
        attachment has changed since.
    """
    fs = inst.flowsheet
    spot, attachment = (None, None) if fs is None else fs._spots.get(id(inst), (None, None))
    return spot if attachment == _attachment(inst) else None


def spot_point(host: "Unit", spot: Spot) -> Point | None:
    """Return the point of a unit's drawing a spot on its face is at.

    Parameters
    ----------
    host : Unit
        Placed unit.
    spot : Spot
        Spot on one of its faces.

    Returns
    -------
    Point or None
        The point, or None where nothing is drawn there.
    """
    from pandid.portgeom import body_box, drawn_point

    face, at = spot[0] or "E", spot[1]
    k = 1 if face in ("W", "E") else 0
    box = body_box(host, host.frame, bare=True)
    return drawn_point(host, host.frame, face, box[k] + at * (box[k + 2] - box[k]))


def axial_start(inst: "Instrument") -> Point | None:
    """Return where a side tap on a drawing laid along its axis starts.

    On a symbol with ``axial_taps``, a tap from its own W or E face
    starts at the box's centre (:func:`~pandid.portgeom.axial_tap`).

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    Point or None
        The centre start, or None if the tap stays on the face.
    """
    from pandid.portgeom import axial_tap
    from pandid.streams import Stream

    host = inst.host
    if (isinstance(host, Stream) or host is None or host.frame is None
            or inst.relation == "near"):
        return None
    return axial_tap(host, host.frame, free_face(inst) or inst.face or "E")


#: Variables a balloon measures on a machine its host carries, such as
#: a stirrer's motor, rather than in the fluid (ISA-5.1 first letters).
_MACHINE_VARIABLES = frozenset("S")


def senses_fluid(inst: "Instrument") -> bool:
    """Return whether a balloon taps its host's bare body.

    A balloon with a primary element or two process taps, or one
    measuring anything but a machine's speed, senses the fluid, so its
    tap is on the body itself, clear of every part drawn on it.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    bool
        Whether the tap is on the bare body; otherwise it may be on a
        part such as a motor.
    """
    if getattr(inst, "element", None) or getattr(inst, "taps", None):
        return True
    return getattr(inst, "type", "")[:1].upper() not in _MACHINE_VARIABLES


def _on_body(inst: "Instrument", host: "Unit", face: str, point: Point) -> Point:
    """Return a point on a face of a balloon host's box, moved onto its body.

    Parameters
    ----------
    inst : Instrument
        Balloon hung from ``host``.
    host : Unit
        Placed unit.
    face : str
        ``"N"``, ``"S"``, ``"E"`` or ``"W"``.
    point : Point
        Point on that face of the unit's box.

    Returns
    -------
    Point
        The point on the same face of the host's body, clear of its
        supports, manholes and sockets, and of every other part where
        the balloon senses the fluid (:func:`senses_fluid`).
    """
    from pandid.portgeom import body_box

    x0, y0, x1, y1 = body_box(host, host.frame, bare=senses_fluid(inst))
    x, y = point
    return {"W": (x0, y), "E": (x1, y), "N": (x, y0), "S": (x, y1)}[face.upper()]


def tap_points(inst: "Instrument") -> list[Point]:
    """Return where a balloon's ``taps=`` meet the face of its host's body.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    list[Point]
        Both taps, upper or left first; empty without ``taps=`` or a
        placed unit host.
    """
    from pandid.portgeom import body_box
    from pandid.streams import Stream

    host, taps = inst.host, getattr(inst, "taps", None)
    if taps is None or host is None or isinstance(host, Stream) or host.frame is None:
        return []
    # Fractions of the bare body, as the wall the taps are checked on.
    x0, y0, x1, y1 = body_box(host, host.frame, bare=senses_fluid(inst))
    face = inst.face or "E"
    return [{"N": (x0 + t * (x1 - x0), y0), "S": (x0 + t * (x1 - x0), y1),
             "W": (x0, y0 + t * (y1 - y0)), "E": (x1, y0 + t * (y1 - y0))}[face]
            for t in taps]


def nozzle_tap(inst: "Instrument") -> Point | None:
    """Return where a tap on a nozzle a line leaves from moves to, if any.

    A balloon drawn from a face the author named taps the face's middle.
    Where a line leaves a nozzle there, the tap slides one nozzle pitch
    along the face, if that stays on the straight wall the symbol declares
    there (:func:`~pandid.portgeom.face_wall`) and off the face's other
    connected nozzles: to the side with more room, else toward the
    balloon.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    Point or None
        The moved tap point, or None if the tap stays.
    """
    from pandid.portgeom import face_point, face_wall, port_point
    from pandid.render.symbols import MIN_NOZZLE_PITCH
    from pandid.streams import Stream
    from pandid.units import _closer

    host = inst.host
    if (isinstance(host, Stream) or host is None or host.frame is None
            or not inst._face_stated or inst.relation == "near"):
        return None
    face = inst.face or "E"
    point, (nx, ny) = face_point(host, host.frame, face)
    point = _on_body(inst, host, face, point)
    nozzles = [port_point(host, host.frame, name) for name, port in host.ports.items()
               if port.stream is not None or _closer(port) is not None]
    wall = face_wall(host, host.frame, face)
    if wall is None or not any(math.dist(point, n) < 0.5 for n in nozzles):
        return None
    along = 1 if face in ("W", "E") else 0
    f = inst.frame
    lean = 0.0 if f is None else (f.cx - point[0]) * -ny + (f.cy - point[1]) * nx
    sides = [(point[0] - sign * ny * MIN_NOZZLE_PITCH, point[1] + sign * nx * MIN_NOZZLE_PITCH)
             for sign in (1, -1)]
    room = [(min(MIN_NOZZLE_PITCH, *(math.dist(q, n) for n in nozzles)), sign * lean, q)
            for sign, q in zip((1, -1), sides) if wall[0] <= q[along] <= wall[1]]
    best = max(room, default=None)
    return best[2] if best is not None and best[0] >= 0.5 else None


def free_face(inst: "Instrument") -> str | None:
    """Return the face a balloon takes off E, if any.

    It takes one only while its sheet's ``_free_faces`` is set, with no
    face stated, on equipment that is not itself a balloon.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    str or None
        That face, or ``None`` if the balloon keeps its own.
    """
    from pandid.streams import Stream

    host, fs = inst.host, inst.flowsheet
    if (fs is None or not fs._free_faces or inst._face_stated or host is None
            or isinstance(host, Stream) or is_attached(host) or host.frame is None):
        return None
    face = _free_face(host)
    return None if face == "E" else face


def _free_face(host: "Unit") -> str:
    """Return the face an unfaced balloon hangs from.

    This is E, unless a line leaves E; then it is the first of N, S
    and W that no line leaves, that has a process nozzle at its middle,
    and whose middle no end fitting closes.

    Parameters
    ----------
    host : Unit
        Placed unit a balloon hangs from.

    Returns
    -------
    str
        That face, or ``"E"`` if none qualifies.
    """
    from pandid.portgeom import face_point, resolve_port
    from pandid.units import _closer

    at = {name: resolve_port(host, host.frame, name) for name in host.ports}
    used = {at[name].face for name, port in host.ports.items() if port.stream is not None}
    process = [at[name].point for name, port in host.ports.items()
               if port.role != "signal" and port.role not in SHAFT_ROLES]
    closed = [at[name].point for name, port in host.ports.items() if _closer(port) is not None]
    for face in "NSW" if "E" in used else "":
        middle = face_point(host, host.frame, face)[0]
        if (face not in used and any(math.dist(point, middle) < 0.5 for point in process)
                and not any(math.dist(point, middle) < 0.5 for point in closed)):
            return face
    return "E"


def _intrusion(a: Box, b: Box, gap: float) -> float:
    """Return the overlap area of two boxes grown by a gap.

    Parameters
    ----------
    a : Box
        First box.
    b : Box
        Second box.
    gap : float
        Growth added to each overlap extent.

    Returns
    -------
    float
        Overlap area, or 0.
    """
    wide = min(a[2], b[2]) - max(a[0], b[0]) + gap
    tall = min(a[3], b[3]) - max(a[1], b[1]) + gap
    return max(0.0, wide) * max(0.0, tall)


def _nozzle_keepouts(fs: "Flowsheet", *, margin: float = 0.0,
                     skip: "Collection[Unit]" = ()) -> list[Box]:
    """Return the escape strips at unattached units' connected or closed nozzles.

    Parameters
    ----------
    fs : Flowsheet
        Sheet to read.
    margin : float, optional
        Growth on every side of each strip.
    skip : collection of Unit, optional
        Units whose nozzles get no strip.

    Returns
    -------
    list[Box]
        One strip per connected or closed nozzle.
    """
    from pandid.portgeom import COMPASS, port_anchor
    from pandid.units import EndFitting

    closed = {id(u.on) for u in fs.units if isinstance(u, EndFitting)}
    out: list[Box] = []
    for u in fs.units:
        if u.frame is None or is_attached(u) or u in skip:
            continue
        for name, port in u.ports.items():
            if port.stream is None and id(port) not in closed:
                continue
            ax, ay, facing = port_anchor(u, u.frame, name)
            dx, dy = COMPASS[facing]
            bx, by = ax + MIN_ESCAPE * dx, ay + MIN_ESCAPE * dy
            out.append((min(ax, bx) - margin, min(ay, by) - margin,
                        max(ax, bx) + margin, max(ay, by) + margin))
    return out


def _branch_angles(requested: float) -> list[float]:
    """Return the branch angles to try, nearest the request first.

    Parameters
    ----------
    requested : float
        Requested branch angle, in degrees.

    Returns
    -------
    list[float]
        Angles in the order to try.
    """
    floor = math.sin(math.radians(MIN_BRANCH))
    angles = [requested]
    for k in range(1, int(SWEEP_LIMIT // SWEEP_STEP) + 1):
        for swing in (k * SWEEP_STEP, -k * SWEEP_STEP):
            angle = requested + swing
            if abs(math.sin(math.radians(angle))) >= floor:
                angles.append(angle)
    return angles


def _standoff_box(tap: Point, ref: Point, distance: float, angle: float,
                  w: float, h: float) -> Box:
    """Return the box of a balloon hung from a tap.

    Parameters
    ----------
    tap : Point
        Tap point on the host.
    ref : Point
        Host's reference direction.
    distance : float
        Standoff from the tap to the balloon centre.
    angle : float
        Branch angle from ``ref``, anticlockwise.
    w : float
        Balloon width.
    h : float
        Balloon height.

    Returns
    -------
    Box
        Balloon box as ``(x0, y0, x1, y1)``.
    """
    ux, uy = _rotate_ccw(ref[0], ref[1], angle)
    cx, cy = tap[0] + ux * distance, tap[1] + uy * distance
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def pinned_axes(fs: "Flowsheet | None") -> tuple[bool, bool]:
    """Return the axes balloons keep to the sheet on: x, and y.

    Parameters
    ----------
    fs : Flowsheet or None
        Sheet to read.

    Returns
    -------
    tuple[bool, bool]
        While route() keeps balloons on the sheet, whether any unit has
        an ``x`` pin, and whether any has a ``y`` pin; both False
        otherwise or without a sheet.
    """
    if fs is None or not fs._on_sheet:
        return False, False
    pins = [u._pin for u in fs.units if u._pin is not None]
    return any(p.x is not None for p in pins), any(p.y is not None for p in pins)


def _clear_standoff(inst: "Instrument", tap: Point, ref: Point,
                    w: float, h: float,
                    obstacles: list[Box],
                    keepouts: list[Box],
                    runs: tuple[Box, ...] = (),
                    clearance: float = TOUCHING) -> tuple[float, float]:
    """Return the distance and angle to hang a balloon at.

    A balloon whose requested box straddles its stream tap keeps it. No
    candidate's box, moved to the balloon's pin, may come within
    ``clearance`` of ``runs``, or reach past the sheet's top or left edge
    on an axis :func:`pinned_axes` names.

    Parameters
    ----------
    inst : Instrument
        Balloon to place.
    tap : Point
        Tap point on the host.
    ref : Point
        Host's reference direction.
    w : float
        Balloon width.
    h : float
        Balloon height.
    obstacles : list[Box]
        Boxes each candidate is tested against.
    keepouts : list[Box]
        Boxes a moved candidate is also tested against.
    runs : tuple[Box, ...], optional
        Runs to keep off, each as a flat box.
    clearance : float, optional
        Gap kept from ``runs``.

    Returns
    -------
    tuple[float, float]
        First clear standoff and angle, else the least crowded.
    """
    from pandid.streams import Stream

    on_a_line = isinstance(inst.host, Stream)
    pin = inst.pin_
    pinned = pinned_axes(inst.flowsheet)
    angles = _branch_angles(inst.angle)
    asked = (inst.offset, inst.angle)
    fallback, least = asked, None
    for ring in range(STANDOFF_STEPS + 1):
        distance = inst.offset + ring * STANDOFF_STEP
        for angle in angles:
            box = _standoff_box(tap, ref, distance, angle, w, h)
            if (distance, angle) == asked:
                if (on_a_line and box[0] <= tap[0] <= box[2]
                        and box[1] <= tap[1] <= box[3]):
                    return asked
                gap, against = -TOUCHING, obstacles
            else:
                gap, against = RESOLVED_CLEARANCE, obstacles + keepouts
            x0 = box[0] if pin is None or pin.x is None else float(pin.x)
            y0 = box[1] if pin is None or pin.y is None else float(pin.y)
            drawn = (x0, y0, x0 + w, y0 + h)
            off = (pinned[0] and x0 < 0.0) or (pinned[1] and y0 < 0.0)
            if not (off or any(_intrusion(box, o, gap) > 0.0 for o in against)
                    or any(_intrusion(drawn, r, clearance) > 0.0 for r in runs)):
                return distance, angle
            # Rank fallbacks by the overlap validation reports, any on the
            # sheet first.
            crowding = sum(_intrusion(box, o, -TOUCHING) for o in obstacles) + (1e9 if off else 0.0)
            if least is None or crowding < least:
                fallback, least = (distance, angle), crowding
    return fallback


def _tapped_stream(unit: "Unit") -> "Stream | None":
    """Return the stream at the end of a balloon's chain of hosts.

    Parameters
    ----------
    unit : Unit
        Unit to follow.

    Returns
    -------
    Stream or None
        Stream the chain taps, or None if it ends on a unit or loops.
    """
    from pandid.streams import Stream

    host, seen = getattr(unit, "host", None), set()
    while host is not None and not isinstance(host, Stream) and id(host) not in seen:
        seen.add(id(host))
        host = getattr(host, "host", None)
    return host if isinstance(host, Stream) else None


def _chained(unit: "Unit") -> bool:
    """Return whether a unit hangs from a balloon whose chain taps a line.

    Parameters
    ----------
    unit : Unit
        Unit to test.

    Returns
    -------
    bool
        True for a balloon hung from another balloon on a line.
    """
    from pandid.streams import Stream

    host = getattr(unit, "host", None)
    return host is not None and not isinstance(host, Stream) and _tapped_stream(unit) is not None


def _tapped_runs(inst: "Instrument") -> tuple[Box, ...]:
    """Return the runs of the line a balloon hung from a unit taps.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    tuple[Box, ...]
        Each straight run as a flat box; ``()`` for a balloon hung from
        the line itself, a chain that taps no line, or a slanted line.
    """
    from pandid.routing.astar import committed_segments

    stream = _tapped_stream(inst)
    if stream is None or inst.host is stream:
        return ()
    try:
        segments = committed_segments(logical_stream_path(stream))
    except ValueError:  # an undrawn or slanted line has no runs to keep off
        return ()
    return tuple((lo, fixed, hi, fixed) if axis == "h" else (fixed, lo, fixed, hi)
                 for axis, fixed, lo, hi in segments)


def _leader_runs(inst: "Instrument") -> tuple[Box, ...]:
    """Return the runs of the tap line drawn to the balloon a balloon hangs from.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    tuple[Box, ...]
        Each run as a flat box; ``()`` if its host draws no tap line.
    """
    from pandid.render.svg import tap_lines, tap_route

    fs = inst.flowsheet
    for host, tap, centre in tap_lines(fs) if fs is not None else ():
        if host is inst.host:
            points = tap_route(host, tap, centre)
            return tuple((min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
                         for a, b in zip(points, points[1:]))
    return ()


def on_leader(fs: "Flowsheet") -> bool:
    """Return whether a balloon is drawn across the tap line of its host.

    Parameters
    ----------
    fs : Flowsheet
        Routed sheet.

    Returns
    -------
    bool
        True if a balloon hung from a balloon covers that balloon's tap
        line.
    """
    from pandid.layout.conflicts import segment_crosses_box
    from pandid.portgeom import unit_box
    from pandid.render.svg import tap_lines, tap_route

    for host, tap, centre in tap_lines(fs):
        points = tap_route(host, tap, centre)
        for u in fs.units:
            if getattr(u, "host", None) is host and u.frame is not None and any(
                    segment_crosses_box(a, b, unit_box(u, u.frame))
                    for a, b in zip(points, points[1:])):
                return True
    return False


def _attachment(inst: "Instrument") -> tuple:
    """Return what a balloon's attachment states.

    Parameters
    ----------
    inst : Instrument
        Attached balloon.

    Returns
    -------
    tuple
        Its host, ``at`` and whether it was stated, face and whether it
        was stated, ``offset``, ``angle`` and ``relation``.
    """
    return (id(inst.host), inst.at, inst._at_stated, inst.face, inst._face_stated, inst.offset,
            inst.angle, inst.relation)


def _typed_boxes(fs: "Flowsheet", units: "list[Unit]") -> dict[int, Box]:
    """Return the boxes of the balloons held where a via() line met them.

    Parameters
    ----------
    fs : Flowsheet
        Sheet being placed.
    units : list[Unit]
        Balloons to read.

    Returns
    -------
    dict[int, Box]
        Each held balloon's box at its held corner, by ``id()``.
    """
    from pandid.portgeom import resolve_size

    out = {}
    for u in units:
        corner = fs._typed_at.get(id(u))
        if corner is not None:
            w, h = resolve_size(u)
            out[id(u)] = (corner[0], corner[1], corner[0] + w, corner[1] + h)
    return out


def place_attached(fs: "Flowsheet") -> bool:
    """Place attached balloons and return whether any moved.

    Each balloon keeps off the runs between the points of every
    ``via()`` line that does not end at it. A balloon held where a
    ``via()`` line met it stays there, and no other balloon is placed
    over it or over a balloon pinned on both axes. A controller route() hung beside
    the valve it drives stays there while its attachment and that valve
    are unchanged. Balloons left unplaced are recorded in
    ``fs.unplaced_instruments``.

    Parameters
    ----------
    fs : Flowsheet
        Sheet with placed process units.

    Returns
    -------
    bool
        True if any balloon is newly placed or moved by over 0.01.
    """
    from pandid.geometry import Frame
    from pandid.layout.control import _actuator_box, _hangs_beside
    from pandid.layout.halo import fixed_balloons
    from pandid.portgeom import resolve_size, unit_box

    moved = False
    # Start from placed unattached units; add each balloon once placed.
    obstacles = [unit_box(u, u.frame) for u in fs.units
                 if u.frame is not None and not is_attached(u)]
    mounted = fs._mounted_layout
    keepouts = _nozzle_keepouts(fs, margin=RESOLVED_CLEARANCE if mounted else 0.0)
    # Runs between the points of each line drawn by hand, with the units
    # it joins.
    held = [((s.source.owner, s.dest.owner),
             (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])))
            for s in fs.streams if s.route is not None and s.route.manual
            for a, b in zip(s.route.waypoints, s.route.waypoints[1:])]
    # Place a host before whatever hangs on it.
    pending = [u for u in fs.units if is_attached(u)]
    typed = _typed_boxes(fs, pending)
    obstacles += fixed_balloons(fs, {})
    while pending:
        progressed = False
        for inst in list(pending):
            if inst.host in pending:
                continue
            anchor = _anchor(inst)
            if anchor is None:
                continue
            (tx, ty), ref = anchor
            w, h = resolve_size(inst)
            runs = _tapped_runs(inst) if fs._keep_clear else ()
            fs._kept_clear = fs._kept_clear or bool(runs)
            clearance = fs._keep_clear
            if fs._off_leaders:
                runs += _leader_runs(inst)
                clearance = max(clearance, TOUCHING)
            mine = tuple(run for ends, run in held if inst not in ends)
            if mine:
                runs += mine
                clearance = max(clearance, TOUCHING)
            beside = fs._beside.get(id(inst))
            valve = (_hangs_beside(fs, inst)
                     if beside is not None and beside[1] == _attachment(inst) else None)
            if id(inst) in typed:
                cx, cy = typed[id(inst)][:2]
            elif beside is not None and valve is not None:
                # Stay where route() hung it off the valve it drives.
                cx, cy, _, _ = _actuator_box(valve, beside[0], w, h)
            else:
                distance, angle = _clear_standoff(
                    inst, (tx, ty), ref, w, h,
                    obstacles + keepouts if mounted else obstacles,
                    [] if mounted else keepouts, runs, clearance)
                ux, uy = _rotate_ccw(ref[0], ref[1], angle)
                cx, cy = tx + ux * distance - w / 2, ty + uy * distance - h / 2
            # An absolute pin replaces the standoff on its axis.
            pin = inst.pin_
            if pin is not None:
                cx = cx if pin.x is None else float(pin.x)
                cy = cy if pin.y is None else float(pin.y)
            obstacles.append((cx, cy, cx + w, cy + h))
            old = inst.frame
            if old is None or abs(old.x - cx) > 0.01 or abs(old.y - cy) > 0.01:
                moved = True
            inst.frame = Frame(
                x=cx, y=cy, w=w, h=h, label_pos="center",
                orientation=pin.orientation if pin else 0.0,
                mirrored=pin.mirrored if pin else False,
                mirror_y=pin.mirror_y if pin else False,
                # Keep the faces already chosen.
                port_faces=dict(old.port_faces) if old is not None else {},
            )
            if id(inst) in typed:
                inst.frame.port_faces = dict(fs._typed_at[id(inst)][2])
            inst.tap = (tx, ty)
            pending.remove(inst)
            progressed = True
        if not progressed:
            # The rest have no tap point or hang on each other.
            break
    fs.unplaced_instruments = list(pending)
    return moved
