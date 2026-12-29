"""Validate a flowsheet's model and drawn geometry.

An error is a contradiction a render refuses; a warning is a valid
but imperfect drawing, collected on ``fs.warnings``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from itertools import count
from string import Formatter
from typing import TYPE_CHECKING

from pandid._checks import suggest
from pandid.layout.conflicts import (_BODY_TOL, _SQUARE_TOL, bounds, boxes_overlap,
                                     polyline_crosses_box, segment_crosses_box)
from pandid.portgeom import COMPASS
from pandid.routing.visibility import EDGE_TOL as _EDGE_TOL
from pandid.streams import line_name

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pandid.flowsheet import Flowsheet
    from pandid.render.symbols import Overlay
    from pandid.streams import Stream

_TOL = 1.0  # tolerance in px

#: Distance in px a drawn coordinate may sit from its pin.
_PIN_TOL = 0.05

#: ``mirrored=`` spelling of each ``(mirrored, mirror_y)`` pair.
_MIRRORED = {(False, False): "False", (True, False): "True",
             (False, True): '"y"', (True, True): '"xy"'}

#: ``(kind, variant)`` pairs whose nozzles step in height by design.
OFFSET_BY_DESIGN = frozenset({
    ("reducer", "eccentric"),
})

#: ``(group, name)`` of round parts that a stretched body distorts.
ROUND_PARTS = frozenset({
    (20, "motor"),
})

#: Fraction a :data:`ROUND_PARTS` symbol may depart from its aspect.
_ASPECT_TOL = 0.02

#: Order of control-function letters in a tag (ISO 15519-2 5.2.4).
CONTROL_FUNCTION_SEQUENCE = "IRCSMZA"


@dataclass(frozen=True)
class Issue:
    """A single validation finding.

    Attributes
    ----------
    severity : str
        ``"error"`` or ``"warning"``.
    code : str
        Short kebab-case category.
    message : str
        Human-readable description.
    """
    severity: str
    code: str
    message: str

    def __str__(self) -> str:
        """Return ``[severity] code: message``.

        Returns
        -------
        str
            Formatted finding.
        """
        return f"[{self.severity}] {self.code}: {self.message}"


def _seat(u) -> str:
    """Return the sentence saying a seated end fitting moves with its host.

    Parameters
    ----------
    u : Unit
        Unit to describe.

    Returns
    -------
    str
        The sentence and a space, or ``""`` for any other unit.
    """
    on = getattr(u, "on", None)
    return "" if on is None else (
        f"{u.name} is drawn on {on.owner.name}.{on.name} and moves with {on.owner.name}. ")


def _placer(u):
    """Return the unit whose placement moves ``u``: a seated fitting's host.

    Parameters
    ----------
    u : Unit
        Unit to move.

    Returns
    -------
    Unit
        The fitting's host, else ``u``.
    """
    on = getattr(u, "on", None)
    return u if on is None else on.owner


def _pin_call(u) -> str:
    """Return the ``pin()`` call that moves a unit.

    Parameters
    ----------
    u : Unit
        Unit to move.

    Returns
    -------
    str
        Call text for the axes ``u`` is pinned on, or ``x`` and ``y``
        when it is pinned on neither, naming the port each axis is
        pinned by, or ``port=None`` for a flag pinned by its corner.
    """
    from pandid.units import _Boundary

    u = _placer(u)
    pin = u.pin_
    hosted = getattr(u, "host", None) is not None
    # Name each pinned axis by the field that places it, x= or y= on a balloon.
    axes = []
    for px, grid in (("x", "col"), ("y", "row")):
        if pin is not None and getattr(pin, px) is not None:
            axes.append(px)
        elif pin is not None and getattr(pin, grid) is not None:
            axes.append(px if hosted else grid)
    ports = getattr(u, "_pin_ports", None) or {}
    calls: dict[str, list[str]] = {}
    for axis in axes or ["x", "y"]:
        absolute = pin is not None and axis in ("x", "y") and getattr(pin, axis) is not None
        port = ports.get(axis) if absolute else None
        # A flag's pin() places its port unless told port=None.
        spelled = (f"port={port!r}, " if port is not None
                   else "port=None, " if absolute and isinstance(u, _Boundary) else "")
        calls.setdefault(spelled, []).append(f"{axis}=...")
    return " and ".join(f"call .pin({spelled}{', '.join(args)}) on {u.name}"
                        for spelled, args in calls.items())


def _corner_pin(u, *args: str) -> str:
    """Return the ``pin()`` call that places a unit by its box's corner.

    Parameters
    ----------
    u : Unit
        Unit to place.
    *args : str
        Coordinate arguments of the call.

    Returns
    -------
    str
        Call text, with ``port=None`` on a flag.
    """
    from pandid.units import _Boundary

    return f"{u.name}.pin({', '.join((*('port=None',) * isinstance(u, _Boundary), *args))})"


def _redraw_cure(goal: str, *lines: "Stream") -> str:
    """Return a sentence naming the call that redraws one of some lines.

    ``via()`` refuses a line's handle once a device splits the line; where
    it refuses every line given, the advice is to move a unit.

    Parameters
    ----------
    goal : str
        What the call is for, starting ``so that``.
    *lines : Stream
        Lines of which any may be redrawn.

    Returns
    -------
    str
        Sentence without its full stop.
    """
    free = [s for s in lines if not s._logical_segments]
    if not free:
        return f"Move a unit {'it joins' if len(lines) == 1 else 'on either'} with pin() {goal}"
    which = ("it" if len(lines) == 1 else "either" if len(free) == len(lines)
             else line_name(free[0]))
    return f"Draw {which} with via() {goal}"


def _low_row_pins(placed: list) -> list["Issue"]:
    """Return a warning for each row pin drawn lower than its number allows.

    Rows count from 0 at the top of a column, or from its lowest pinned
    row if that is negative; a unit without a row pin takes any row left.

    Parameters
    ----------
    placed : list[Unit]
        Units with a frame.

    Returns
    -------
    list[Issue]
        ``pin-not-honored`` for each unit, pinned by ``row`` and by
        neither ``x`` nor ``y``, drawn below more units of its column
        than the rows above its own hold.
    """
    columns: dict[int, list] = {}
    for u in placed:
        if u.kind != "instrument" and u.frame.col is not None and getattr(u._pin, "x", None) is None:
            columns.setdefault(u.frame.col, []).append(u)
    out = []
    for column in columns.values():
        rows = {u: u._pin.row for u in column if u._pin is not None and u._pin.row is not None}
        for u, row in rows.items():
            if u._pin.y is not None or u.frame.row != row:
                continue
            room = row - min(0, *rows.values()) - len({r for r in rows.values() if r < row})
            above = sorted((v for v in column if v not in rows and v.frame.cy < u.frame.cy),
                           key=lambda v: v.frame.y)
            if len(above) <= room:
                continue
            fixed = next((v for v in above[room:] if getattr(v._pin, "y", None) is not None), None)
            if fixed is not None:
                cure = (f"{fixed.name} is pinned by y, so place {u.name} by y too: call "
                        f"{_corner_pin(u, 'y=...')}, above {fixed.name} at y={fixed.frame.y:g}")
            else:
                below = (r for r in count(row + 1) if r not in rows.values())
                calls = [f"{v.name}.pin(row={r})" for v, r in zip(above[room:], below)]
                cure = (f"row= orders only the units pinned by row, so pin what goes below it "
                        f"by row too: call {_and(calls)}")
            out.append(Issue(
                "warning", "pin-not-honored",
                f"{u.name} was pinned row={row}{', the top of its column,' if not row else ''} "
                f"and is drawn below {_and([v.name for v in above])}. {cure}"))
    return out


def _overlap_cure(a, b) -> str:
    """Return a sentence naming the call that clears an overlap.

    Parameters
    ----------
    a, b : Unit
        The two overlapping units.

    Returns
    -------
    str
        Advice naming a ``pin()``, ``attach()`` or placement call.
    """
    from pandid.streams import Stream

    if _placer(a) is _placer(b):
        host = _placer(a).name
        return (f"{_seat(a)}{_seat(b)}No pin parts them, since both move with {host}: give "
                f"{host} more room between its nozzles, as a larger width= or height=")
    if _placer(a) is not a or _placer(b) is not b:
        return _seat(a) + _seat(b) + _overlap_cure(_placer(a), _placer(b))

    def pinned(u) -> bool:
        """Return whether a unit is pinned on an axis that places it.

        Parameters
        ----------
        u : Unit
            Unit to test.

        Returns
        -------
        bool
            Whether ``u`` has a pin that places it.
        """
        pin = u.pin_
        axes = ("x", "y") if getattr(u, "host", None) is not None else ("col", "row", "x", "y")
        return pin is not None and any(getattr(pin, f) is not None for f in axes)

    for u, other in ((b, a), (a, b)):
        host = getattr(u, "host", None)
        if host is None or pinned(u):
            continue
        stream = isinstance(host, Stream)
        key = "at" if stream else "face"
        where = (f"how far along {host.name} it taps, 0 to 1 (now {u.at:g})" if stream else
                 f"the face of {host.name} it sits by, 'N', 'S', 'E' or 'W' (now {u.face!r})")
        kept = ((f", angle={u.angle!r}" if u.angle != 90.0 else "")
                + (f", relation={u.relation!r}" if u.relation != "sensing" else ""))
        pin = u.pin_
        fields = [f for f in ("col", "row") if pin is not None and getattr(pin, f) is not None]
        moves = ["x" if f == "col" else "y" for f in fields]
        grid = (f". Its {' and '.join(f + '=' for f in fields)} pin does not move an "
                f"attached balloon; {'an' if moves[0] == 'x' else 'a'} "
                f"{' and '.join(m + '=' for m in moves)} pin does: {_pin_call(u)}"
                if fields else "")
        on = line_name(host) if stream else host.name
        return (f"{u.name} hangs off {on}, so say where on it: {key}= is "
                f"{where}, and offset= how far it stands off (now {u.offset:g}). "
                f"Change them on add_instrument(), or call .attach(<the {host.name} "
                f"{'stream' if stream else 'unit'}>, {key}=..., offset=...{kept}) on "
                f"{u.name}{grid}")
    if pinned(a) and pinned(b):
        return f"Both are pinned, so move one pin clear of the other: {_pin_call(b)}"
    for u, other in ((b, a), (a, b)):
        if pinned(u):
            return f"{u.name} is pinned there, so move its pin clear of {other.name}: {_pin_call(u)}"
    return (f"Neither is pinned, so the layout placed both there. Pin one clear of "
            f"the other: {_pin_call(b)}")


def _move_cure(u) -> str:
    """Return a sentence naming the call that moves a unit off a line.

    Parameters
    ----------
    u : Unit
        Unit a line is drawn against.

    Returns
    -------
    str
        Advice naming an ``attach()`` or ``pin()`` call.
    """
    from pandid.streams import Stream

    host = getattr(u, "host", None)
    pin = u.pin_
    if host is not None and (pin is None or (pin.x is None and pin.y is None)):
        stream = isinstance(host, Stream)
        key = "at" if stream else "face"
        now = f"{u.at:g}" if stream else repr(u.face)
        kept = ((f", angle={u.angle!r}" if u.angle != 90.0 else "")
                + (f", relation={u.relation!r}" if u.relation != "sensing" else ""))
        where = line_name(host) if stream else host.name
        return (f"{u.name} hangs off {where}, so move it with {key}= "
                f"(now {now}) and offset= (now {u.offset:g}): call .attach(<the "
                f"{host.name} {'stream' if stream else 'unit'}>, {key}=..., "
                f"offset=...{kept}) on {u.name}")
    return f"{_seat(u)}Move {_placer(u).name} clear of it: {_pin_call(u)}"


def _misread_taps(fs) -> list["Issue"]:
    """Return a warning for each tap line along a pipe or through a motor.

    Parameters
    ----------
    fs : Flowsheet
        Drawn sheet.

    Returns
    -------
    list[Issue]
        One ``tap-along-line`` for each balloon whose tap line runs along
        a process line it does not tap, and one ``tap-through-motor`` for
        each whose tap line runs through its own unit's motor.
    """
    from pandid.layout.attach import is_attached
    from pandid.layout.taps import misread_taps, open_face
    from pandid.streams import Stream

    found, seen = [], set()
    for inst, at in misread_taps(fs):
        if isinstance(at, Stream):
            code, said = "tap-along-line", (f"along stream {line_name(at)}, so it reads as "
                                            f"tapping that line")
        elif at is inst.host:
            code, said = "tap-through-motor", (f"through {at.name}'s motor, so it reads as "
                                               f"tapping the motor")
        else:
            continue
        if (id(inst), code) in seen:
            continue
        seen.add((id(inst), code))
        cure, pin, host = _move_cure(inst), inst.pin_, inst.host
        if (host is not None and not isinstance(host, Stream) and not is_attached(host)
                and not getattr(inst, "taps", None)
                and (pin is None or (pin.x is None and pin.y is None))
                and (face := open_face(inst, host))):
            kept = f", relation={inst.relation!r}" if inst.relation != "sensing" else ""
            cure = (f"{host.name}'s {face} face has room: call .attach(<the "
                    f"{host.name} unit>, face={face!r}{kept}) on {inst.name}")
        found.append(Issue("warning", code,
                           f"{inst.name}'s tap line is drawn {said}. {cure}"))
    return found


def _taps_off_wall(fs) -> list["Issue"]:
    """Return an error for each balloon whose ``taps=`` leave the placed wall.

    Parameters
    ----------
    fs : Flowsheet
        Laid-out sheet.

    Returns
    -------
    list[Issue]
        ``tap-off-wall`` errors.
    """
    from pandid.layout.attach import tap_points
    from pandid.portgeom import body_box, face_wall

    out = []
    for inst in fs.units:
        points = tap_points(inst) if getattr(inst, "taps", None) else []
        if not points:
            continue
        host, face = inst.host, inst.face or "E"
        wall = face_wall(host, host.frame, face)
        x0, y0, x1, y1 = body_box(host, host.frame, bare=True)
        along = 1 if face in ("W", "E") else 0
        start, span = (y0, y1 - y0) if along else (x0, x1 - x0)
        off = [t for t, point in zip(inst.taps, points)
               if wall is None or not wall[0] - 0.5 <= point[along] <= wall[1] + 0.5]
        if not off:
            continue
        has = ("no straight wall" if wall is None else
               f"a straight wall from {math.ceil((wall[0] - start) / span * 100) / 100:g} to "
               f"{math.floor((wall[1] - start) / span * 100) / 100:g} of the way "
               f"{'down' if along else 'across'}")
        out.append(Issue(
            "error", "tap-off-wall",
            f"{inst.name}: taps= puts {', '.join(f'{t:g}' for t in off)} off "
            f"{host.name}'s {face} face as drawn, which has {has}; give taps= in that "
            f"range, or draw {host.name} taller"))
    return out


def _over_notes(fs) -> list["Issue"]:
    """Return a warning for each thing drawn over a placed note or table.

    Parameters
    ----------
    fs : Flowsheet
        Laid-out sheet.

    Returns
    -------
    list[Issue]
        ``drawn-over-note`` for each unit, line, tag or letters beside a
        unit, package label, letter code, line number and number leader
        :func:`~pandid.layout.compact.covering` finds, naming the
        annotations it meets and what to move.
    """
    from pandid.document import TableBox
    from pandid.layout.attach import stream_path
    from pandid.layout.compact import covering, placed


    boxes = placed(fs)
    notes = [a for a in fs.annotations if getattr(a, "position", None) is not None]
    units = {u.name: u for u in fs.units}
    out = []
    for (kind, key), hit in covering(fs).items():
        met = [notes[i] for i in sorted(hit)]
        names = ["table" if isinstance(a, TableBox) else "note" for a in met]
        where = " and ".join(
            f"the {name}{f' {a.title!r}' if a.title else ''} placed at "
            f"({a.position[0]:g}, {a.position[1]:g})" for name, a in zip(names, met))
        other = f"give the {names[0]} another position=" if len(met) == 1 else (
            "give each another position=")
        verb, owner = "is drawn over", None
        if kind == "unit":
            thing, owner = key, units.get(key)
        elif kind == "line":
            named = [s for s in fs.streams if s.name == key]
            s = next((s for s in named if any(polyline_crosses_box(stream_path(s), boxes[i])
                                              for i in hit)), named[0])
            thing, verb = f"stream {line_name(s)}", "is drawn through"
        elif kind == "label":
            name, k = key
            owner = units.get(name)
            part = (("tag" if k == 0 and owner.tag else "letters") if owner is not None
                    else ("tag" if k == 0 else "reference"))
            thing = f"{name}'s {part}" if owner is not None else f"package {name}'s {part}"
        elif kind == "number":
            thing = f"stream {key}'s line number"
        elif kind == "leader":
            thing, verb = f"stream {key}'s line number leader", "is drawn through"
        else:
            thing = f"the letter code {key[1]}"
        cure = f"{_move_cure(owner)}, or {other}" if owner is not None else other[0].upper() + other[1:]
        out.append(Issue("warning", "drawn-over-note", f"{thing} {verb} {where}. {cure}"))
    return out


def _crowded_markers(fs) -> list["Issue"]:
    """Return a warning for each line marker drawn over something.

    Parameters
    ----------
    fs : Flowsheet
        Laid-out sheet.

    Returns
    -------
    list[Issue]
        ``line-marker-crowded`` for each limit, tie-in or spec break whose
        drawing meets a unit, another run of line or another marker,
        naming the first it meets and the ``at=`` that moves it.
    """
    from pandid.layout.conflicts import boxes_overlap, segment_crosses_box
    from pandid.portgeom import unit_box
    from pandid.render.line_markers import line_markers
    from pandid.route_geometry import stream_polyline


    drawn = line_markers(fs)
    if not drawn:
        return []
    units = [(u.name, unit_box(u, u.frame)) for u in fs.units if u.frame is not None]
    lines = [(s, stream_polyline(s)) for s in fs.streams
             if s.source.owner.frame is not None and s.dest.owner.frame is not None]
    out = []
    for k, m in enumerate(drawn):
        met = next((name for name, box in units if boxes_overlap(m.box, box)), None)
        if met is None:
            met = next((f"stream {line_name(s)}" for s, points in lines
                        for a, b in zip(points, points[1:])
                        if not (s is m.stream and {a, b} == {m.start, m.end})
                        and segment_crosses_box(a, b, m.box)), None)
        if met is None:
            met = next((f"the {o.marker.kind} at={o.marker.at:g} on {line_name(o.line)}"
                        for j, o in enumerate(drawn) if j != k and boxes_overlap(m.box, o.box)),
                       None)
        if met is not None:
            name, marker = m.line.name, m.marker
            texts = "".join(f", {key}={getattr(marker, key)!r}" for key in ("before", "after", "number")
                            if getattr(marker, key) is not None)
            out.append(Issue(
                "warning", "line-marker-crowded",
                f"the {marker.kind} at={marker.at:g} on {line_name(m.line)} is drawn over {met}. Mark it "
                f"elsewhere along {name}: drop it from {name}.markers and call "
                f"{name}.mark({marker.kind!r}, at=...{texts})"))
    return out


def _crowded_marks(fs) -> list["Issue"]:
    """Return a warning for each line drawn without its marks.

    Parameters
    ----------
    fs : Flowsheet
        Laid-out sheet.

    Returns
    -------
    list[Issue]
        ``line-mark-crowded`` for each traced, insulated or jacketed line
        with no straight run long enough for its marks clear of units,
        other lines, tap lines, hatches, placed annotations, line markers
        and other lines' marks.
    """
    from pandid.render.pipe_marks import MARK_END_CLEAR, MARK_GAP, MARK_LENGTH, crowded_marks


    names = {"jacket": "jacket", "tracer": "tracing", "insulation": "insulation"}
    out = []
    for line, kinds in crowded_marks(fs):
        words = [names[k] for part in kinds for k in part]
        what = ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1]
        need = len(kinds) * MARK_LENGTH + (len(kinds) - 1) * MARK_GAP + 2 * MARK_END_CLEAR
        name, many = line.name, len(words) > 1
        out.append(Issue(
            "warning", "line-mark-crowded",
            f"{line_name(line)} has no straight run {need:g} px long clear of units and other "
            f"lines for its {what} mark{'s' if many else ''}, so "
            f"{'they are' if many else 'it is'} not drawn. Lengthen a straight run of "
            f"{name}, or move the units and lines beside it apart"))
    return out


def _arrowhead_cure(u) -> str:
    """Return advice that sets a device clear of the arrowhead after it.

    A device alone on its line gets an ``at=`` that clears the
    arrowhead: on the shortest line layout would draw, or, between two
    ends pinned on both axes, on the line as drawn. Where those ends
    sit too close, the advice names the end to move. A device with
    other items on its line gets the ``at=`` bounds that keep the
    line's order, and, between pinned ends with no room inside those
    bounds, the neighbour to move.

    Parameters
    ----------
    u : Unit
        Valve or fitting drawn under the arrowhead into the nozzle it
        feeds.

    Returns
    -------
    str
        Advice naming an ``fs.add()`` call, or the unit to move.
    """
    from pandid.inline import position
    from pandid.layout.mounted import ALONG, NOZZLE_END
    from pandid.portgeom import pin_intent, port_point
    from pandid.render.svg import stream_polyline
    from pandid.render.symbols import ARROWHEAD, MIN_HEAD_CLEARANCE
    from pandid.routing.metrics import path_length


    def length(unit) -> float:
        """Return a device's length along its line, nozzle to nozzle.

        Parameters
        ----------
        unit : Unit
            Device on the line.

        Returns
        -------
        float
            Length.
        """
        return math.dist(*(port_point(unit, unit.frame, name) for name in ("inlet", "outlet")))

    entering = u.ports["inlet"].stream
    line = None if entering is None else entering._logical_root or entering
    items = [] if line is None else [s.dest.owner for s in line._logical_segments[:-1]]
    if line is None or u not in items:
        return (f"Add it on its line with an at= nearer the middle, "
                f"fs.add({u.name}, on=<line>, at=...), in place of connect()")
    segments = line._logical_segments
    source, dest = segments[0].source, segments[-1].dest
    clear = ARROWHEAD + MIN_HEAD_CLEARANCE + length(u) / 2
    # Two ends pinned on both axes hold the line at its drawn length.
    held = all(len(pin_intent(end.owner)) == 2 for end in (source, dest))
    span = (sum(path_length(stream_polyline(s)) for s in segments)
            + sum(map(length, items)))
    if items == [u]:
        need = NOZZLE_END + length(u) / 2 + clear
        if held and span < need:
            return (f"{source.owner.name} and {dest.owner.name} are pinned "
                    f"{span:.0f}px apart along {line_name(line)}, and {u.name} needs {need:.0f}px "
                    f"there to clear the arrowhead: pin {dest.owner.name} at least "
                    f"{need - span:.0f}px further from {source.owner.name} first")
        # On a free line, layout draws the line no shorter than the room
        # from its start to the device's centre.
        at = (1 - clear / span if held
              else (NOZZLE_END + length(u) / 2) / (NOZZLE_END + length(u) / 2 + clear))
        return (f"Set it further from {dest.owner.name}.{dest.name}, clear of the "
                f"arrowhead: fs.add({u.name}, on={line.name}, at={math.floor(at * 100) / 100:g})")
    k = items.index(u)
    stated = [i for i, segment in enumerate(segments[:-1]) if segment._inline_at is not None]
    below = max((i for i in stated if i < k), default=None)
    above = min((i for i in stated if i > k), default=None)
    low = 0.0 if below is None else position(segments[below]) or 0.0
    high = 1.0 if above is None else position(segments[above]) or 1.0
    lower = (f"the start of {line_name(line)}" if below is None
             else f"{items[below].name} (at={low:g})")
    upper = (f"the {dest.owner.name}.{dest.name} end" if above is None
             else f"{items[above].name} (at={high:g})")
    if held:
        lengths = [length(items[i]) for i in (below, above) if i is not None]
        room = ((high - low) * span - sum(lengths) / 2
                - (ALONG if below is not None else NOZZLE_END) - length(u) / 2 - clear)
        if room < 0:
            mover = items[below].name if below is not None else dest.owner.name
            return (f"No at= between {lower} and {upper} leaves {u.name} clear of the "
                    f"arrowhead on a line pinned at {span:.0f}px: move {mover} further "
                    f"from {upper if below is not None else source.owner.name} first")
    return (f"Set it with an at= between {lower} and {upper}, far enough from "
            f"{items[k + 1].name if k + 1 < len(items) else dest.owner.name} to clear the "
            f"arrowhead: fs.add({u.name}, on={line.name}, at=...)")


def _is_control_function(letters: str, i: int) -> bool:
    """Return whether ``letters[i]`` is a sequenced control function.

    A letter counts after the first, except the ``C`` of a ``ZSC`` tag.

    Parameters
    ----------
    letters : str
        Functional letters of a tag.
    i : int
        Index of the letter to test.

    Returns
    -------
    bool
        Whether the letter is sequenced.
    """
    c = letters[i].upper()
    if i == 0 or c not in CONTROL_FUNCTION_SEQUENCE:
        return False
    return not (c == "C" and letters[0].upper() == "Z"
                and letters[i - 1].upper() == "S")


def _in_sequence(letters: str) -> str:
    """Return a tag with its control-function letters reordered.

    Parameters
    ----------
    letters : str
        Functional letters of a tag.

    Returns
    -------
    str
        Letters with the control functions in sequence.
    """
    ordered = iter(sorted((c for i, c in enumerate(letters) if _is_control_function(letters, i)),
                          key=lambda c: CONTROL_FUNCTION_SEQUENCE.index(c.upper())))
    return "".join(
        next(ordered) if _is_control_function(letters, i) else c
        for i, c in enumerate(letters)
    )


def _family_stem(port_name: str) -> str | None:
    """Return the stem of a numbered port, or ``None``.

    Parameters
    ----------
    port_name : str
        Port name, such as ``"in_2"``.

    Returns
    -------
    str or None
        Stem before ``_<n>``, or ``None`` if the name is not numbered.
    """
    stem, sep, index = port_name.rpartition("_")
    return stem if sep and stem and index.isdigit() else None


def _and(names: list[str]) -> str:
    """Join names as ``"a"``, ``"a and b"`` or ``"a, b and c"``.

    Parameters
    ----------
    names : list[str]
        Names to join.

    Returns
    -------
    str
        Joined names.
    """
    return " and ".join(filter(None, [", ".join(names[:-1]), *names[-1:]]))


def _corners(pts):
    """Return a drawn path less repeats and axis-run midpoints.

    Parameters
    ----------
    pts : list[tuple[float, float]]
        Drawn path.

    Returns
    -------
    list[tuple[float, float]]
        The path less repeats and points inside a straight axis run.
    """
    out: list = []
    for p in pts:
        if out and math.dist(p, out[-1]) <= _SQUARE_TOL:
            continue
        if len(out) > 1 and any(abs(out[-2][i] - out[-1][i]) < _SQUARE_TOL
                                and abs(out[-1][i] - p[i]) < _SQUARE_TOL for i in (0, 1)):
            out.pop()
            if math.dist(p, out[-1]) <= _SQUARE_TOL:
                continue
        out.append(p)
    return out


def _pierced_end(path, ends):
    """Return the end of a run whose line is drawn through its own unit.

    Parameters
    ----------
    path : list[tuple[float, float]]
        :func:`_corners` of the drawn path, source nozzle first.
    ends : sequence
        ``(unit, port, box, face)`` per end, or ``None`` if unanchored.

    Returns
    -------
    tuple or None
        The pierced end's ``(unit, port, box, face)``, or ``None``.
    """
    last = len(path) - 2
    tips = ((0, ends[0], path[0], path[1]), (last, ends[1], path[-1], path[-2]))
    for end in ends:
        if end is None:
            continue
        clear = set()
        for k, other, nozzle, far in tips:
            if other is None or other[0] is not end[0]:
                continue
            dx, dy = COMPASS[other[3]]
            if (far[0] - nozzle[0]) * dx + (far[1] - nozzle[1]) * dy >= -_SQUARE_TOL:
                clear.add(k)
        for k in range(len(path) - 1):
            if k not in clear and segment_crosses_box(path[k], path[k + 1], end[2]):
                return end
    return None


def _along_edge(a, b, box) -> bool:
    """Return whether an orthogonal segment runs along an edge of a box.

    Parameters
    ----------
    a, b : tuple[float, float]
        Segment ends.
    box : tuple[float, float, float, float]
        Box as left, top, right, bottom.

    Returns
    -------
    bool
        True if the segment lies within :data:`_EDGE_TOL` of an edge for
        more than ``_BODY_TOL`` of that edge's length.
    """
    x0, y0, x1, y1 = box
    if abs(a[1] - b[1]) < _SQUARE_TOL:
        at, lo, hi, edges, span = a[1], min(a[0], b[0]), max(a[0], b[0]), (y0, y1), (x0, x1)
    elif abs(a[0] - b[0]) < _SQUARE_TOL:
        at, lo, hi, edges, span = a[0], min(a[1], b[1]), max(a[1], b[1]), (x0, x1), (y0, y1)
    else:
        return False
    return (any(abs(at - e) < _EDGE_TOL for e in edges)
            and min(hi, span[1]) - max(lo, span[0]) > _BODY_TOL)


def _off_elevation(su, sp, du, dp) -> tuple[float, float, bool] | None:
    """Return how far two facing E/W nozzles miss a straight run.

    ``span`` is the shorter unit's height; an offset that clears it is a
    change of elevation.

    Parameters
    ----------
    su : Unit
        Source unit.
    sp : ResolvedPort
        Source port.
    du : Unit
        Destination unit.
    dp : ResolvedPort
        Destination port.

    Returns
    -------
    tuple[float, float, bool] or None
        ``(offset, span, source_is_shorter)`` for a miss, else ``None``.
    """
    from pandid.portgeom import unit_box

    # Only E/W nozzles that face each other.
    if {sp.face, dp.face} != {"E", "W"} or (sp.face == "E") != (dp.point[0] > sp.point[0]):
        return None

    for u in (su, du):
        if (u.kind, getattr(u, "variant", "default")) in OFFSET_BY_DESIGN:
            return None

    offset = abs(dp.point[1] - sp.point[1])
    if offset <= _TOL:
        return None  # 1 px or less

    # An offset under the shorter unit's height is a miss; one that
    # clears it is a change of elevation.
    sb, db = unit_box(su, su.frame), unit_box(du, du.frame)
    sh, dh = sb[3] - sb[1], db[3] - db[1]
    span = min(sh, dh)
    return (offset, span, sh <= dh) if offset < span else None


def _drawn_part_boxes(u) -> "list[tuple[Overlay, tuple[float, float, float, float]]]":
    """Return each part drawn on a placed unit, with its box on the sheet.

    Parameters
    ----------
    u : Unit
        Placed unit.

    Returns
    -------
    list[tuple[Overlay, tuple[float, float, float, float]]]
        Each part, manholes and sockets last, and its
        ``(left, top, right, bottom)`` on the sheet.
    """
    from pandid.portgeom import _xform, symbol_to_box
    from pandid.render.symbols import default_registry, overlay_boxes
    from pandid.units import _drawn_parts

    body, parts, _, _ = _drawn_parts(u, tuple(getattr(u, "overlays", ()) or ()))
    sym, f = default_registry.for_unit(u), u.frame
    rot, mirror_x, mirror_y = _xform(f)
    placed = []
    for part, box in zip(parts, overlay_boxes(body, parts)):
        (x0, y0, w, h), (x1, y1, _, _) = (
            symbol_to_box(x, y, sym.width, sym.height, rot, mirror_x, mirror_y)
            for x, y in (box[:2], box[2:]))
        kx, ky = f.w / w, f.h / h
        placed.append((part, (f.x + min(x0, x1) * kx, f.y + min(y0, y1) * ky,
                              f.x + max(x0, x1) * kx, f.y + max(y0, y1) * ky)))
    return placed


def _wall_clashes(u) -> list[Issue]:
    """Return a placed unit's lines and parts drawn over its wall parts.

    Parameters
    ----------
    u : Unit
        Placed unit.

    Returns
    -------
    list[Issue]
        One ``wall-part-clash`` error per manhole or socket drawn over a
        part, or crossed by a line on its way into the unit.
    """
    from pandid.portgeom import resolve_port

    walls = [(part, place) for part in ("manhole", "socket")
             for place in getattr(u, f"{part}s", ())]
    if not walls:
        return []
    placed = _drawn_part_boxes(u)
    first = len(placed) - len(walls)
    drawn = [(f"the {o.name} support", box) for o, box in placed[:first]]
    drawn += [(f"the {part} at {place!r}", box)
              for (part, place), (_, box) in zip(walls, placed[first:])]
    issues = []
    for i, (name, box) in enumerate(drawn[first:]):
        issues += [Issue("error", "wall-part-clash",
                         f"{u.name}: {name} is drawn over {other}. Build {u.name} "
                         f"with them further apart along the wall")
                   for other, under in drawn[:first + i]
                   if boxes_overlap(box, under, -_TOL)]
    mine = [(part, name, box) for (part, _), (name, box) in zip(walls, drawn[first:])]
    for port_name, port in u.ports.items():
        if port.stream is None:
            continue
        stub = resolve_port(u, u.frame, port_name)
        issues += [Issue("error", "wall-part-clash",
                         f"{u.name}: the line on {port_name} meets it through {name}, so it "
                         f"reads as piped to the {part}. Build {u.name} with the {part} "
                         f"elsewhere on the wall, or take the line to another face with "
                         f"{u.name}.nozzle({port_name!r}, face)")
                   for part, name, box in mine
                   if segment_crosses_box(stub.anchor, stub.point, box)]
    return issues


def _support_crossings(u) -> list[Issue]:
    """Return a placed unit's lines drawn through its legs, brackets or rings.

    Parameters
    ----------
    u : Unit
        Placed unit.

    Returns
    -------
    list[Issue]
        One ``line-through-support`` warning per line crossing a
        support on its way into the unit.
    """
    from pandid.portgeom import resolve_port
    from pandid.render.iso_parts import SUPPORTS
    from pandid.units import _built_to_size

    # A skirt carries the bottom connections through it.
    held = {o.name for o in getattr(u, "overlays", ()) or ()} & (set(SUPPORTS) - {"skirt"})
    if not held:
        return []
    boxes = [(o.name, box) for o, box in _drawn_part_boxes(u) if o.name in held]
    issues = []
    for port_name, port in u.ports.items():
        if port.stream is None:
            continue
        stub = resolve_port(u, u.frame, port_name)
        crossed = next((name for name, box in boxes
                        if segment_crosses_box(stub.anchor, stub.point, box)), None)
        if crossed is None:
            continue
        dim = "height" if stub.face in ("W", "E") else "width"
        cure = (f"Leave {u.name}.{dim} unset so the shell grows clear of it, give a larger "
                f"{dim}, or take the line to another face with "
                f"{u.name}.nozzle({port_name!r}, face)" if _built_to_size(u) else
                f"Build {u.name} with supports= that keep clear of the line")
        issues.append(Issue(
            "warning", "line-through-support",
            f"{u.name}: the line on {port_name} runs through its {crossed} support. {cure}"))
    return issues


def model_issues(fs: "Flowsheet", *, tabulates: bool = True,
                 table: bool | None = None) -> list["Issue"]:
    """Return the findings that need no layout, errors first.

    Parameters
    ----------
    fs : Flowsheet
        Sheet to check.
    tabulates : bool, default=True
        Whether the diagram must state boundary flow rates.
    table : bool or None, optional
        Whether the render draws the stream table; ``None`` when no
        render is known.

    Returns
    -------
    list[Issue]
        Errors, then warnings.
    """
    from pandid import units
    from pandid.deprecation import findings as deprecation_findings
    from pandid.portgeom import pinned_x, pinned_y, resolve_size
    from pandid.render.svg import LABEL_POSITIONS
    from pandid.render.symbols import default_registry
    from pandid.units import Instrument, _closer

    errors: list[Issue] = []
    warnings: list[Issue] = []

    # --- deprecated API ---
    warnings.extend(deprecation_findings(fs))

    # --- pin sanity ---
    # A pinned station off the sheet is reported once, by its own position.
    grouped: set[int] = set()
    for assembly in fs._station_assemblies:
        station = assembly.station
        corner = (station.control, station.inlet.owner, station.outlet.owner)
        if not all(u._pin is not None and u._pin.x is not None and u._pin.y is not None
                   for u in corner):
            continue
        short = {axis: max((-v for m in station.members if m.pin_ is not None
                            and (v := getattr(m.pin_, axis)) is not None
                            and math.isfinite(v) and v < 0), default=0.0)
                 for axis in ("x", "y")}
        if not any(short.values()):
            continue
        at = {"x": min(pinned_x(u) for u in corner[1:]),
              "y": pinned_y(station.control, "inlet")}
        # Round a move up to a tenth, so the members land on the sheet.
        to = {axis: math.ceil(round((v + short[axis]) * 10, 6)) / 10 if short[axis]
              else round(v, 3) for axis, v in at.items()}
        tag = station.control.name
        errors.append(Issue(
            "error", "pin-out-of-bounds",
            f"valve station {tag} at x={round(at['x'], 3):g}, y={round(at['y'], 3):g} "
            f"puts members off the sheet. Move the whole station: give "
            f"add_valve_station({tag!r}, ...) x={to['x']:g}, y={to['y']:g}, the "
            f"nearest position that keeps every member on it"))
        grouped.update(id(m) for m in station.members)
    for u in fs.units:
        pin = u.pin_
        if pin is None:
            continue
        for axis, v in (("x", pin.x), ("y", pin.y)):
            if v is None:
                continue
            if not math.isfinite(v):
                errors.append(Issue("error", "pin-not-finite",
                                    f"{u.name} pinned {axis}={v!r} is not a finite number. "
                                    f"Give {axis}= in pixels: {_pin_call(u)}"))
            elif v < 0 and id(u) not in grouped:
                errors.append(Issue("error", "pin-out-of-bounds",
                                    f"{u.name} pinned {axis}={v:g} is negative (off-sheet). "
                                    f"Give {axis}= at least {-v:g} more: {_pin_call(u)}"))

    # --- a tap-end element or second tap with no tap line to draw it on ---
    for u in fs.units:
        asked = [f"{key}={value!r}" for key in ("element", "taps")
                 if (value := getattr(u, key, None)) is not None]
        if u.kind == "instrument" and asked and (
                getattr(u, "host", None) is None or getattr(u, "relation", "") == "near"):
            warnings.append(Issue(
                "warning", "tap-end-undrawn",
                f"{u.name} has {' and '.join(asked)}, drawn on the line from what it "
                f"senses, and it senses nothing, so neither is drawn. Add it with "
                f"fs.add_instrument(..., sensing=<the line or unit>)"))

    # --- a label side no renderer places ---
    for u in fs.units:
        side = getattr(u, "label_pos", None)
        # Empty means unset.
        if not side or side in LABEL_POSITIONS:
            continue
        errors.append(Issue(
            "error", "label-pos-unknown",
            f"{u.name} asks for label_pos={side!r}, which no side answers to"
            + suggest(str(side).strip().lower(), LABEL_POSITIONS)
            + f". Use one of {', '.join(LABEL_POSITIONS)}, or leave label_pos "
              f"unset and let the engine put the tag on the first face no "
              f"nozzle leaves from"))

    # --- a kind the symbol library has no artwork for ---
    # One finding per kind.
    catalogue = sorted({getattr(units, name).kind for name in units.__all__
                        if default_registry.variants(getattr(units, name).kind)})
    unknown: set[str] = set()
    for u in fs.units:
        if default_registry.variants(u.kind) or u.kind in unknown:
            continue
        unknown.add(u.kind)
        # The blank box the registry draws for it.
        blank = default_registry.get(u.kind)
        warnings.append(Issue(
            "warning", "symbol-kind-unknown",
            f"{u.name} is a {u.kind!r}, which no symbol is registered for"
            + suggest(u.kind, catalogue)
            + f"; it is drawn as a blank {blank.width:g}x{blank.height:g} box with "
              f"no ports. Register artwork for it with "
              f"default_registry.register({u.kind!r}, Symbol(...))"))

    # --- a variant the symbol library has no artwork for ---
    for u in fs.units:
        try:
            default_registry.get(u.kind, getattr(u, "variant", "default"))
        except ValueError as refused:
            errors.append(Issue("error", "variant-unknown", f"{u.name}: {refused}"))

    # --- a turned gravity-fixed symbol (ISO 15519-1 11.4.2) ---
    for u in fs.units:
        placed = u.frame if u.frame is not None else u.pin_
        turn = int(getattr(placed, "orientation", 0) or 0)
        variant = getattr(u, "variant", "default")
        # Skip a variant the registry has no artwork for.
        if not turn or variant not in default_registry.variants(u.kind):
            continue
        if not default_registry.for_unit(u).gravity_fixed:
            continue
        # Suggest the lying variant where one exists.
        lying = ("horizontal" if variant != "horizontal"
                 and "horizontal" in default_registry.variants(u.kind) else "")
        warnings.append(Issue(
            "warning", "gravity-turned",
            f"{u.name} is turned {turn}°, and a {u.kind}/{variant} works by "
            f"gravity, so ISO 15519-1:2010 11.4.2 keeps it upright. Draw it "
            f"upright with {u.name}.pin(orientation=0)"
            + (f", or lying down by building it with variant={lying!r} and no turn"
               if lying else "")))

    # --- a round mark drawn as an oval ---
    for u in fs.units:
        variant = getattr(u, "variant", "default")
        if variant not in default_registry.variants(u.kind):
            continue
        sym = default_registry.for_unit(u)
        marks = [ov for ov in sym.overlays if (ov.group, ov.name) in ROUND_PARTS]
        if not marks:
            continue
        # Compare with the natural box, swapped for a turn.
        placed = u.frame if u.frame is not None else u.pin_
        w, h = resolve_size(u, placed)
        nat_w, nat_h = sym.width, sym.height
        if int(getattr(placed, "orientation", 0) or 0) in (90, 270):
            nat_w, nat_h = nat_h, nat_w
        if min(w, h, nat_w, nat_h) <= 0:
            continue
        across, down = w / nat_w, h / nat_h
        # Each mark as drawn: its share of the body, the body's of the box.
        own_w, own_h = (h, w) if int(getattr(placed, "orientation", 0) or 0) in (90, 270) else (w, h)
        reach_x = max(1.0, *(o.x + o.w for o in sym.overlays)) - min(0.0, *(o.x for o in sym.overlays))
        reach_y = max(1.0, *(o.y + o.h for o in sym.overlays)) - min(0.0, *(o.y for o in sym.overlays))
        shapes = []
        for ov in marks:
            part = default_registry.part(ov.group, ov.name)
            drawn = (ov.w * own_w / reach_x) / (ov.h * own_h / reach_y) * part.height / part.width
            shapes.append(max(drawn, 1.0 / drawn) - 1.0)
        out_of_shape = max(shapes)
        if out_of_shape <= _ASPECT_TOL:
            continue
        # Suggest the width that fits the current height.
        fits = nat_w / nat_h * h
        iso = [default_registry.part(ov.group, ov.name).iso for ov in marks]
        named = _and([f"ISO item {p.item} {p.reg}" for p in iso])
        warnings.append(Issue(
            "warning", "symbol-out-of-aspect",
            f"{u.name} is drawn {w:g}x{h:g} on a {u.kind}/{variant} whose own box "
            f"is {nat_w:g}x{nat_h:g}, so the artwork is scaled x{across:.3f} across "
            f"and x{down:.3f} down -- {out_of_shape * 100:.0f}% out of shape. That "
            f"drawing carries {named}, a circle whose size the composition works out "
            f"from the box above, so at this one it is drawn as an oval. Give "
            f"{u.name} a box of the same shape, {u.name}.width = {fits:.4g} for the "
            f"height it has, or leave width= and height= unset and let the symbol "
            f"size itself"))

    # --- tag spelling ---
    # One finding per tag.
    spelled: set[str] = set()
    for u in fs.units:
        if not isinstance(u, Instrument) or u.tag in spelled:
            continue
        spelled.add(u.tag)
        ordered = _in_sequence(u.type)
        if ordered == u.type:
            continue
        sequence = ", ".join(CONTROL_FUNCTION_SEQUENCE[:-1]) + f", and {CONTROL_FUNCTION_SEQUENCE[-1]}"
        warnings.append(Issue(
            "warning", "letter-sequence",
            f"{u.tag} spells its control functions {u.type!r}; ISO 15519-2:2015 5.2.4 "
            f"orders them {sequence}. Write the letters as {ordered!r}"))

    # --- a counted nozzle with no line on it ---
    # One finding per numbered nozzle family.
    for u in fs.units:
        families: dict[str, list[str]] = {}
        for name in u.ports:
            stem = _family_stem(name)
            if stem is not None:
                families.setdefault(stem, []).append(name)
        for stem, members in families.items():
            # Process ports only.
            if any(u.ports[n].role == "signal" for n in members):
                continue
            # Skip a sole member the class offers under an alias, such
            # as ``Reactor.feed``.
            sole = u.ports[members[0]]
            if len(members) == 1 and any(
                name not in u.ports and not name.startswith("_") and value is sole
                for name, value in vars(u).items()
            ):
                continue
            members.sort(key=lambda member: int(member.rpartition("_")[2]))
            loose = [m for m in members
                     if u.ports[m].stream is None and _closer(u.ports[m]) is None]
            if not loose:
                continue
            n, piped = len(members), len(members) - len(loose)
            # Abbreviate an unbroken run of 3 or more as ``in_1..in_n``.
            run = [f"{stem}_{i}" for i in range(1, n + 1)]
            named = (f"{members[0]}..{members[-1]}" if n > 2 and members == run
                     else _and(members))
            it = "it" if len(loose) == 1 else "them"
            cure = (f"Connect {it}, or build {u.name} with the {piped} it uses."
                    if piped else
                    f"Connect {it}: nothing is piped to {u.name} at all.")
            warnings.append(Issue(
                "warning", "nozzle-unconnected",
                f"{_and([f'{u.name}.{m}' for m in loose])} "
                f"{'carries' if len(loose) == 1 else 'carry'} no stream. "
                f"{u.name} was built with {n} numbered "
                f"nozzle{'' if n == 1 else 's'}, {named}, and {piped} of them "
                f"{'is' if piped == 1 else 'are'} piped, so the sheet asserts "
                f"{n} connections and draws {piped}. {cure}"))

    # --- material fed to one side of an exchanger and drawn from the other ---
    # A side is a <side>_in inlet and a <side>_out outlet.
    for u in fs.units:
        sides = [(name[:-3], port, u.ports[name[:-3] + "_out"])
                 for name, port in u.ports.items()
                 if name.endswith("_in") and port.direction == "inlet"
                 and port.role != "signal" and name[:-3] + "_out" in u.ports
                 and u.ports[name[:-3] + "_out"].direction == "outlet"]
        if len(sides) != 2:
            continue
        for (a, a_in, a_out), (b, b_in, b_out) in (sides, sides[::-1]):
            if (a_in.stream is None or a_out.stream is not None
                    or b_out.stream is None or b_in.stream is not None):
                continue
            # Name the far ends of the lines as connect() was given them.
            entering = a_in.stream._logical_root or a_in.stream
            leaving = b_out.stream
            # Name a pool member by its pool, as connect() was given it.
            source, dest = (f"{p.owner.name}.{p.owner._pool_of(p.name) or p.name}"
                            for p in (entering.source, leaving._logical_to or leaving.dest))
            warnings.append(Issue(
                "warning", "exchanger-sides-crossed",
                f"{u.name} is fed at {a_in.name} and drained at {b_out.name}, with "
                f"nothing on {a_out.name} or {b_in.name}, so the material goes in on "
                f"the {a} side and comes out on the {b} side. Keep it on one side, "
                f"with the other arguments of the connect() it replaces: "
                f"fs.connect({u.name}.{a_out.name}, {dest}) in "
                f"place of the one from {u.name}.{b_out.name}, or "
                f"fs.connect({source}, {u.name}.{b_in.name}) "
                f"in place of the one to {u.name}.{a_in.name}"))

    # --- a counted number landing on a name already taken ---
    # Only names the counter chose are reported.
    counted: dict[str, list] = {}
    taken: dict[str, int] = {}
    for group in fs._stream_groups():
        # Counted unless a stream has an explicit name or line number.
        chosen = any(not s.auto_named or s.has_line_number for s in group)
        name = group[0].name
        taken[name] = taken.get(name, 0) + 1
        if not chosen:
            counted.setdefault(name, []).append(group)
    # Signal and duty lines share the counter.
    for s in fs.streams:
        if s.kind == "material":
            continue
        taken[s.name] = taken.get(s.name, 0) + 1
        if s.auto_named and not s.has_line_number:
            counted.setdefault(s.name, []).append([s])
    for name, groups in counted.items():
        if taken[name] < 2:
            continue
        # Name the ends of the first two counted runs.
        where = _and([f"{g[0].source.owner.name} to {g[-1].dest.owner.name}"
                      for g in groups[:2]])
        plural = "run" if len(groups) == 1 else "runs"
        warnings.append(Issue(
            "warning", "stream-name-reused",
            f"{taken[name]} streams answer to {name!r}, and auto-numbering "
            f"chose it for the {plural} {where}. The stream table is one column "
            f"per name, so those runs share a column and one of them is not "
            f"tabulated at all, while both are drawn with the same label. "
            f"Name the counted run yourself, connect(..., name=...), or move "
            f"the series clear of the names already in use with "
            f"Flowsheet(stream_number_start=...)"))

    # --- a title-block cell that cannot hold what it was given ---
    if fs.title_block is not None:
        from datetime import datetime

        from pandid.render.furniture import (company_overflow,
                                             title_strip_fit,
                                             undrawn_signatories)
        from pandid.render.svg import fit_issue

        tb = fs.title_block
        # Pass the fallbacks as the renderers do.
        warnings.extend(fit_issue(*found) for found in title_strip_fit(
            tb, fs.name, datetime.now().strftime("%Y-%m-%d")))

        # --- a company name that wraps out through the strip ---
        over = company_overflow(tb)
        if over is not None:
            rows, room, need = over
            warnings.append(Issue(
                "warning", "title-block-company-overflows",
                f"company={tb.company!r} wraps to {rows} lines and needs "
                f"{need:.0f} of the {room:.0f} units the strip is deep "
                f"({need / room:.1f}x), so it is drawn out through the top and "
                f"the bottom of the block. The cell breaks between words and "
                f"never inside one: shorten the name, or state the trading name "
                f"the drawing office puts on a sheet"))

        # --- a signatory the strip does not letter ---
        # A signatory with no revision row, and one the newest revision
        # overrides, are reported separately.
        unfilled = [f"{field}={value!r}"
                    for field, value, displaced in undrawn_signatories(tb)
                    if not displaced]
        overridden = [f"{field}={value!r} ({displaced} is drawn)"
                      for field, value, displaced in undrawn_signatories(tb)
                      if displaced]
        if unfilled:
            warnings.append(Issue(
                "warning", "title-block-signatory-undrawn",
                f"the title block sets {_and(unfilled)}, and the sheet draws "
                f"{'none of them' if len(unfilled) > 1 else 'it nowhere'}. "
                f"Those fields fill the BY / CHK'D / APP'D cells of the newest "
                f"revision row, and a block with no revisions has no row for "
                f"them to fill. Add the revision they signed, "
                f"revisions=[Revision('0', '<date>', '<description>')], or "
                f"name them on it directly with Revision(..., by=, checked=, "
                f"approved=)"))
        if overridden:
            warnings.append(Issue(
                "warning", "title-block-signatory-undrawn",
                f"the title block sets {_and(overridden)}, so the sheet draws "
                f"the revision's name and not the block's. The row is the more "
                f"specific claim and keeps the cell; what is left is a "
                f"block-level value on no sheet. Drop it, or take the name off "
                f"the revision and let the block fill the row"))

    runs = fs._named_runs()
    stated = [name for name, segments in runs.items()
              if any(s.properties for s in segments)]
    if tabulates and stated and table is False:
        # --- a PFD that states properties and is drawn without its table ---
        # ISO 10628-1 4.3.2 d); one finding for the sheet.
        warnings.append(Issue(
            "warning", "stream-table-undrawn",
            f"{_and(stated)} state{'s' if len(stated) == 1 else ''} "
            f"properties and the sheet is drawn without its stream table, so "
            f"none of them appears on it (ISO 10628-1:2014 4.3.2 d)). Draw "
            f"the table under the drawing with render(show_stream_table=True), "
            f"or as its own sheet with render(show_stream_table='sheet')"))
    elif tabulates and stated:
        # --- an ingoing or outgoing material with nothing to report ---
        # ISO 10628-1 4.3.2 d), on a PFD where any stream states a property.
        for name, segments in runs.items():
            if any(s.properties for s in segments):
                continue
            flags = list(dict.fromkeys(
                p.owner.name for s in segments for p in (s.source, s.dest)
                if isinstance(p.owner, units._Boundary)))
            if not flags:
                continue
            warnings.append(Issue(
                "warning", "boundary-flow-missing",
                f"{name} crosses the sheet edge at {_and(flags)} and states no "
                f"property, on a sheet whose other streams state theirs. ISO "
                f"10628-1:2014 4.3.2 d) has a process flow diagram name every "
                f"ingoing and outgoing material and state its flow rate or "
                f"quantity, so the stream table keeps this column "
                f"rather than dropping it the way it drops an empty internal "
                f"one -- and every cell in it reads '-'. Write what the line "
                f"carries, properties={{'Flow (kg/h)': ...}} on it, or state "
                f"that there is nothing to report with a blank value, which "
                f"keeps the column on purpose"))
    else:
        # --- a PFD with material crossing its edge and no table ---
        # ISO 10628-1 4.3.2 d); one finding for the sheet.
        if tabulates:
            crossed = list(dict.fromkeys(
                name for name, segments in runs.items()
                if any(isinstance(p.owner, units._Boundary)
                       for s in segments for p in (s.source, s.dest))))
            if crossed:
                warnings.append(Issue(
                    "warning", "stream-table-missing",
                    f"{_and(crossed)} cross{'es' if len(crossed) == 1 else ''} "
                    f"the sheet edge and nothing on the sheet is tabulated. "
                    f"ISO 10628-1:2014 4.3.2 d) has a process flow diagram "
                    f"name every ingoing and outgoing material and state its "
                    f"flow rate or quantity. Set properties="
                    f"{{'Flow (kg/h)': ...}} on the lines that carry one and "
                    f"render(show_stream_table=True) to report it."
                    + (" If this sheet is a P&ID, render with diagram=\"p&id\"."
                       if any(isinstance(u, Instrument) for u in fs.units) else "")))

    # --- an energy line on a PFD that draws no carrier ---
    # ISO 10628-1 4.3.2 e); the line number draws the service.
    if tabulates:
        scheme = fs.line_numbering_scheme
        # shortcut: a callable scheme is taken to draw the service; call it
        # if one turns out not to.
        numbered = callable(scheme) or any(
            field == "service" for _, field, _, _ in Formatter().parse(scheme))
        for s in fs.streams:
            if s.kind != "energy":
                continue
            given = not s.auto_named
            named_service = s.service not in (None, "")
            if named_service and (str(s.service) in s.name if given else numbered):
                continue
            # Keep every value the author gave; suggest one only for service.
            carrier = str(s.service) if named_service else "LP steam"
            keys = [] if named_service else [f"service={carrier!r}"]
            if given:
                # A given name is drawn in place of the line number.
                keys.append(f"name={f'{s.name} {carrier}'!r}")
            a, b = s.source, s.dest
            fixes = [f"fs.connect({a.owner.name}.{a.name}, {b.owner.name}.{b.name}, "
                     f"..., {', '.join(keys)})"] if keys else []
            if not (given or numbered):
                wider = f"{scheme}-{{service}}"
                fixes.append(f"Flowsheet(..., line_numbering_scheme={wider!r})")
            warnings.append(Issue(
                "warning", "energy-carrier-missing",
                f"{line_name(s)}, an energy line, does not name its energy carrier on the "
                f"sheet (ISO 10628-1:2014 4.3.2 e)). Write what it carries "
                f"into the label drawn on it, keeping the other arguments: "
                f"{' and '.join(fixes)}"))

    # --- a line-number field the line's label leaves out ---
    from pandid.flowsheet import _format_line_number, _numbered, _unused_fields

    scheme = fs.line_numbering_scheme
    for name, segments in runs.items():
        given = not all(s.auto_named for s in segments)
        # The segment a line number is formed from.
        origin = _numbered(segments)
        if not given and (callable(scheme) or origin is None):
            continue
        # Every field the author set, by field and value.
        authored = {(f, str(v)): v for s in segments for f, v in _unused_fields("", s).items()}
        # Leave an energy line's service on a PFD to energy-carrier-missing.
        typed = {key: v for key, v in authored.items()
                 if not (tabulates and segments[0].kind == "energy" and key[0] == "service")}
        carried = ({(f, str(v)) for f, v in _unused_fields("", origin).items()}
                   if origin is not None else set())
        omitted = [] if origin is None or callable(scheme) else list(_unused_fields(scheme, origin))
        undrawn = [(f, v) for (f, text), v in typed.items()
                   if (text not in name if given else (f, text) not in carried or f in omitted)]
        if not undrawn:
            continue
        # The line number the scheme, widened by the omitted fields, would
        # draw on the line without a name.
        widened = scheme if callable(scheme) else scheme + "".join(f"-{{{f}}}" for f in omitted)
        try:
            label = (_format_line_number(widened, replace(origin, name="", auto_named=True))
                     if origin is not None else "")
        except Exception:  # a scheme that cannot number this line
            label = ""
        # The line numbers the other lines draw, renumbered by a widened scheme.
        elsewhere = set()
        for other, rest in runs.items():
            first = next((s for s in rest if s.has_line_number), None)
            if other != name:
                elsewhere.add(_format_line_number(widened, first)
                          if omitted and first is not None and all(s.auto_named for s in rest)
                          else other)
        numbered = (set(authored) <= carried and all(text in label for _, text in authored)
                    and label not in elsewhere)
        it = "it" if len(undrawn) == 1 else "them"
        extra = [str(v) for (_, text), v in authored.items() if text not in name]
        them = "it" if len(extra) == 1 else "them"
        written = " ".join([name, *extra])
        free = written not in runs
        fields = _and([f"{{{f}}}" for f in omitted])
        call = f": Flowsheet(..., line_numbering_scheme={widened!r})" if omitted else ""
        fixes = []
        if given:
            if free:
                fixes.append(f"write {them} into the name: name={written!r}")
            if numbered:
                add = f" and add {fields} to line_numbering_scheme" if omitted else ""
                fixes.append(f"drop name={name!r}{add} so its line number draws {it}{call}")
            source = "the name given to connect()"
        elif numbered:
            fixes.append(f"add {fields} to the scheme, keeping its other arguments{call}")
            source = f"line_numbering_scheme {scheme!r}"
        else:
            assert origin is not None
            fixes.append("set new_line_number = True on the valve, fitting or tee where a "
                         "new line number starts")
            if free:
                fixes.append(f"name the line with {them} in one of its connect() calls: "
                             f"name={written!r}")
            source = f"its line number, formed from {line_name(origin)},"
        fix = ", or ".join(fixes)
        states = next(s for s in segments
                      if any((f, str(v)) in {(k, str(w)) for k, w in _unused_fields("", s).items()}
                             for f, v in undrawn))
        warnings.append(Issue(
            "warning", "line-field-undrawn",
            f"{line_name(states)} states {_and([f'{f}={v!r}' for f, v in undrawn])}, "
            f"which {source} does not draw." + (f" {fix[:1].upper()}{fix[1:]}" if fix else "")))

    return errors + warnings


def geometry_issues(fs: "Flowsheet", *, arrows: bool = True,
                    notes: bool = True) -> list["Issue"]:
    """Return the findings that need resolved geometry, errors first.

    Parameters
    ----------
    fs : Flowsheet
        Sheet to check.
    arrows : bool, default=True
        Whether process lines carry arrowheads.
    notes : bool, default=True
        Report what is drawn over a placed note or table.

    Returns
    -------
    list[Issue]
        Errors, then warnings.
    """
    from pandid.inline import _INLINE_KINDS
    from pandid.layout.attach import MAX_PLACEMENT_PASSES
    from pandid.portgeom import (is_anchored, pin_intent, port_faces, port_point,
                                 resolve_port, unit_box)
    from pandid.package import frame as package_frame
    from pandid.render.svg import crossings, stream_polyline, tap_lines, tap_route
    from pandid.routing.metrics import path_length
    from pandid.render.symbols import (ARROWHEAD, MIN_HEAD_CLEARANCE,
                                       MIN_NOZZLE_PITCH, default_registry,
                                       label_span, wears_arrowhead)
    from pandid.streams import SIGNAL_KINDS, Stream
    from pandid.units import Block, _seated

    errors: list[Issue] = []
    warnings: list[Issue] = []

    # --- routing settled? (recorded by route()) ---
    if not fs.route_converged:
        from pandid.layout.control import _taps_off

        stray = _taps_off(fs)
        off = [u for u in fs.units if id(u) in stray]
        result = (f"{_and([u.name for u in off])} {'is' if len(off) == 1 else 'are'} drawn "
                  f"tapping beside the line" if off else
                  "the sheet is drawn as the last pass left it")
        cures = [_move_cure(off[0])] if off else []
        which = "signal line" if any(s._logical_segments for s in fs.streams) else "line"
        cures.append(f"Keep each {which} where it is drawn with "
                     f"line.via(line.route.waypoints)")
        warnings.append(Issue(
            "warning", "route-not-settled",
            f"balloons and lines were still moving each other after {MAX_PLACEMENT_PASSES} "
            f"routing passes, so {result}. {'. Or: '.join(cures)}"))

    # --- a balloon nothing could place (recorded by layout) ---
    for u in fs.unplaced_instruments:
        # Name what is actually missing for each kind of host.
        where = (f"stream {line_name(u.host)}, which has an end nothing placed"
                 if isinstance(u.host, Stream) else
                 f"{u.host.name}, which is unplaced itself")
        errors.append(Issue(
            "error", "instrument-unplaced",
            f"{u.name} has no position on the sheet: it hangs off {where}. An "
            f"attached balloon takes its frame from its host, so a chain of "
            f"them has to end on something the layout places, and this one "
            f"closes on itself. Attach {u.name} to the line or the equipment "
            f"it reads, {u.name}.attach(<stream or unit>), or build it with no "
            f"anchor at all, which lays it out like any other unit"))

    # --- geometric checks (need resolved frames) ---
    placed = [u for u in fs.units if u.frame is not None]
    if placed:
        # Soft: a unit drawn past the sheet's top or left edge.
        for u in placed:
            past = [(edge, axis, v) for edge, axis, v in (("left", "x", u.frame.x),
                                                          ("top", "y", u.frame.y)) if v < 0]
            if past:
                where = " and ".join(f"{axis}={v:g}, past the sheet's {edge} edge"
                                     for edge, axis, v in past)
                least = " and ".join(f"{axis}= at least {getattr(_placer(u).frame, axis) - v:g}"
                                     for _, axis, v in past)
                warnings.append(Issue(
                    "warning", "unit-off-sheet",
                    f"{u.name} is drawn at {where}. {_seat(u)}Pin it on the sheet, clear "
                    f"of the units beside it: call "
                    f"{_corner_pin(_placer(u), *(f'{axis}=...' for _, axis, _ in past))} "
                    f"with {least}. If other units are pinned near that edge, pin them "
                    f"further from it instead"))
        # Soft: a placement the sheet did not honour.
        for u in placed:
            missed: list[str] = []
            for axis, (port_name, want) in pin_intent(u).items():
                drawn = (port_point(u, u.frame, port_name)[0 if axis == "x" else 1]
                         if port_name is not None else getattr(u.frame, axis))
                if abs(drawn - want) > _PIN_TOL:
                    nozzle = f".{port_name}" if port_name is not None else ""
                    missed.append(f"{u.name}{nozzle} was pinned {axis}={want:g} and is "
                                  f"drawn at {drawn:g}, {abs(drawn - want):g} away")
            # Check that a stated turn or mirror is drawn as stated.
            pin = u._pin
            if pin is not None and u._turn_stated and u.frame.orientation % 360 != pin.orientation % 360:
                missed.append(f"{u.name} was pinned orientation={pin.orientation:g} and is "
                              f"drawn at {u.frame.orientation:g}")
            reversed_in_line = ""
            if pin is not None and u._mirror_stated and (
                    (u.frame.mirrored, u.frame.mirror_y) != (pin.mirrored, pin.mirror_y)):
                stated = _MIRRORED[pin.mirrored, pin.mirror_y]
                drawn_mirror = _MIRRORED[u.frame.mirrored, u.frame.mirror_y]
                missed.append(f"{u.name} was pinned with mirrored={stated} and is "
                              f"drawn with mirrored={drawn_mirror}")
                if (u.kind in _INLINE_KINDS
                        and u.frame.orientation % 360 == pin.orientation % 360):
                    reversed_in_line = (
                        f"A device in a line is drawn with its inlet upstream, so "
                        f"{u.name} is drawn end for end. Pin it with "
                        f"mirrored={drawn_mirror} to draw it so")
                    # Offer the half turn only where every stated face survives it.
                    turned = replace(pin, orientation=(pin.orientation + 180) % 360)
                    if all(face in port_faces(u, name, turned)
                           for name, face in u._port_faces.items()):
                        reversed_in_line += (
                            f", or with orientation={turned.orientation:g} to keep "
                            f"mirrored={stated}")
            # Compare pinned col/row with the frame's, skipping an axis
            # with an absolute pin.
            for axis, absolute in (("col", "x"), ("row", "y")) if pin is not None else ():
                want, rank = getattr(pin, axis), getattr(u.frame, axis)
                if want is None or rank == want or getattr(pin, absolute) is not None:
                    continue
                missed.append(f"{u.name} was pinned {axis}={want} and is "
                              + (f"drawn in {axis}={rank}" if rank is not None
                                 else f"drawn with no {axis} of its own"))
            # Suggest what moves an attached balloon.
            cure = ("An attached balloon stands in no grid: it is placed from "
                    "its host, or from an absolute pin. Say where with "
                    f"{u.name}.pin(x=..., y=...), aim it with "
                    f"{u.name}.attach("
                    f"{'at' if isinstance(getattr(u, 'host', None), Stream) else 'face'}=..., "
                    "offset=..., angle=...), or "
                    "detach it to have it laid out like any other unit"
                    if getattr(u, "host", None) is not None else
                    reversed_in_line or
                    "The sheet has not been laid out with that pin since: call "
                    "fs.layout() and render it again")
            for said in missed:
                warnings.append(Issue("warning", "pin-not-honored", f"{said}. {cure}"))

        # Grid pins in order: a lower col is drawn further west, and a
        # lower row higher up its column.
        graded = [(u, pin) for u in placed
                  if u.kind != "instrument" and (pin := u._pin) is not None]
        for a, pa in graded:
            for b, pb in graded:
                fa, fb = a.frame, b.frame
                assert fa is not None and fb is not None
                if (pa.col is not None and pb.col is not None and pa.x is None and pb.x is None
                        and pa.col < pb.col and fa.cx >= fb.cx):
                    said = (f"{a.name} was pinned col={pa.col}, west of {b.name}'s "
                            f"col={pb.col}, and is not drawn so")
                    axis, side = "x", "left of"
                elif (pa.row is not None and pb.row is not None and pa.y is None and pb.y is None
                      and (pa.col == pb.col or notes and fa.col is not None and fa.col == fb.col
                           and pa.x is None and pb.x is None)
                      and pa.row < pb.row and fa.cy >= fb.cy):
                    said = (f"{a.name} was pinned row={pa.row}, above {b.name}'s "
                            f"row={pb.row}, and is not drawn so")
                    axis, side = "y", "above"
                else:
                    continue
                warnings.append(Issue("warning", "pin-not-honored",
                                      f"{said}. Place both by coordinate instead: call "
                                      f"{_corner_pin(a, f'{axis}=...')}, {side} "
                                      f"{_corner_pin(b, f'{axis}=...')}"))
        if notes:
            warnings += _low_row_pins(placed)

        # Hard: a line or a part drawn over a manhole or socket.
        for u in placed:
            errors += _wall_clashes(u)
            # Soft: a line through a support.
            warnings += _support_crossings(u)

        boxes = [(u, unit_box(u, u.frame)) for u in placed]
        # Only streams with both ends placed have a drawn path.
        drawn = [s for s in fs.streams if s.source.owner.frame is not None
                 and s.dest.owner.frame is not None]

        # Soft: a block name wider than its box.
        for u, box in boxes:
            if not isinstance(u, Block) or not u.tag:
                continue
            room = box[2] - box[0]
            needed = label_span(str(u.tag))
            if room + _TOL >= needed:
                continue
            warnings.append(Issue(
                "warning", "label-overruns-symbol",
                f"{u.name} letters {str(u.tag)!r} inside a box {room:g} units wide, "
                f"and the name needs {needed:g}: it is drawn about "
                f"{(needed - room) / 2:.0f} units out through each side. Widen the "
                f"block, or leave width= unset and let it size itself to the name"))

        # Hard: an anchored nozzle drawn off its unit's box.
        for u, box in boxes:
            for name in u.ports:
                if not is_anchored(u, name):
                    continue
                px, py = port_point(u, u.frame, name)
                if (box[0] - _TOL <= px <= box[2] + _TOL
                        and box[1] - _TOL <= py <= box[3] + _TOL):
                    continue
                errors.append(Issue(
                    "error", "nozzle-off-body",
                    f"{u.name}.{name} is drawn at ({px:.1f}, {py:.1f}), outside "
                    f"{u.name}'s own box ({box[0]:.1f}, {box[1]:.1f}) to "
                    f"({box[2]:.1f}, {box[3]:.1f}): a line to it stops in blank "
                    f"paper beside the symbol rather than on it. The symbol places "
                    f"this nozzle, so the drawing is what has to change -- give "
                    f"{u.name} a box the family fits in, or put the connection on "
                    f"a face with room for it"))

        # Hard: overlapping unit bodies, with the call that moves one.
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                if (boxes_overlap(boxes[i][1], boxes[j][1], -_BODY_TOL)
                        and not _seated(boxes[i][0], boxes[j][0])):
                    a, b = boxes[i][0], boxes[j][0]
                    errors.append(Issue("error", "unit-overlap",
                                        f"{a.name} and {b.name} overlap. {_overlap_cure(a, b)}"))

        # Hard: a unit inside the frame of a package it is not in.
        for pkg in fs.packages:
            frame = package_frame(pkg)
            for u, box in boxes:
                if (frame is None or _placer(u) in pkg.units
                        or not boxes_overlap(box, frame, -_BODY_TOL)):
                    continue
                cure = (_move_cure(u) if getattr(u, "host", None) is not None
                        else f"Otherwise move it out of the frame: {_pin_call(u)}")
                errors.append(Issue(
                    "error", "package-encloses",
                    f"{u.name} is drawn inside the frame of package {pkg.name} but is not "
                    f"one of its units, so the drawing puts it in the package. If it is "
                    f"part of {pkg.name}, add {u.name} to the units of "
                    f"fs.package({pkg.name!r}, [...]). {cure}"))

        # Hard: two live connections on one unit landing on one point.
        # Boundary flags are exempt.
        for u in placed:
            if type(u).ONE_NOZZLE_MANY_RUNS:
                continue
            seen: dict[tuple[float, ...], str] = {}
            for name, port in u.ports.items():
                if port.stream is None:
                    continue
                pt = tuple(round(v, 3) for v in port_point(u, u.frame, name))
                first = seen.get(pt)
                if first is None:
                    seen[pt] = name
                    continue
                # Unanchored ports share the box centre: a warning.
                anchored = is_anchored(u, name) and is_anchored(u, first)
                issue = Issue(
                    "error" if anchored else "warning", "coincident-ports",
                    f"{u.name}.{first} and {u.name}.{name} are both connected and "
                    f"both resolve to ({pt[0]}, {pt[1]})"
                    + (f". Build {u.name} with them further apart, or put one on another "
                       f"face with {u.name}.nozzle({name!r}, ...)" if anchored else
                       "; the symbol anchors no nozzle for one of them, so both fall back "
                       "to the centre of the box. Give the symbol registered for it a "
                       "place for both in ports="))
                (errors if anchored else warnings).append(issue)

        # Soft: arrowheads on one face closer than MIN_NOZZLE_PITCH.
        for u in placed if arrows else ():
            heads: dict[str, list[tuple[float, str]]] = {}
            for name, port in u.ports.items():
                s = port.stream
                # The head is at the destination end only.
                if s is None or s.dest is not port:
                    continue
                if not wears_arrowhead(s, default_registry):
                    continue
                at = resolve_port(u, u.frame, name)
                along = at.point[1] if at.face in ("E", "W") else at.point[0]
                heads.setdefault(at.face, []).append((along, name))
            for face, on_face in heads.items():
                # Take the tightest adjacent pair over 1 px and under the pitch.
                order = sorted(on_face)
                pairs = sorted((b[0] - a[0], a[1], b[1]) for a, b in zip(order, order[1:]))
                tight = next((p for p in pairs if _TOL < p[0] < MIN_NOZZLE_PITCH), None)
                if tight is None:
                    continue
                pitch, first, second = tight
                across, dim = ((u.frame.h, "height") if face in ("E", "W")
                               else (u.frame.w, "width"))
                room = math.ceil(across * MIN_NOZZLE_PITCH / pitch)
                crowd = (f", the tightest of the {len(on_face)} it carries there"
                         if len(on_face) > 2 else "")
                # Word the message for a thin gap or an overlap.
                gap = pitch - ARROWHEAD
                measured = (
                    f"which leaves {gap:.1f}px of paper between two "
                    f"{ARROWHEAD:.0f}px arrowheads -- under the "
                    f"{MIN_HEAD_CLEARANCE:.0f}px ISO 128-20:1996 4.4 asks between "
                    f"parallel lines, twice the weight this sheet draws them at"
                    if gap > 0 else
                    f"which overlaps two {ARROWHEAD:.0f}px arrowheads by "
                    f"{-gap:.1f}px, so the two heads are drawn over each other")
                # Suggest a move only where another face is offered.
                movable = [n for n in (first, second)
                           if len(port_faces(u, n, u.frame)) > 1]
                elsewhere = (f", or move {u.name}.{movable[0]} onto another face "
                             f"with nozzle()" if movable else "")
                warnings.append(Issue(
                    "warning", "nozzles-crowded",
                    f"{u.name}.{first} and {u.name}.{second} are {pitch:.1f}px apart "
                    f"on {u.name}'s {face} face{crowd}, {measured}. Give the unit a "
                    f"box with room for them, {u.name}.{dim} = {room}{elsewhere}"))

        # Soft: a route through a unit body it does not connect to, and
        # grossly indirect routes.
        hosted = [(u, box, getattr(u, "host", None)) for u, box in boxes]
        around_it = ", or draw the line round it with via()"
        for s in drawn:
            if s.route is None:
                continue
            src_u, dst_u = s.source.owner, s.dest.owner
            src = resolve_port(src_u, src_u.frame, s.source.name)
            dst = resolve_port(dst_u, dst_u.frame, s.dest.name)
            sp, dp = src.point, dst.point
            pts = [sp] + list(s.route.waypoints) + [dp]

            # Units within twice _EDGE_TOL of the line, less its ends and balloons.
            around = bounds(pts)
            close = [(u, box) for u, box, host in hosted
                     if boxes_overlap(around, box, 2 * _EDGE_TOL)
                     and not (u is src_u or u is dst_u or host is s)]
            for k in range(len(pts) - 1):
                for u, box in close:
                    if segment_crosses_box(pts[k], pts[k + 1], box):
                        warnings.append(Issue(
                            "warning", "route-crosses-unit",
                            f"stream {line_name(s)} crosses {u.name}. {_move_cure(u)}"
                            f"{'' if s._logical_segments else around_it}"))
                        break

            # Soft: a route drawn on the edge of a unit's box.
            for u, box in close:
                if any(_along_edge(a, b, box) for a, b in zip(pts, pts[1:])):
                    warnings.append(Issue(
                        "warning", "route-along-unit",
                        f"stream {line_name(s)} runs along the edge of {u.name}. "
                        f"{_move_cure(u)}{'' if s._logical_segments else around_it}"))

            # Soft: a line drawn through a unit it connects to.
            path = _corners(pts)
            ends = [(u, name, unit_box(u, u.frame), end.face) if is_anchored(u, name) else None
                    for u, name, end in ((src_u, s.source.name, src), (dst_u, s.dest.name, dst))]
            pierced = _pierced_end(path, ends) if len(path) > 1 else None
            if pierced is not None:
                u, name, _, face = pierced
                verb = "leaves from" if pierced is ends[0] else "runs to"
                cure = ("via() draws exactly the points it is given, so add the corners "
                        "that bring the line round to that face"
                        if s.route.manual else
                        f"Clear room beyond that face for the router, or put the nozzle on "
                        f"the side the line comes from: call .nozzle({name!r}, ...) on {u.name}")
                warnings.append(Issue(
                    "warning", "route-crosses-unit",
                    f"stream {line_name(s)} is drawn through {u.name}, which it {verb}. A line "
                    f"meets its own unit only at the nozzle, from beyond the face the "
                    f"nozzle is on, and {u.name}.{name} is on the {face} face. {cure}"))

            # Soft: a segment drawn on the slant (ISO 15519-1 12.1). One
            # finding per stream.
            slopes = [(a, b) for a, b in zip(pts, pts[1:])
                      if not (abs(a[0] - b[0]) < _SQUARE_TOL or abs(a[1] - b[1]) < _SQUARE_TOL)]
            if slopes:
                (x1, y1), (x2, y2) = slopes[0]
                more = ("" if len(slopes) == 1 else
                        f", the first of {len(slopes)} on it")
                # Offer the corners that do not double the line back.
                corners = [c for c in ((x1, y2), (x2, y1))
                           if all(math.dist(c, p) > _SQUARE_TOL for p in pts)]
                named = " or ".join(f"({cx:g}, {cy:g})"
                                    for cx, cy in corners or [(x1, y2), (x2, y1)])
                cure = (f"via() states the exact points the line is drawn through and "
                        f"squares nothing up, so each consecutive pair -- the two "
                        f"nozzles included -- has to share an x or a y. Add the "
                        f"corner it turns at, {named}"
                        if s.route.manual else
                        "The router draws right angles only, so this is a path "
                        "resolved against geometry that has since moved: call "
                        "fs.layout() and render the sheet again")
                warnings.append(Issue(
                    "warning", "route-diagonal",
                    f"stream {line_name(s)} is drawn on the slant, ({x1:g}, {y1:g}) to "
                    f"({x2:g}, {y2:g}){more}. ISO 15519-1:2010 12.1 has connecting "
                    f"lines oriented horizontally or vertically. {cure}"))

            length = path_length(pts)
            direct = abs(dp[0] - sp[0]) + abs(dp[1] - sp[1])
            if direct > 1 and length > 3.0 * direct:
                away = [(u, name) for u, name, end, far in ((src_u, s.source.name, src, dp),
                                                            (dst_u, s.dest.name, dst, sp))
                        if (far[0] - end.point[0]) * COMPASS[end.face][0]
                        + (far[1] - end.point[1]) * COMPASS[end.face][1] < 0
                        and len(port_faces(u, name, u.frame)) > 1]
                turn = (f", or turn the nozzle that faces away from the other end with "
                        f"{away[0][0].name}.nozzle({away[0][1]!r}, ...)" if away else "")
                warnings.append(Issue("warning", "route-detour",
                                      f"stream {line_name(s)} routes {length:.0f}px for a "
                                      f"{direct:.0f}px span ({length / direct:.1f}x). "
                                      f"{_redraw_cure('so that it takes a shorter path', s)}"
                                      f"{turn}"))

        # Soft: a balloon's tap line through a unit body other than its own.
        for inst, tap, centre in tap_lines(fs):
            route = tap_route(inst, tap, centre)
            for u, box, _ in hosted:
                if u is inst or u is getattr(inst, "host", None):
                    continue
                if polyline_crosses_box(route, box):
                    warnings.append(Issue(
                        "warning", "tap-crosses-unit",
                        f"{inst.name}'s tap line is drawn through {u.name}. "
                        f"{_move_cure(inst)}"))
                    break

        # Soft: a tap line along a pipe it does not tap, or through its own
        # unit's motor.
        if notes:
            warnings += _misread_taps(fs)

        # Hard: a process tap off the straight wall it is drawn on.
        errors += _taps_off_wall(fs)

        # Soft: a unit, line or label drawn over a note or table placed by
        # position.
        if notes:
            warnings += _over_notes(fs)

        # Soft: a line's tracing, insulation or jacket marks with no clear run.
        warnings += _crowded_marks(fs)

        # Soft: a limit, tie-in or spec break drawn over a unit, a line or
        # another marker.
        warnings += _crowded_markers(fs)

        lines = {n: stream_polyline(s) for n, s in enumerate(drawn)}

        # Soft: a valve or fitting under the arrowhead into the nozzle it feeds.
        for s, line in zip(drawn, lines.values()):
            u, dest = s.source.owner, s.dest
            gap = path_length(line)
            if (not arrows or u.kind not in _INLINE_KINDS or gap >= ARROWHEAD
                    or not wears_arrowhead(s, default_registry)):
                continue
            warnings.append(Issue(
                "warning", "valve-under-arrowhead",
                f"{u.name} is drawn {gap:.1f}px from {dest.owner.name}.{dest.name}, so the "
                f"{ARROWHEAD:.0f}px arrowhead into that nozzle reaches over it. "
                f"{_arrowhead_cure(u)}"))

        # Soft: a crossing within an arrowhead length of either line's nozzle.
        for n, _, m, x, y, _ in crossings(lines, "vertical"):
            d, k, port = min(((math.dist((x, y), lines[k][i]), k, port)
                              for k in (n, m)
                              for i, port in ((0, drawn[k].source), (-1, drawn[k].dest))),
                             key=lambda near: near[0])
            if d <= ARROWHEAD:
                warnings.append(Issue(
                    "warning", "route-crosses-near-nozzle",
                    f"stream {line_name(drawn[m if k == n else n])} crosses "
                    f"{line_name(drawn[k])} {d:.1f}px from {port.owner.name}.{port.name}, "
                    f"too close to tell from the line's end. "
                    + _redraw_cure("so that they cross further from it", drawn[n], drawn[m])))

        # Soft: a horizontal run whose ends nearly share an elevation.
        for s in drawn:
            if s.kind in SIGNAL_KINDS:
                continue
            su, du = s.source.owner, s.dest.owner
            # Only where an elevation was pinned by hand.
            if not any(getattr(u._pin, "y", None) is not None for u in (su, du)):
                continue
            src = resolve_port(su, su.frame, s.source.name)
            dst = resolve_port(du, du.frame, s.dest.name)
            near = _off_elevation(su, src, du, dst)
            if near is None:
                continue
            offset, span, at_source = near
            # Suggest pinning the shorter unit's nozzle level.
            if at_source:
                dev, port, target = su, s.source.name, dst.point[1]
            else:
                dev, port, target = du, s.dest.name, src.point[1]
            warnings.append(Issue(
                "warning", "run-off-elevation",
                f"stream {line_name(s)} joins nozzles {offset:.1f}px apart in height, "
                f"less than the {span:.0f}px {dev.name} measures, so the line has a "
                f"small step in it. Pin the nozzle level: "
                f"{dev.name}.pin(port={port!r}, y={target:g})"))

        # Soft: parallel runs closer than ISO 10628-1 5.3.2 allows.
        warnings.extend(_crowded_lines(zip(drawn, lines.values())))

    return errors + warnings


def _crowded_lines(lines: "Iterable[tuple[Stream, list[tuple[float, float]]]]"
                   ) -> list["Issue"]:
    """Return ``lines-crowded`` findings (ISO 10628-1 5.3.2).

    Parameters
    ----------
    lines : Iterable[tuple[Stream, list[tuple[float, float]]]]
        Each drawn stream and its polyline.

    Returns
    -------
    list[Issue]
        One warning per pair of streams with crowded or overlaid parallel runs.
    """
    from pandid.render.svg import _stream_rung
    from pandid.render.weights import M
    from pandid.streams import SIGNAL_KINDS

    unit_mm = 2.5 / M           # one drawing unit as a physical width
    floor_mm = 1.0              # the clause's absolute minimum

    segments = []
    for s, points in lines:
        w = _stream_rung(s.kind in SIGNAL_KINDS).width
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            if y1 == y2 and x1 != x2:
                segments.append((s, "h", min(x1, x2), max(x1, x2), y1, w))
            elif x1 == x2 and y1 != y2:
                segments.append((s, "v", min(y1, y2), max(y1, y2), x1, w))

    seen: dict = {}
    for i, (sa, axis, a_lo, a_hi, a_at, aw) in enumerate(segments):
        for sb, b_axis, b_lo, b_hi, b_at, bw in segments[i + 1:]:
            if b_axis != axis:
                continue
            gap = abs(a_at - b_at) - aw / 2 - bw / 2
            need = max(2 * max(aw, bw), floor_mm / unit_mm)
            if gap >= need - 1e-9:
                continue
            # Count only pairs that run together for more than ``need``.
            overlap = min(a_hi, b_hi) - max(a_lo, b_lo)
            if overlap <= need:
                continue
            key = tuple(sorted((id(sa), id(sb))))
            if key not in seen or gap < seen[key][0]:
                seen[key] = (gap, need, sa, sb, axis, a_at, b_at, overlap)

    out = []
    for gap, need, sa, sb, axis, a_at, b_at, overlap in sorted(seen.values(), key=lambda v: v[0]):
        a, b = line_name(sa), line_name(sb)
        where = "x" if axis == "v" else "y"
        if gap < 0:
            onto, cure = ((f"itself for {overlap:.0f}px at {where} {a_at:g}",
                           _redraw_cure("so that no run of it doubles back over another", sa))
                          if sa is sb else
                          (f"{b} for {overlap:.0f}px at {where} {a_at:g}, so the two runs read "
                           f"as one line",
                           f"{_redraw_cure('so that they part', sa, sb)}, or pin() a unit "
                           f"whose nozzle is at that {where} to another"))
            out.append(Issue("warning", "lines-crowded",
                             f"{a} is drawn on top of {onto}. {cure}"))
            continue
        out.append(Issue(
            "warning", "lines-crowded",
            f"{a} and {b} run parallel at {where} {a_at:g} and {b_at:g}, leaving "
            f"{gap:.1f}px ({gap * unit_mm:.2f} mm) of paper between them -- under "
            f"the {need:.0f}px ISO 10628-1 5.3.2 asks between parallel lines, "
            f"twice the wider of the two and never less than 1 mm. "
            + _redraw_cure("so that they run further apart", sa, sb)))
    return out


def validate(fs: "Flowsheet", *, arrows: bool = True,
             tabulates: bool = True,
             table: bool | None = None, notes: bool = True) -> list["Issue"]:
    """Return all validation issues for the flowsheet, errors first.

    Parameters
    ----------
    fs : Flowsheet
        Sheet to check.
    arrows : bool, default=True
        Passed to :func:`geometry_issues`.
    notes : bool, default=True
        Passed to :func:`geometry_issues`.
    tabulates : bool, default=True
        Passed to :func:`model_issues`.
    table : bool or None, optional
        Passed to :func:`model_issues`.

    Returns
    -------
    list[Issue]
        Errors, then warnings.
    """
    found = (model_issues(fs, tabulates=tabulates, table=table)
             + geometry_issues(fs, arrows=arrows, notes=notes))
    return ([i for i in found if i.severity == "error"]
            + [i for i in found if i.severity == "warning"])
