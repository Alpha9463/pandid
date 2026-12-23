"""Place equipment by layered graph drawing, with nozzles as ports.

Units are layered west to east along the flow, ordered in each layer to
reduce crossings, then moved up or down to line up each pipe's nozzles.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from itertools import accumulate, groupby
from typing import TYPE_CHECKING

from pandid.geometry import Frame
from pandid.layout.conflicts import boxes_overlap
from pandid.layout.halo import Pad, balloon_pads, fixed_balloons
from pandid.layout.stages import slot
from pandid.package import DEPTH as PACKAGE_DEPTH, MARGIN as PACKAGE_MARGIN, text_width
from pandid.portgeom import COMPASS, pinned_x, pinned_y, port_faces, resolve_port, unit_box
from pandid.routing.visibility import MIN_ESCAPE

if TYPE_CHECKING:
    from pandid.flowsheet import Flowsheet
    from pandid.ports import Port
    from pandid.units import Unit

#: Least gap between layers, added to their balloon room.
COL_GAP = 120.0
#: Least clear height in a stack, or beside equipment in a layer.
ROW_GAP = 70.0
#: Gap between neighbours of only flags or pipes; pin clearance.
LANE = 25.0
#: Left and top margins, used when no x or y pin sets that axis.
MARGIN = 50.0
#: Pipe added to a furnished link's room for its two nozzle ends.
END_ROOM = 41.0
#: How far a top or bottom nozzle wants its peer above or below it.
LEAD = 40.0
#: Least pitch of the lanes pipes run up or down a layer gap on.
LANE_PITCH = 12.0
#: Passes for ordering, swapping and straightening.
SWEEPS = 12
#: Widest band before the drawing folds.
BAND_WIDTH = 3200.0
#: Clear height between bands.
BAND_GAP = 160.0
#: Least clear height between a package's stacks and a stack in no
#: package; a stack in another package keeps its frame's depth more.
PACKAGE_GAP = ROW_GAP + 2 * PACKAGE_MARGIN

#: Stacking pipe end faces ``(source, dest)`` -> whether dest is above.
_STACK: dict[tuple[str | None, str | None], bool] = {("N", "S"): True, ("S", "N"): False}


@dataclass(frozen=True)
class Link:
    """One pipe between two units to place.

    Attributes
    ----------
    source : Port
        Source nozzle.
    dest : Port
        Destination nozzle.
    recycle : bool
        Whether the pipe is a return line.
    room : float
        Level pipe its furniture needs.
    rise : float
        Upright pipe its furniture needs when its ends stack.
    beside : bool
        Whether its furniture needs its room beside its gap's lanes.
    """

    source: Port
    dest: Port
    recycle: bool = False
    room: float = 0.0
    rise: float = 0.0
    beside: bool = False


@dataclass(eq=False)
class _Node:
    """A stack of units, or a dummy where a pipe crosses a layer.

    Attributes
    ----------
    members : list[Unit]
        Units, top to bottom once shaped; empty for a dummy.
    dx : dict[Unit, float]
        Each member's x offset from the stack's left edge.
    dy : dict[Unit, float]
        Each member's y offset from the stack's top.
    w : float
        Stack width.
    h : float
        Stack height.
    pad : Pad
        Balloon room around the stack.
    layer : int
        Layer index.
    y : float
        Top of the stack.
    faces : dict[int, str]
        Face chosen for a multi-face nozzle, keyed by port id.
    """

    members: list[Unit] = field(default_factory=list)
    dx: dict[Unit, float] = field(default_factory=dict)
    dy: dict[Unit, float] = field(default_factory=dict)
    w: float = 0.0
    h: float = 0.0
    pad: Pad = Pad()
    layer: int = 0
    y: float = 0.0
    faces: dict[int, str] = field(default_factory=dict)


@dataclass(eq=False)
class _Seg:
    """A pipe's step between adjacent layers; a dummy has no port.

    Attributes
    ----------
    left : _Node
        Node in the western layer.
    lport : Port or None
        Nozzle on ``left``, or None at a dummy.
    right : _Node
        Node in the eastern layer.
    rport : Port or None
        Nozzle on ``right``, or None at a dummy.
    link : Link
        Pipe the step belongs to.
    back : bool
        Whether layering dropped the pipe for closing a cycle.
    """

    left: _Node
    lport: Port | None
    right: _Node
    rport: Port | None
    link: Link
    back: bool = False


def _face(port: Port | None) -> str | None:
    """Return a nozzle's stated or only face, else None.

    Parameters
    ----------
    port : Port or None
        Nozzle to read, or None.

    Returns
    -------
    str or None
        Face, or None for no port or a choice of faces.
    """
    if port is None:
        return None
    unit = port.owner
    named = getattr(unit, "_port_faces", None) or {}
    if port.name in named:
        return str(named[port.name]).upper()
    menu = port_faces(unit, port.name, slot(unit))
    # A family face a list or nozzle() states comes first.
    return menu[0] if len(menu) == 1 or port.name in getattr(unit, "_stated", ()) else None


def _shift(unit: Unit) -> float:
    """Return the x offset of a unit's drawn box from its frame.

    Parameters
    ----------
    unit : Unit
        Unit with a seeded slot.

    Returns
    -------
    float
        Offset of the box's left edge.
    """
    s = slot(unit)
    return unit_box(unit, Frame(x=0.0, y=0.0, w=s.w, h=s.h, mirrored=s.mirrored))[0]


def _nozzle(port: Port, face: str | None = None) -> tuple[float, float, str]:
    """Return a nozzle's offset from its drawn box, and its face.

    Parameters
    ----------
    port : Port
        Nozzle to locate.
    face : str or None, optional
        Face to read the nozzle on.

    Returns
    -------
    tuple[float, float, str]
        Offset x, offset y and face.
    """
    unit = port.owner
    s = slot(unit)
    probe = Frame(x=-_shift(unit), y=0.0, w=s.w, h=s.h, orientation=s.orientation,
                  mirrored=s.mirrored, mirror_y=s.mirror_y,
                  port_faces={port.name: face} if face else {})
    (x, y), _, landed = resolve_port(unit, probe, port.name)
    return x, y, landed


def _offset(node: _Node, port: Port | None) -> tuple[float, float]:
    """Return a nozzle's offset from its stack's corner.

    Parameters
    ----------
    node : _Node
        Stack holding the nozzle.
    port : Port or None
        Nozzle, or None for the stack's top centre.

    Returns
    -------
    tuple[float, float]
        Offset from the stack's top-left corner.
    """
    if port is None:
        return (node.w / 2, 0.0)
    px, py, _ = _nozzle(port, node.faces.get(id(port)))
    return (node.dx[port.owner] + px, node.dy[port.owner] + py)


def _around(node: _Node, port: Port | None, east: bool) -> float:
    """Return a nozzle's rank down its stack, about 0 to 1.

    A top or bottom nozzle ranks further inside the nearer it is to the
    side given by ``east``.

    Parameters
    ----------
    node : _Node
        Stack holding the nozzle.
    port : Port or None
        Nozzle, or None for a dummy.
    east : bool
        Whether the nozzle is ranked against the east side.

    Returns
    -------
    float
        Rank down the stack; 0.5 for a dummy or a flat stack.
    """
    if port is None or not node.h:
        return 0.5
    _, _, face = _nozzle(port, node.faces.get(id(port)))
    x, y = _offset(node, port)
    lean = COMPASS[face][1] * (-1 if east else 1) * x / (100 * max(node.w, 1))
    return y / node.h + lean


def _flag(port: Port | None) -> bool:
    """Return whether a nozzle belongs to a boundary flag.

    Parameters
    ----------
    port : Port or None
        Nozzle to test.

    Returns
    -------
    bool
        True for a feed or product flag.
    """
    return port is not None and port.owner.kind in ("feed", "product")


def place_equipment(fs: Flowsheet, units: list[Unit], links: list[Link],
                    drivers: dict[Unit, Pad] | None = None) -> None:
    """Give every unit a frame by layered drawing, keeping pins.

    With ``fs._pin_balloons`` set, units step off each fixed balloon
    (:func:`~pandid.layout.halo.fixed_balloons`) and its chain. With ``fs._near_branches`` set, each
    branch :func:`_layers` finds ends just before the unit it feeds;
    ``fs._far_branches`` records whether one is left where it is. With
    ``fs._level_flags`` set, each stack :func:`_level` finds moves to
    level its pipe from a flag; ``fs._flags_off`` records whether one is
    left where it is. With ``fs._upright_stations`` set, neighbours in a
    column keep the upright pipe a link between them needs.

    With ``y`` pins, heights start from the drawing without them, at the
    centres in ``fs._unpinned``, or from the layout without them where
    that is empty, and :func:`_heights` moves only what the pins move.
    With at least two pins, on a third of the stacks or more and none
    where its unit is drawn, it levels every pipe afresh.

    Parameters
    ----------
    fs : Flowsheet
        Sheet being laid out.
    units : list[Unit]
        Units to place, each with its slot seeded from its pin.
    links : list[Link]
        Pipes between the units.
    drivers : dict[Unit, Pad] or None, optional
        Room each machine keeps for the drivers hung on it.
    """
    if not units:
        return
    group = {u: i for i, p in enumerate(fs.packages) for u in p.units}
    nodes, node_of, stacked, fs._stack_spans = _stacks(units, links, fs._split_stacks, group)
    edges = [(node_of[link.source.owner], node_of[link.dest.owner], link) for link in links
             if node_of[link.source.owner] is not node_of[link.dest.owner]]
    west_east, fs._far_branches = _layers(nodes, edges, fs._near_branches)
    kept = {id(link) for _, _, link in west_east}
    layers, segs = _chains(nodes, edges, units)
    for seg in segs:
        seg.back = id(seg.link) not in kept
        # Read a multi-face nozzle on the face toward its peer.
        for node, port, want in ((seg.left, seg.lport, "E"), (seg.right, seg.rport, "W")):
            if (port is not None and _face(port) is None
                    and want in port_faces(port.owner, port.name, slot(port.owner))):
                node.faces[id(port)] = want
    _rank(layers)
    # Each package's stacks, and the dummies of pipes inside it.
    pkg = {n: group[n.members[0]] for n in nodes if n.members[0] in group}
    for seg in segs:
        inside = group.get(seg.link.source.owner)
        if inside is not None and group.get(seg.link.dest.owner) == inside:
            pkg.update((n, inside) for n in (seg.left, seg.right) if not n.members)
    pads = balloon_pads(fs)
    for host, room in (drivers or {}).items():
        pads[host] = Pad(*map(max, pads.get(host, Pad()), room))
    for node in nodes:
        _shape(node, stacked, pads)
    _order(layers, segs, pkg)
    _row_pins(layers)
    _face_tees(fs, layers, segs)
    _rank(layers)
    rises: dict[frozenset[_Node], float] = {}
    for a, b, link in edges if fs._upright_stations else []:
        rises[frozenset((a, b))] = max(rises.get(frozenset((a, b)), 0.0), link.rise)
    _heights(fs, layers, segs, pkg, {}, rises, False)
    ypins = {n: pinned_y(u) - n.dy[u] for n in nodes for u in n.members
             if u._pin is not None and u._pin.y is not None}
    if ypins:
        # Start from the drawing without y pins, then move what they move.
        moves = {n: fs._unpinned[u] - slot(u).h / 2 - n.dy[u] - n.y for n in nodes
                 if (u := n.members[0]) in fs._unpinned}
        lift = next(iter(moves.values()), MARGIN - min(n.y - n.pad.north for n in nodes))
        for layer in layers.values():
            for n in layer:
                n.y += moves.get(n, lift)
            # Keep each dummy between its neighbours.
            for above, n in zip(layer, layer[1:]):
                if not n.members:
                    n.y = max(n.y, above.y + above.h)
            for n, below in reversed(list(zip(layer, layer[1:]))):
                if not n.members:
                    n.y = min(n.y, below.y)
        # Pins on a third of the stacks, none where it is drawn, set the
        # sheet out: level its pipes afresh.
        off = [abs(y - n.y) for n, y in ypins.items()]
        hold = not (1 < len(off) >= len(nodes) / 3 and min(off) > 1.0)
        if max(off) > 1e-6:
            if hold:
                _pin_order(layers, pkg, ypins)
                _rank(layers)
            _heights(fs, layers, segs, pkg, ypins, rises, hold)
    # Each package's stacks and the width its tag and reference take.
    texts = [([n for n in pkg if pkg[n] == p and n.members], text_width(fs.packages[p]))
             for p in sorted(set(pkg.values()))]
    xs = _columns(layers, segs, fs._lanes, texts)
    plain = _columns(layers, segs, False, texts)
    fs._widened = any(xs[n] != plain[n] for n in xs if n.members)
    if (not ypins or fs._unpinned) and not any(
            u._pin is not None and u._pin.x is not None for u in units):
        _fold(layers, segs, xs, pkg, not ypins)
    lift = 0.0 if ypins else MARGIN - min(n.y - n.pad.north for n in nodes)
    # Shift free units to put the first x-pinned unit on its pin.
    slide = next((pinned_x(u) - xs[node] - node.dx[u] + _shift(u)
                  for layer in layers.values() for node in layer for u in node.members
                  if u._pin is not None and u._pin.x is not None), 0.0)
    for layer in layers.values():
        for node in layer:
            for unit in node.members:
                s, pin = slot(unit), unit.pin_
                s.x = (pin.x if pin is not None and pin.x is not None
                       else xs[node] + node.dx[unit] - _shift(unit) + slide)
                s.y = pin.y if pin is not None and pin.y is not None else node.y + node.dy[unit] + lift
                if pin is not None and pin.col is not None:
                    s.col = pin.col
                if pin is not None and pin.row is not None:
                    s.row = pin.row
    _clear_pins(units, fixed_balloons(fs, pads) if fs._pin_balloons else [], fs._step_near)
    for unit in units:
        s = slot(unit)
        unit.frame = Frame(x=s.x or 0.0, y=s.y or 0.0, w=s.w, h=s.h, col=s.col, row=s.row,
                           orientation=s.orientation, mirrored=s.mirrored, mirror_y=s.mirror_y)


def _heights(fs: Flowsheet, layers: dict[int, list[_Node]], segs: list[_Seg],
             pkg: dict[_Node, int], pins: dict[_Node, float],
             rises: dict[frozenset[_Node], float], hold: bool) -> None:
    """Set every stack's height: level the pipes, then order rows, keep
    packages clear and level flags.

    ``fs._rows_out`` and ``fs._flags_off`` record what
    :func:`_row_order` and :func:`_level` find.

    Parameters
    ----------
    fs : Flowsheet
        Sheet being laid out.
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order; set in height where
        ``pins`` is not empty.
    segs : list[_Seg]
        Pipe steps between adjacent layers.
    pkg : dict[_Node, int]
        Package index of each node in a package.
    pins : dict[_Node, float]
        Top of each stack a ``y`` pin sets.
    rises : dict[frozenset[_Node], float]
        Least clear height between two neighbours a pipe joins.
    hold : bool
        Move the other stacks only as far as the pinned ones move them.
    """
    start = {n: n.y for layer in layers.values() for n in layer} if hold else {}
    _straighten(layers, segs, {}, rises, pins, start)
    held = _row_order(layers)
    fs._rows_out = bool(held)
    if held and fs._order_rows:
        _straighten(layers, segs, held, rises, pins, start)
    spanned = _keep_out(layers, pkg)
    framed = {n: n.y for k, layer in layers.items() for n in layer if k in spanned}
    if framed:
        # Level the other layers' pipes to the packages and the nodes moved.
        _straighten(layers, segs, {**framed, **{n: n.y for n in held if fs._order_rows}},
                    rises, pins, start)
    fs._flags_off = _level(layers, segs, {**held, **framed, **pins}, fs._level_flags, rises)


def _rank(layers: dict[int, list[_Node]]) -> None:
    """Record each unit's layer and its row within the layer.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order.
    """
    for layer in layers.values():
        row = 0
        for node in layer:
            for unit in node.members:
                slot(unit).col, slot(unit).row = node.layer, row
                row += 1


def _clear_pins(units: list[Unit], fixed: list[tuple[float, float, float, float]],
                near: bool = False) -> None:
    """Step units off fixed boxes, fully pinned units and units before.

    If any unit has an x or y pin or ``fixed`` is not empty, each unit
    not pinned on both axes, in x-then-y order, steps below a box it
    comes within ``LANE`` of, up to one step more than there are boxes.
    It steps right instead if its y is pinned, or if the box is in
    ``fixed`` and its x is free; with ``near``, off a box in ``fixed``
    it steps left instead where that is the shorter step and clear of
    every box. The boxes are ``fixed``, the fully pinned units and the
    units before.

    Parameters
    ----------
    units : list[Unit]
        Units with set slots.
    fixed : list[tuple[float, float, float, float]]
        Further boxes to keep off, as left, top, right, bottom.
    near : bool, default=False
        Step off a box in ``fixed`` to the nearer clear side.
    """
    def free(u: Unit, axis: str) -> bool:
        """Return whether a unit is unpinned on one axis.

        Parameters
        ----------
        u : Unit
            Unit to test.
        axis : str
            ``"x"`` or ``"y"``.

        Returns
        -------
        bool
            True if the axis is free.
        """
        return u._pin is None or getattr(u._pin, axis) is None

    def box(u: Unit) -> tuple[float, float, float, float]:
        """Return a unit's drawn box at its slot.

        Parameters
        ----------
        u : Unit
            Unit with a set slot.

        Returns
        -------
        tuple[float, float, float, float]
            Box as left, top, right, bottom.
        """
        s = slot(u)
        return unit_box(u, Frame(x=s.x or 0.0, y=s.y or 0.0, w=s.w, h=s.h, mirrored=s.mirrored))

    if not fixed and all(free(u, "x") and free(u, "y") for u in units):
        return
    placed = [u for u in units if not free(u, "x") and not free(u, "y")]
    for u in sorted((u for u in units if u not in placed),
                    key=lambda u: (slot(u).x or 0.0, slot(u).y or 0.0)):
        axis = "y" if free(u, "y") else "x"
        for _ in range(len(fixed) + len(placed) + 1):
            a = box(u)
            hit = next((b for b in [*fixed, *map(box, placed)] if boxes_overlap(a, b, LANE)),
                       None)
            if hit is None:
                break
            s = slot(u)
            if axis == "y" and not (hit in fixed and free(u, "x")):
                s.y = (s.y or 0.0) + hit[3] + LANE - a[1]
                continue
            right, left = hit[2] + LANE - a[0], hit[0] - LANE - a[2]
            x = s.x or 0.0
            if near and hit in fixed and -left < right:
                # Off a fixed balloon, take the nearer side where it is clear.
                s.x = x + left
                if not any(boxes_overlap(box(u), b, LANE) for b in [*fixed, *map(box, placed)]):
                    continue
            s.x = x + right
        placed.append(u)


def _stacks(units: list[Unit], links: list[Link], split: bool, packed: dict[Unit, int]
            ) -> tuple[list[_Node], dict[Unit, _Node], list[tuple[Unit, Unit, Link]], bool]:
    """Group units joined by a top-to-bottom pipe into stacks.

    Two units stack only if they are in the same package or neither is
    in one.

    Parameters
    ----------
    units : list[Unit]
        Units to group.
    links : list[Link]
        Pipes between the units.
    split : bool
        Leave two units unstacked where another unit in their column is
        pinned to a row between theirs.
    packed : dict[Unit, int]
        Package index of each unit in a package.

    Returns
    -------
    tuple[list[_Node], dict[Unit, _Node], list[tuple], bool]
        Stacks, each unit's stack, ``(upper, lower, link)`` pipes, and
        whether any stack would span such a row pin.
    """
    lead = {u: u for u in units}

    def find(u: Unit) -> Unit:
        """Return the root unit of a unit's stack.

        Parameters
        ----------
        u : Unit
            Unit to look up.

        Returns
        -------
        Unit
            Root of the stack.
        """
        while lead[u] is not u:
            lead[u] = lead[lead[u]]
            u = lead[u]
        return u

    col = {u: None if u._pin is None else u._pin.col for u in units}
    row = {u: None if u._pin is None else u._pin.row for u in units}
    # Each column-and-row pin.
    grid = {u: (c, r) for u in units if (c := col[u]) is not None and (r := row[u]) is not None}
    # Each unit's depth down its stack.
    depth = dict.fromkeys(units, 0)
    group = {u: [u] for u in units}
    stacked = []
    spans = False
    for link in links:
        a, b = link.source.owner, link.dest.owner
        up = _STACK.get((_face(link.source), _face(link.dest)))
        if up is None or link.recycle or find(a) is find(b) or packed.get(a) != packed.get(b):
            continue
        upper, lower = (b, a) if up else (a, b)
        top, bottom = find(upper), find(lower)
        drop = depth[upper] + 1 - depth[lower]
        merged = [(u, depth[u]) for u in group[top]] + [(u, depth[u] + drop) for u in group[bottom]]
        ranked = [(r, d) for u, d in merged if (r := row[u]) is not None]
        held = [grid[u] for u, _ in merged if u in grid]
        # Whether a unit pinned outside the stack falls between two of
        # its rows in its column.
        span = any(r1 < r < r2 for u, (c, r) in grid.items()
                   if find(u) is not top and find(u) is not bottom
                   for c1, r1 in held if c1 == c for c2, r2 in held if c2 == c)
        # Skip merges that break column or row pins.
        if (col[top] is not None and col[bottom] is not None and col[top] != col[bottom]) or any(
                r1 < r2 and d1 > d2 for r1, d1 in ranked for r2, d2 in ranked):
            continue
        spans = spans or span
        if split and span:
            continue
        for u in group[bottom]:
            depth[u] += drop
        col[top] = col[top] if col[top] is not None else col[bottom]
        group[top] += group.pop(bottom)
        lead[bottom] = top
        stacked.append((upper, lower, link))
    groups: dict[Unit, list[Unit]] = {}
    for u in units:
        groups.setdefault(find(u), []).append(u)
    nodes: list[_Node] = []
    node_of: dict[Unit, _Node] = {}
    for members in groups.values():
        node = _Node(members=members)
        nodes.append(node)
        node_of.update((u, node) for u in members)
    return nodes, node_of, stacked, spans


def _shape(node: _Node, stacked: list[tuple[Unit, Unit, Link]], pads: dict[Unit, Pad]) -> None:
    """Order a stack top to bottom and line up its stacking nozzles.

    Parameters
    ----------
    node : _Node
        Stack to shape.
    stacked : list[tuple[Unit, Unit, Link]]
        Stacking pipes as ``(upper, lower, link)``.
    pads : dict[Unit, Pad]
        Balloon room of each unit.
    """
    mine = set(node.members)
    inside = [(a, b, link) for a, b, link in stacked if a in mine]
    below = {u: [(b, link) for a, b, link in inside if a is u] for u in node.members}
    has_upper = {b for _, b, _ in inside}
    # Walk down from each top unit, setting each unit's x and order.
    order: list[Unit] = []
    dx: dict[Unit, float] = {}
    for top in node.members:
        if top in has_upper or top in dx:
            continue
        walk = [(top, 0.0)]
        while walk:
            u, x = walk.pop()
            if u in dx:
                continue
            dx[u] = x
            order.append(u)
            for b, link in reversed(below[u]):
                upper_port = link.source if link.source.owner is u else link.dest
                lower_port = link.dest if upper_port is link.source else link.source
                walk.append((b, x + _nozzle(upper_port)[0] - _nozzle(lower_port)[0]))
    gap = {(a, b): max(ROW_GAP, link.rise) for a, b, link in inside}
    left = min(dx.values())
    node.dx = {u: x - left for u, x in dx.items()}
    node.members, node.dy, y = order, {}, 0.0
    for k, u in enumerate(order):
        if k:
            prev = order[k - 1]
            y += gap.get((prev, u), ROW_GAP) + pads.get(prev, Pad()).south + pads.get(u, Pad()).north
        node.dy[u] = y
        y += slot(u).h
    node.w = max(node.dx[u] + slot(u).w for u in order)
    node.h = y
    ps = [pads.get(u, Pad()) for u in order]
    node.pad = Pad(ps[0].north, ps[-1].south, max(p.east for p in ps), max(p.west for p in ps))


def _east(link: Link) -> tuple[int, int]:
    """Return a pipe's certainty rank and direction.

    A lower rank is surer. A return line runs west; otherwise level
    nozzle faces vote, and a tie runs east.

    Parameters
    ----------
    link : Link
        Pipe to rank.

    Returns
    -------
    tuple[int, int]
        Rank, and +1 for east or -1 for west.
    """
    if link.recycle:
        return (3, -1)
    # Only non-flag faces vote.
    vote = ({"E": 1, "W": -1}.get(_face(link.source) or "", 0) * (not _flag(link.source))
            + {"W": 1, "E": -1}.get(_face(link.dest) or "", 0) * (not _flag(link.dest)))
    return (2 - abs(vote), -1 if vote < 0 else 1)


def _layers(nodes: list[_Node], edges: list[tuple[_Node, _Node, Link]], near: bool
            ) -> tuple[list[tuple[_Node, _Node, Link]], bool]:
    """Assign each stack a layer and return the pipes kept west to east.

    Pipes are kept surest first unless they close a cycle. A column
    pin fixes a stack's layer; an unpinned source sits just before its
    nearest consumer. A branch is a run of stacks off a feed flag, each
    with one pipe in and one out, that ends more than a layer before
    the unit it feeds; no unit in it or its flag is pinned by column or
    ``x``.

    Parameters
    ----------
    nodes : list[_Node]
        Stacks to layer.
    edges : list[tuple[_Node, _Node, Link]]
        Pipes between different stacks.
    near : bool
        Move each branch to end just before the unit it feeds.

    Returns
    -------
    tuple[list[tuple[_Node, _Node, Link]], bool]
        Kept pipes as ``(west, east, link)``, and whether a branch is
        left where it is.
    """
    succ: dict[_Node, list[_Node]] = {n: [] for n in nodes}

    def reaches(a: _Node, b: _Node) -> bool:
        """Return whether kept pipes lead from one stack to another.

        Parameters
        ----------
        a : _Node
            Start stack.
        b : _Node
            Target stack.

        Returns
        -------
        bool
            True if ``b`` is reachable from ``a``.
        """
        seen, walk = {a}, [a]
        while walk:
            for m in succ[walk.pop()]:
                if m is b:
                    return True
                if m not in seen:
                    seen.add(m)
                    walk.append(m)
        return False

    kept = []
    for a, b, link in sorted(edges, key=lambda e: _east(e[2])[0]):
        west, east = (a, b) if _east(link)[1] > 0 else (b, a)
        if not reaches(east, west):
            succ[west].append(east)
            kept.append((west, east, link))
    pred: dict[_Node, list[_Node]] = {n: [] for n in nodes}
    for a, b, _ in kept:
        pred[b].append(a)
    order: list[_Node] = []
    placed: set[_Node] = set()
    # Topological order, flowsheet order among ties.
    while len(order) < len(nodes):
        n = next(n for n in nodes if n not in placed and all(p in placed for p in pred[n]))
        order.append(n)
        placed.add(n)
    fixed = {n: next(u._pin.col for u in n.members if u._pin is not None and u._pin.col is not None)
             for n in nodes if any(u._pin is not None and u._pin.col is not None for u in n.members)}
    for n in order:
        n.layer = fixed.get(n, max((p.layer + 1 for p in pred[n]), default=0))
    free = {n for n in nodes if not any(
        u._pin is not None and (u._pin.col is not None or u._pin.x is not None) for u in n.members)}
    far = False
    for n in order:
        if pred[n] or n not in free or not any(u.kind == "feed" for u in n.members):
            continue
        chain, end = [], n
        while (len(succ[end]) == 1 and len(pred[succ[end][0]]) == 1
               and len(succ[succ[end][0]]) == 1 and succ[end][0] in free):
            end = succ[end][0]
            chain.append(end)
        shift = succ[end][0].layer - 1 - end.layer if chain else 0
        if shift > 0 and not near:
            far = True
        elif shift > 0:
            for m in chain:
                m.layer += shift
    # Put a source just before its nearest consumer.
    for n in reversed(order):
        if not pred[n] and succ[n] and n not in fixed:
            n.layer = min(m.layer for m in succ[n]) - 1
    return kept, far


def _chains(nodes: list[_Node], edges: list[tuple[_Node, _Node, Link]], units: list[Unit]
            ) -> tuple[dict[int, list[_Node]], list[_Seg]]:
    """Split each cross-layer pipe into steps, adding dummies.

    Parameters
    ----------
    nodes : list[_Node]
        Layered stacks.
    edges : list[tuple[_Node, _Node, Link]]
        Pipes between different stacks.
    units : list[Unit]
        Units in flowsheet order.

    Returns
    -------
    tuple[dict[int, list[_Node]], list[_Seg]]
        Stacks then dummies in each layer, and the pipe steps.
    """
    first = {n: min(units.index(u) for u in n.members) for n in nodes}
    layers: dict[int, list[_Node]] = {}
    for n in sorted(nodes, key=first.__getitem__):
        layers.setdefault(n.layer, []).append(n)
    segs = []
    for a, b, link in edges:
        if a.layer == b.layer:
            continue
        pa = link.source if link.source.owner in a.members else link.dest
        pb = link.dest if pa is link.source else link.source
        (west, wp), (east, ep) = sorted(((a, pa), (b, pb)), key=lambda e: e[0].layer)
        chain = [west]
        for layer in range(west.layer + 1, east.layer):
            dummy = _Node(layer=layer)
            layers.setdefault(layer, []).append(dummy)
            chain.append(dummy)
        chain.append(east)
        for k in range(len(chain) - 1):
            segs.append(_Seg(chain[k], wp if k == 0 else None, chain[k + 1],
                             ep if k == len(chain) - 2 else None, link))
    return dict(sorted(layers.items())), segs


def _order(layers: dict[int, list[_Node]], segs: list[_Seg], pkg: dict[_Node, int]) -> None:
    """Order each layer to reduce pipe crossings.

    Barycentre sweeps keep the order with the fewest crossings, adjacent
    swaps remove more, then each flag moves beside the nozzle it serves.
    Each package's nodes stay together in every layer.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order.
    segs : list[_Seg]
        Pipe steps between adjacent layers.
    pkg : dict[_Node, int]
        Package index of each node in a package.
    """
    pos: dict[_Node, float] = {}

    def index() -> None:
        """Record each node's position in its layer."""
        for layer in layers.values():
            pos.update((n, float(i)) for i, n in enumerate(layer))

    ends = [(s, _around(s.left, s.lport, True), _around(s.right, s.rport, False)) for s in segs]
    gaps: dict[int, list[tuple[_Seg, float, float]]] = {}
    for e in ends:
        gaps.setdefault(e[0].left.layer, []).append(e)

    def crossings(k: int) -> int:
        """Return the pipe crossings between layer ``k`` and the next.

        Parameters
        ----------
        k : int
            Layer index.

        Returns
        -------
        int
            Number of crossing pairs.
        """
        pairs = [(pos[s.left] + a, pos[s.right] + b) for s, a, b in gaps.get(k, [])]
        return sum(1 for i, (a, b) in enumerate(pairs) for c, d in pairs[i + 1:]
                   if (a - c) * (b - d) < 0)

    for layer in layers.values():
        _group(layer, pkg)
    index()
    keys = list(layers)
    best, kept = sum(map(crossings, keys)), {k: list(v) for k, v in layers.items()}
    for sweep in range(SWEEPS):
        down = sweep % 2 == 0
        for k in (keys[1:] if down else keys[-2::-1]):
            near: dict[_Node, list[float]] = {}
            for s, a, b in gaps.get(k - 1 if down else k, []):
                # Order a unit by its peers, ignoring its flags.
                if down and (_flag(s.rport) or not _flag(s.lport)):
                    near.setdefault(s.right, []).append(pos[s.left] + a)
                elif not down and (_flag(s.lport) or not _flag(s.rport)):
                    near.setdefault(s.left, []).append(pos[s.right] + b)
            layers[k].sort(key=lambda n: sum(near[n]) / len(near[n]) if n in near else pos[n] + 0.5)
            _group(layers[k], pkg)
            pos.update((n, float(i)) for i, n in enumerate(layers[k]))
        count = sum(map(crossings, keys))
        if count < best:
            best, kept = count, {k: list(v) for k, v in layers.items()}
    layers.update(kept)
    index()
    for _ in range(SWEEPS):
        swapped = False
        for k in keys:
            layer = layers[k]
            for i in range(len(layer) - 1):
                before = crossings(k - 1) + crossings(k)
                one, two = layer[i], layer[i + 1]
                layer[i], layer[i + 1], pos[one], pos[two] = two, one, pos[two], pos[one]
                if crossings(k - 1) + crossings(k) < before and _together(layer, pkg):
                    swapped = True
                else:
                    layer[i], layer[i + 1], pos[one], pos[two] = one, two, pos[two], pos[one]
        if not swapped:
            break
    peer: dict[_Node, float] = {}
    for s, a, b in ends:
        if s.lport is not None and _flag(s.lport) and s.left.members == [s.lport.owner]:
            peer[s.left] = pos[s.right] + b
        if s.rport is not None and _flag(s.rport) and s.right.members == [s.rport.owner]:
            peer[s.right] = pos[s.left] + a
    for k in keys:
        layers[k].sort(key=lambda n: peer.get(n, pos[n]))
        _group(layers[k], pkg)


def _group(layer: list[_Node], pkg: dict[_Node, int]) -> None:
    """Move each package's nodes in a layer up to its first, in order.

    Parameters
    ----------
    layer : list[_Node]
        Stacks and dummies of one layer, in order; sorted in place.
    pkg : dict[_Node, int]
        Package index of each node in a package.
    """
    first: dict[int, int] = {}
    for i, n in enumerate(layer):
        if n in pkg:
            first.setdefault(pkg[n], i)
    if first:
        rank = {n: (first[pkg[n]] if n in pkg else i, i) for i, n in enumerate(layer)}
        layer.sort(key=rank.__getitem__)


def _together(layer: list[_Node], pkg: dict[_Node, int]) -> bool:
    """Return whether each package's nodes in a layer are adjacent.

    Parameters
    ----------
    layer : list[_Node]
        Stacks and dummies of one layer, in order.
    pkg : dict[_Node, int]
        Package index of each node in a package.

    Returns
    -------
    bool
        True if no package's nodes have another node between them.
    """
    runs = [p for p, _ in groupby(pkg.get(n) for n in layer) if p is not None]
    return len(runs) == len(set(runs))


def _keep_out(layers: dict[int, list[_Node]], pkg: dict[_Node, int]) -> set[int]:
    """Move nodes out of the height of each package they are not in.

    A package's height runs from its highest node top to its lowest
    node bottom, balloon room included. In the layers from its first to
    its last, the nodes above its own move up together, and the nodes
    below move down together, until each clears that height by
    :data:`PACKAGE_GAP`, and a node of another package by the depth of
    a frame more. In a layer it has no node in, a node goes the way its
    centre lies. Passes repeat while a node moves.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order, set in height.
    pkg : dict[_Node, int]
        Package index of each node in a package.

    Returns
    -------
    set[int]
        The layers some package spans.
    """
    spans = {p: range(min(n.layer for n in pkg if pkg[n] == p),
                      max(n.layer for n in pkg if pkg[n] == p) + 1) for p in set(pkg.values())}
    for _ in range(SWEEPS if pkg else 0):
        moved = False
        for p in sorted(spans):
            mine = [n for n in pkg if pkg[n] == p]
            top = min(n.y - n.pad.north for n in mine)
            bottom = max(n.y + n.h + n.pad.south for n in mine)
            above: list[_Node] = []
            below: list[_Node] = []
            for k in spans[p]:
                layer = layers.get(k, [])
                at = [i for i, n in enumerate(layer) if pkg.get(n) == p]
                lo, hi = ((at[0], at[-1] + 1) if at else
                          (sum(n.y + n.h / 2 < (top + bottom) / 2 for n in layer),) * 2)
                above += layer[:lo]
                below += layer[hi:]
            gap = {n: PACKAGE_GAP + (PACKAGE_DEPTH if n in pkg else 0.0) for n in above + below}
            rise = max((n.y + n.h + n.pad.south + gap[n] - top for n in above), default=0.0)
            drop = max((bottom + gap[n] + n.pad.north - n.y for n in below), default=0.0)
            for nodes, dy in ((above, -rise), (below, drop)):
                if abs(dy) > 1e-6:
                    moved = True
                    for n in nodes:
                        n.y += dy
        if not moved:
            break
    return {k for span in spans.values() for k in span}


def _face_tees(fs: Flowsheet, layers: dict[int, list[_Node]], segs: list[_Seg]) -> None:
    """Note free tees whose branch peer is above the run, and turn them.

    A tee is free when it is no station member and its turn and mirror
    are unstated. Its branch peer and its run peer on the branch's side
    are compared by their places in their layer. ``fs._tees_away``
    records whether any such tee is found; with ``fs._face_tees`` set,
    each such tee's branch turns north.

    Parameters
    ----------
    fs : Flowsheet
        Sheet being laid out.
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order.
    segs : list[_Seg]
        Pipe steps between adjacent layers.
    """
    members = {u for a in fs._station_assemblies for u in a.station.members}
    pos = {n: i for layer in layers.values() for i, n in enumerate(layer)}
    # The far node of each nozzle's step, and whether it lies east.
    peer: dict[int, tuple[_Node, bool]] = {}
    for s in segs:
        if s.lport is not None:
            peer[id(s.lport)] = (s.right, True)
        if s.rport is not None:
            peer[id(s.rport)] = (s.left, False)
    for layer in layers.values():
        for node in layer:
            for tee in node.members:
                if (tee.kind != "tee" or tee in members or tee._turn_stated
                        or tee._mirror_stated):
                    continue
                branch = peer.get(id(tee.ports["branch"]))
                if branch is None:
                    continue
                run = next((end for p in (tee.ports["outlet"], tee.ports["inlet"])
                            if (end := peer.get(id(p))) is not None and end[1] == branch[1]), None)
                if run is not None and pos[branch[0]] < pos[run[0]]:
                    fs._tees_away = True
                    slot(tee).mirror_y = fs._face_tees


def _row_pins(layers: dict[int, list[_Node]]) -> None:
    """Sort row-pinned stacks into pin order in the places they hold.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order.
    """
    for layer in layers.values():
        rows = {n: min(u._pin.row for u in n.members if u._pin is not None and u._pin.row is not None)
                for n in layer
                if any(u._pin is not None and u._pin.row is not None for u in n.members)}
        places = [i for i, n in enumerate(layer) if n in rows]
        for i, n in zip(places, sorted(rows, key=rows.__getitem__)):
            layer[i] = n


def _row_order(layers: dict[int, list[_Node]]) -> dict[_Node, float]:
    """Return stack tops that draw units pinned by row alone in row order.

    A unit other than an instrument, pinned by ``row`` with no ``col``
    or ``y``, whose centre is no lower than that of such a unit pinned to
    a lower row moves down, with the nodes below it in its layer, to
    ``ROW_GAP`` below the lowest bottom of those units.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order, set in height.

    Returns
    -------
    dict[_Node, float]
        Top of each stack holding a unit pinned by row alone, or an
        empty dict if no unit moves.
    """
    rowed = sorted(((u._pin.row, n, u) for layer in layers.values() for n in layer
                    for u in n.members
                    if u.kind != "instrument" and u._pin is not None and u._pin.row is not None
                    and u._pin.col is None and u._pin.y is None), key=lambda e: e[0])
    y = {n: n.y for layer in layers.values() for n in layer}
    floor = ceiling = -math.inf
    moved = False
    for _, same in groupby(rowed, key=lambda e: e[0]):
        group = [(n, u) for _, n, u in same]
        for n, u in group:
            top = y[n] + n.dy[u]
            if top + slot(u).h / 2 <= ceiling:
                layer = layers[n.layer]
                for m in layer[layer.index(n):]:
                    y[m] += floor - top
                moved = True
        ceiling = max(ceiling, *(y[n] + n.dy[u] + slot(u).h / 2 for n, u in group))
        floor = max(floor, *(y[n] + n.dy[u] + slot(u).h + ROW_GAP for n, u in group))
    return {n: y[n] for _, n, _ in rowed} if moved else {}


def _columns(layers: dict[int, list[_Node]], segs: list[_Seg], widen: bool,
             texts: list[tuple[list[_Node], float]]) -> dict[_Node, float]:
    """Return each node's left edge.

    The layer after a package starts at least :data:`COL_GAP` beyond
    the margin past the package's text, measured from its leftmost
    stack's margin.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order.
    segs : list[_Seg]
        Pipe steps between adjacent layers.
    widen : bool
        Widen each gap for the lanes its laterals need.
    texts : list[tuple[list[_Node], float]]
        Each package's stacks and the width its text takes.

    Returns
    -------
    dict[_Node, float]
        Left edge of each node.
    """
    lo, hi = min(layers), max(layers)
    width = {k: max((n.w for n in layers.get(k, [])), default=0.0) for k in range(lo, hi + 1)}
    east = {k: max((n.pad.east for n in layers.get(k, [])), default=0.0) for k in width}
    west = {k: max((n.pad.west for n in layers.get(k, [])), default=0.0) for k in width}
    room = dict.fromkeys(width, 0.0)
    beside = dict.fromkeys(width, 0.0)
    # Furniture room goes in the gap after the pipe's west end.
    for s in segs:
        if s.link.room and s.lport is not None:
            room[s.left.layer] = max(room[s.left.layer], s.link.room + END_ROOM)
            if s.link.beside:
                beside[s.left.layer] = max(beside[s.left.layer], s.link.room)
    for k, lanes in (_lanes(segs) if widen else {}).items():
        room[k] = max(room[k], 2 * MIN_ESCAPE + (lanes + 1) * LANE_PITCH + beside[k])
    sides: dict[_Node, set[int]] = {}
    for s in segs:
        sides.setdefault(s.left, set()).add(1)
        sides.setdefault(s.right, set()).add(-1)

    def inset(n: _Node, k: int) -> float:
        """Return a node's left edge less its layer's.

        Parameters
        ----------
        n : _Node
            Node to place.
        k : int
            Its layer.

        Returns
        -------
        float
            The node's slack, half of it, or none.
        """
        side = sides.get(n, set())
        # Push a stack toward the side all its pipes leave by.
        slack = width[k] - n.w
        return slack if side == {1} else 0.0 if side == {-1} else slack / 2

    left, x = {}, MARGIN + west[lo]
    for k in range(lo, hi + 1):
        left[k] = x
        # A layer of only pipes takes no room.
        if any(n.members for n in layers.get(k, [])):
            x += width[k] + max(COL_GAP + east[k] + west.get(k + 1, 0.0), room[k])
        for nodes, text in texts:
            if max(n.layer for n in nodes) == k:
                first = min(n.layer for n in nodes)
                start = min(left[first] + inset(n, first) for n in nodes if n.layer == first)
                x = max(x, start - 2 * PACKAGE_MARGIN + text + COL_GAP)
    return {n: left[k] + inset(n, k) for k, layer in layers.items() for n in layer}


def _lanes(segs: list[_Seg]) -> dict[int, int]:
    """Return how many lanes each layer gap needs.

    A pipe step between east and west nozzles at different heights runs
    up or down its gap on a lane of its own, so a gap needs as many
    lanes as such steps overlap at any one height.

    Parameters
    ----------
    segs : list[_Seg]
        Pipe steps between adjacent layers, with stacks set in height.

    Returns
    -------
    dict[int, int]
        Lanes needed, by the layer before the gap.
    """
    events: dict[int, list[tuple[float, int]]] = {}
    for s in segs:
        ends = []
        for node, port in ((s.left, s.lport), (s.right, s.rport)):
            if port is not None and _nozzle(port, node.faces.get(id(port)))[2] not in ("E", "W"):
                break
            ends.append(node.y + _offset(node, port)[1])
        else:
            if abs(ends[0] - ends[1]) > 1e-6:
                # An end sorts before a start at the same height.
                events.setdefault(s.left.layer, []).extend(
                    ((min(ends), 1), (max(ends), -1)))
    return {k: max(accumulate(step for _, step in sorted(e))) for k, e in events.items()}


def _straighten(layers: dict[int, list[_Node]], segs: list[_Seg],
                held: dict[_Node, float],
                rises: dict[frozenset[_Node], float],
                pins: dict[_Node, float], start: dict[_Node, float]) -> None:
    """Set each stack's top to level its pipes, keeping layer order.

    With ``start``, a stack moves only where a level pipe's other end
    moves, or its neighbours in its layer do. A side-to-side pipe drawn
    off level by no more than :data:`BAND_GAP` is levelled once its other
    end moves; any other pipe off level holds the stack.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order.
    segs : list[_Seg]
        Pipe steps between adjacent layers.
    held : dict[_Node, float]
        Top to keep each of these stacks at, unless ``pins`` sets it.
    rises : dict[frozenset[_Node], float]
        Least clear height between two neighbours a pipe joins.
    pins : dict[_Node, float]
        Top of each stack a ``y`` pin sets.
    start : dict[_Node, float]
        Top each stack starts at, or empty to level every pipe.
    """
    lead = {"N": LEAD, "S": -LEAD}
    near: dict[_Node, list[tuple[_Node, float, float, float, float, float]]] = {}
    for s in segs:
        both = (s.lport, s.rport)
        level = all(_face(p) in (None, "E", "W") for p in both)
        # Dummy runs pull hardest, then level pipes; furniture adds one.
        weight = (4.0 if s.lport is None and s.rport is None else 2.0 if level else 1.0) + bool(s.link.room)
        for own, mine, other, theirs in ((s.left, s.lport, s.right, s.rport),
                                         (s.right, s.rport, s.left, s.lport)):
            # A unit barely pulls toward its flags and return lines.
            w = 0.1 if (_flag(theirs) and not _flag(mine)) or (mine and (s.back or s.link.recycle)) else weight
            near.setdefault(own, []).append((other, _offset(other, theirs)[1], _offset(own, mine)[1],
                                             lead.get(_face(mine) or "", 0.0),
                                             lead.get(_face(theirs) or "", 0.0), w))
    pinned = {**held, **pins}
    # Each stack pulls harder toward a neighbour nearer a pin.
    hops = dict.fromkeys(pinned, 0)
    walk = list(pinned)
    while walk:
        n = walk.pop(0)
        for other, *_ in near.get(n, []):
            if other not in hops:
                hops[other] = hops[n] + 1
                walk.append(other)
    far = len(hops) + 1
    for n, entries in near.items():
        entries[:] = [(o, a, b, c, d, w * (1.5 if hops.get(o, far) < hops.get(n, far) else 1))
                      for o, a, b, c, d, w in entries]
    # Without a start, centre each layer on one axis.
    for layer in [] if start else layers.values():
        y = 0.0
        for k, n in enumerate(layer):
            n.y = y
            y += n.h + (_gap(n, layer[k + 1], rises) if k + 1 < len(layer) else 0.0)
        for n in layer:
            n.y = pinned.get(n, n.y - y / 2)

    def solve(layer: list[_Node]) -> None:
        """Set the tops of one layer's stacks nearest their targets.

        Parameters
        ----------
        layer : list[_Node]
            Stacks of one layer, in order.
        """
        targets = []
        for n in layer:
            if n in pinned:
                targets.append([(pinned[n], 1e9)])
                continue
            t = []
            for other, theirs, mine, up, down, w in near.get(n, []):
                level = other.y + theirs - mine + up - down
                gap = abs(level - other.y + start[other] - start[n]) if start else 0.0
                # Whether the pipe holds the stack where it starts.
                still = gap > 1e-6 and (gap > BAND_GAP or up or down
                                        or abs(other.y - start[other]) <= 1.0)
                t.append((start[n] if still else level, w))
            targets.append(t or [(n.y, 1e-3)])
        tops = _isotonic(targets, [_step(n, b, rises, start) for n, b in zip(layer, layer[1:])])
        above = None
        for n, y in zip(layer, tops):
            if start and n not in pinned:
                # Keep the stack on the sheet, and clear of the one above.
                y = max(y, min(start[n], n.pad.north),
                        above.y + _step(above, n, rises, start) if above else -math.inf)
            n.y, above = y, n

    keys = list(layers)
    for sweep in range(SWEEPS):
        for k in (keys if sweep % 2 == 0 else keys[::-1]):
            solve(layers[k])


def _level(layers: dict[int, list[_Node]], segs: list[_Seg], held: dict[_Node, float],
           move: bool, rises: dict[frozenset[_Node], float]) -> bool:
    """Find each stack whose side-to-side pipe from a flag is not level.

    Only a stack that can move to level the pipe, keeping its gaps in
    its layer, with no other pipe level, counts; one held does not.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order, set in height.
    segs : list[_Seg]
        Pipe steps between adjacent layers.
    held : dict[_Node, float]
        Stacks kept at a top.
    move : bool
        Move each such stack to level its pipe.
    rises : dict[frozenset[_Node], float]
        Least clear height between two neighbours a pipe joins.

    Returns
    -------
    bool
        Whether such a stack is left where it is.
    """
    def drop(s: _Seg) -> float:
        """Return how far a pipe step's east nozzle sits below its west one.

        Parameters
        ----------
        s : _Seg
            Pipe step.

        Returns
        -------
        float
            Height of the east nozzle less that of the west one.
        """
        return s.right.y + _offset(s.right, s.rport)[1] - s.left.y - _offset(s.left, s.lport)[1]

    off = False
    for s in segs:
        for own, mine, theirs, dy in ((s.left, s.lport, s.rport, drop(s)),
                                      (s.right, s.rport, s.lport, -drop(s))):
            if (mine is None or _flag(mine) or not _flag(theirs) or own in held
                    or any(_face(p) not in (None, "E", "W") for p in (mine, theirs))
                    or any(abs(drop(t)) < 1e-6 for t in segs
                           if t is not s and own in (t.left, t.right))):
                continue
            layer = layers[own.layer]
            k = layer.index(own)
            above, below = layer[k - 1] if k else None, layer[k + 1] if k + 1 < len(layer) else None
            if (abs(dy) < 1e-6
                    or above is not None
                    and own.y + dy < above.y + above.h + _gap(above, own, rises) - 1e-6
                    or below is not None
                    and own.y + dy + own.h + _gap(own, below, rises) > below.y + 1e-6):
                continue
            if not move:
                off = True
            else:
                own.y += dy
    return off


def _fold(layers: dict[int, list[_Node]], segs: list[_Seg], xs: dict[_Node, float],
          pkg: dict[_Node, int], stack: bool) -> None:
    """Fold a drawing wider than :data:`BAND_WIDTH` into bands.

    A band ends at the layer in its second half that the fewest pipe
    steps leave, the latest on a tie. No band ends inside a package;
    failing such a layer, it ends at the last layer that fits, else
    the first after.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, in order.
    segs : list[_Seg]
        Pipe steps between adjacent layers.
    xs : dict[_Node, float]
        Left edge of each node, updated in place.
    pkg : dict[_Node, int]
        Package index of each node in a package.
    stack : bool
        Move each band below the one before; if False, only fold it
        back to the left.
    """
    keys = sorted(layers)
    left = {k: min(xs[n] - n.pad.west for n in layers[k]) for k in keys}
    right = {k: max(xs[n] + n.w + n.pad.east for n in layers[k]) for k in keys}
    leaving = Counter(s.left.layer for s in segs)
    # Layers a band may not end at, as that would split a package.
    spans = [[n.layer for n in pkg if pkg[n] == p] for p in set(pkg.values())]
    inside = {k for span in spans for k in range(min(span), max(span))}
    bands, start = [], 0
    while True:
        last = max([i for i in range(start, len(keys))
                    if right[keys[i]] - left[keys[start]] <= BAND_WIDTH], default=start)
        free = [i for i in range(start, len(keys) - 1) if keys[i] not in inside]
        ends = ([i for i in free if start + (last - start) // 2 <= i <= last]
                or [i for i in free if i <= last][-1:] or free[:1])
        if last == len(keys) - 1 or not ends:
            bands.append(keys[start:])
            break
        cut = min(ends, key=lambda i: (leaving[keys[i]], -i))
        bands.append(keys[start:cut + 1])
        start = cut + 1
    bottom = None
    for band in bands:
        nodes = [n for k in band for n in layers[k]]
        top = min(n.y - n.pad.north for n in nodes)
        dx = left[band[0]] - left[keys[0]]
        dy = bottom + BAND_GAP - top if stack and bottom is not None else 0.0
        for n in nodes:
            xs[n] -= dx
            n.y += dy
        bottom = max(n.y + n.h + n.pad.south for n in nodes)


def _gap(upper: _Node, lower: _Node, rises: dict[frozenset[_Node], float]) -> float:
    """Return the clear height between two neighbours in a layer.

    Parameters
    ----------
    upper : _Node
        Upper neighbour.
    lower : _Node
        Lower neighbour.
    rises : dict[frozenset[_Node], float]
        Least clear height between two neighbours a pipe joins.

    Returns
    -------
    float
        ``LANE`` or ``ROW_GAP``, or the rise between them if more, plus
        the balloon room between them.
    """
    flags = all(u.kind in ("feed", "product") for u in (*upper.members, *lower.members))
    gap = LANE if flags else ROW_GAP  # dummies and flags only
    return max(gap, rises.get(frozenset((upper, lower)), 0.0)) + upper.pad.south + lower.pad.north


def _pin_order(layers: dict[int, list[_Node]], pkg: dict[_Node, int],
               pins: dict[_Node, float]) -> None:
    """Order each layer by height with the ``y`` pins applied.

    A stack that does not fit between the sheet's top edge and a pinned
    stack below it goes under the pinned one. Each package's nodes stay
    together.

    Parameters
    ----------
    layers : dict[int, list[_Node]]
        Stacks and dummies in each layer, set in height; sorted in place.
    pkg : dict[_Node, int]
        Package index of each node in a package.
    pins : dict[_Node, float]
        Top of each stack a ``y`` pin sets.
    """
    for layer in layers.values():
        start = {n: n.y for n in layer}
        layer.sort(key=lambda n: pins.get(n, n.y) + n.h / 2)
        for n in [n for n in layer if n in pins]:
            while (k := layer.index(n)) and layer[k - 1] not in pins:
                room = sum(_step(a, b, {}, start) for a, b in zip(layer[:k], layer[1:k + 1]))
                if pins[n] >= layer[0].pad.north + room:
                    break
                layer[k - 1], layer[k] = n, layer[k - 1]
        _group(layer, pkg)


def _step(upper: _Node, lower: _Node, rises: dict[frozenset[_Node], float],
          start: dict[_Node, float]) -> float:
    """Return the least distance between two neighbours' tops.

    Parameters
    ----------
    upper : _Node
        Upper neighbour.
    lower : _Node
        Lower neighbour.
    rises : dict[frozenset[_Node], float]
        Least clear height between two neighbours a pipe joins.
    start : dict[_Node, float]
        Top each node starts at, or empty.

    Returns
    -------
    float
        Upper node's height and the gap of :func:`_gap`, or the distance
        they start at where that is less and they do not overlap.
    """
    step = upper.h + _gap(upper, lower, rises)
    if start and (drawn := start[lower] - start[upper]) >= upper.h:
        return min(step, drawn)
    return step


def _isotonic(targets: list[list[tuple[float, float]]], steps: list[float]) -> list[float]:
    """Return the tops nearest their weighted targets, in order.

    Each top is at least its step below the last; adjacent violators
    share the weighted median of their targets less each top's offset.

    Parameters
    ----------
    targets : list[list[tuple[float, float]]]
        ``(value, weight)`` targets for each top.
    steps : list[float]
        Least distance from each top to the next.

    Returns
    -------
    list[float]
        The tops.
    """
    offsets = [0.0, *accumulate(steps)]
    blocks: list[tuple[list[tuple[float, float]], int, float]] = []
    for i, t in enumerate(targets):
        pool, count = [(v - offsets[i], w) for v, w in t], 1
        while True:
            value = _median(pool)
            if not blocks or blocks[-1][2] <= value:
                break
            prev, n, _ = blocks.pop()
            pool, count = prev + pool, n + count
        blocks.append((pool, count, _median(pool)))
    out = []
    for _, count, value in blocks:
        out.extend([value] * count)
    return [v + o for v, o in zip(out, offsets)]


def _median(pairs: list[tuple[float, float]]) -> float:
    """Return the lower weighted median of ``(value, weight)`` pairs.

    Parameters
    ----------
    pairs : list[tuple[float, float]]
        Values and weights.

    Returns
    -------
    float
        Least value whose cumulative weight reaches half the total.

    Raises
    ------
    IndexError
        If ``pairs`` is empty.
    """
    pairs = sorted(pairs)
    half, total = sum(w for _, w in pairs) / 2, 0.0
    for v, w in pairs:
        total += w
        if total >= half:
            return v
    return pairs[-1][0]
