"""Visibility-graph construction for orthogonal flowsheet routing."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, Iterable, List, Set, Tuple

from pandid.streams import SHAFT_ROLES

if TYPE_CHECKING:
    from pandid.flowsheet import Flowsheet
    from pandid.units import Unit

#: Clearance a line keeps beside a tag's halo.
TAG_CLEAR = 3.0

#: Least distance a route runs straight out of a nozzle.
MIN_ESCAPE = 25.0

#: Clearance of the lanes around a unit or tag obstacle.
MARGIN = 15.0

#: Distance in px within which a line lies on a box edge: one main-flow
#: line width.
EDGE_TOL = 2.0


@dataclass
class Rect:
    """An axis-aligned routing obstacle.

    Attributes
    ----------
    x_min, x_max : float
        Left and right edges.
    y_min, y_max : float
        Top and bottom edges.
    """

    x_min: float
    x_max: float
    y_min: float
    y_max: float

    def intersects_segment(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        """Return whether an orthogonal segment enters the rectangle.

        Parameters
        ----------
        x1, y1 : float
            First end of the segment.
        x2, y2 : float
            Second end of the segment.

        Returns
        -------
        bool
            Whether it enters or runs along a side; False if diagonal.
        """
        if x1 == x2:
            return (
                self.x_min <= x1 <= self.x_max
                and max(y1, y2) > self.y_min
                and min(y1, y2) < self.y_max
            )
        if y1 == y2:
            return (
                self.y_min <= y1 <= self.y_max
                and max(x1, x2) > self.x_min
                and min(x1, x2) < self.x_max
            )
        return False


#: Directions an edge may run in; ``d ^ 1`` is opposite ``d``.
DIRECTIONS = "WENS"


class LaneGrid:
    """Grid of crossing lanes, with the gaps that obstacles close.

    Node ``k`` is the crossing of ``xs[k % len(xs)]`` and
    ``ys[k // len(xs)]``. Edge ``4 * k + d`` runs from node ``k`` to the
    next lane in direction ``DIRECTIONS[d]``.

    Parameters
    ----------
    xs, ys : list[float]
        Sorted lane coordinates, each once.
    obstacles : list[Rect]
        Boxes an edge may neither enter nor run along.
    recycle_y : list[float]
        Horizontal lanes kept for recycles.

    Attributes
    ----------
    xs, ys : list[float]
        Sorted lane coordinates.
    cols, rows : dict[float, int]
        Index of each lane by its x or y.
    obstacles : list[Rect]
        Boxes an edge may neither enter nor run along.
    recycle_y : list[float]
        Horizontal lanes kept for recycles.
    east, south : bytearray
        By node, 1 where the gap to the next lane that way is clear. The
        last lane's is 0, so the gap west of column 0 and the gap north
        of row 0, read by negative or wrapped index, are closed too.
    """

    def __init__(self, xs: List[float], ys: List[float], obstacles: List[Rect],
                 recycle_y: List[float]):  # numpydoc ignore=GL08
        self.xs, self.ys, self.obstacles, self.recycle_y = xs, ys, obstacles, recycle_y
        self.cols = {x: i for i, x in enumerate(xs)}
        self.rows = {y: j for j, y in enumerate(ys)}
        width = len(xs)
        self.east = bytearray((b"\1" * (width - 1) + b"\0") * len(ys)) if xs else bytearray()
        self.south = bytearray(b"\1" * (width * (len(ys) - 1)) + b"\0" * width)
        for o in obstacles:
            # The lanes that meet the box, and the gaps that reach inside it.
            i0, i1 = bisect_left(xs, o.x_min), bisect_right(xs, o.x_max)
            j0, j1 = bisect_left(ys, o.y_min), bisect_right(ys, o.y_max)
            left, right = max(bisect_right(xs, o.x_min) - 1, 0), bisect_left(xs, o.x_max)
            top, bottom = max(bisect_right(ys, o.y_min) - 1, 0), bisect_left(ys, o.y_max)
            for row in range(j0 * width, j1 * width, width):
                self.east[row + left:row + right] = bytes(right - left)
            for row in range(top * width, bottom * width, width):
                self.south[row + i0:row + i1] = bytes(i1 - i0)

    def node(self, point: Tuple[float, float]) -> "int | None":
        """Return the node at a point.

        Parameters
        ----------
        point : tuple[float, float]
            Point to look up.

        Returns
        -------
        int or None
            The node, or None where no two lanes cross.
        """
        i, j = self.cols.get(point[0]), self.rows.get(point[1])
        return None if i is None or j is None else j * len(self.xs) + i

    def holds(self, point: Tuple[float, float]) -> bool:
        """Return whether a point is a node outside every obstacle.

        Parameters
        ----------
        point : tuple[float, float]
            Point to test.

        Returns
        -------
        bool
            True at a node that is in no obstacle's interior.
        """
        x, y = point
        return self.node(point) is not None and not any(
            o.x_min < x < o.x_max and o.y_min < y < o.y_max for o in self.obstacles)

    def clear_edges(self, point: Tuple[float, float]) -> List[int]:
        """Return the clear edges from a point.

        Parameters
        ----------
        point : tuple[float, float]
            Point to leave.

        Returns
        -------
        list[int]
            The edges, none if the point is no node.
        """
        node = self.node(point)
        if node is None:
            return []
        gaps = ((self.east, node - 1), (self.east, node),
                (self.south, node - len(self.xs)), (self.south, node))
        return [4 * node + d for d, (clear, gap) in enumerate(gaps) if clear[gap]]

    def edges_between(self, a: Tuple[float, float], b: Tuple[float, float]) -> Tuple[int, ...]:
        """Return the edges that join two points.

        Parameters
        ----------
        a, b : tuple[float, float]
            Points to join.

        Returns
        -------
        tuple[int, ...]
            The edge from ``a`` and the one from ``b``, or none unless
            the points are neighbouring nodes.
        """
        m, n = self.node(a), self.node(b)
        if m is None or n is None:
            return ()
        for d, step in enumerate((-1, 1, -len(self.xs), len(self.xs))):
            if n == m + step and (a[1] == b[1]) is (d < 2):
                return 4 * m + d, 4 * n + (d ^ 1)
        return ()


def hugging_edges(grid: LaneGrid, bodies: List[Tuple["Unit", Rect]]) -> Dict[int, Set[int]]:
    """Return the clear edges that run within :data:`EDGE_TOL` outside a side.

    Parameters
    ----------
    grid : LaneGrid
        Lanes to search.
    bodies : list[tuple[Unit, Rect]]
        Unit bodies with their units.

    Returns
    -------
    dict[int, set[int]]
        ``id()`` of each unit beside each such edge, by edge both ways.
    """
    out: Dict[int, Set[int]] = {}
    xs, ys, width = grid.xs, grid.ys, len(grid.xs)
    for unit, o in bodies:
        for d, clear, across, lo, hi, along, start, end in (
                (1, grid.east, ys, o.y_min, o.y_max, xs, o.x_min, o.x_max),
                (3, grid.south, xs, o.x_min, o.x_max, ys, o.y_min, o.y_max)):
            near = (*range(bisect_right(across, lo - EDGE_TOL), bisect_left(across, lo)),
                    *range(bisect_right(across, hi), bisect_left(across, hi + EDGE_TOL)))
            for c in near:
                for t in range(max(bisect_right(along, start) - 1, 0), bisect_left(along, end)):
                    node, ahead = (c * width + t, 1) if d == 1 else (t * width + c, width)
                    if clear[node]:
                        for edge in (4 * node + d, 4 * (node + ahead) + d - 1):
                            out.setdefault(edge, set()).add(id(unit))
    return out


def edges_inside(grid: LaneGrid, box: Tuple[float, float, float, float]) -> List[int]:
    """Return the edges whose middle lies strictly inside a box.

    Parameters
    ----------
    grid : LaneGrid
        Lanes to search.
    box : tuple[float, float, float, float]
        ``(x_min, y_min, x_max, y_max)``.

    Returns
    -------
    list[int]
        The edges, both ways along each gap.
    """
    xs, ys, width = grid.xs, grid.ys, len(grid.xs)
    x0, y0, x1, y1 = box
    cols = [i for i, x in enumerate(xs) if x0 < x < x1]
    rows = [j for j, y in enumerate(ys) if y0 < y < y1]
    east = [j * width + i for i in range(len(xs) - 1) if x0 < (xs[i] + xs[i + 1]) / 2 < x1
            for j in rows]
    south = [j * width + i for j in range(len(ys) - 1) if y0 < (ys[j] + ys[j + 1]) / 2 < y1
             for i in cols]
    return ([edge for k in east for edge in (4 * k + 1, 4 * (k + 1))]
            + [edge for k in south for edge in (4 * k + 3, 4 * (k + width) + 2)])


TRAVEL: Dict[str, Tuple[int, float]] = {
    "E": (0, 1.0),
    "W": (0, -1.0),
    "S": (1, 1.0),
    "N": (1, -1.0),
}


def share_escape_room(
    start: Tuple[float, float],
    start_dir: str,
    start_proj: Tuple[float, float],
    goal: Tuple[float, float],
    goal_dir: str,
    goal_proj: Tuple[float, float],
    obstacles: List[Rect],
) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """Move two close facing ports' escape nodes onto their midline.

    The nodes move only when the ports face each other, lack room for
    both stubs and have a clear midline.

    Parameters
    ----------
    start : tuple[float, float]
        Source port anchor.
    start_dir : str
        Outward direction of the source port.
    start_proj : tuple[float, float]
        Nominal source escape node.
    goal : tuple[float, float]
        Destination port anchor.
    goal_dir : str
        Outward direction of the destination port.
    goal_proj : tuple[float, float]
        Nominal destination escape node.
    obstacles : list[Rect]
        Obstacles the midline must clear.

    Returns
    -------
    tuple[tuple[float, float], tuple[float, float]]
        Source and destination escape nodes.
    """
    axis, sign = TRAVEL[start_dir]
    goal_axis, goal_sign = TRAVEL[goal_dir]
    if goal_axis != axis or goal_sign == sign:
        return start_proj, goal_proj

    room = sign * (goal[axis] - start[axis])
    claimed = sign * (start_proj[axis] - start[axis]) + goal_sign * (goal_proj[axis] - goal[axis])
    if not 0.0 <= room < claimed:
        return start_proj, goal_proj

    mid = start[axis] + sign * room / 2.0
    if axis == 0:
        shared = ((mid, start_proj[1]), (mid, goal_proj[1]))
    else:
        shared = ((start_proj[0], mid), (goal_proj[0], mid))
    (sx, sy), (gx, gy) = shared
    if any(o.intersects_segment(sx, sy, gx, gy) for o in obstacles):
        return start_proj, goal_proj
    return shared


def _snap_tracks(values: Iterable[float], tol: float) -> Dict[float, float]:
    """Map each value to the first of the run of values it falls in.

    Sorted, each value nearer than ``tol`` to its run's first joins
    that run; any other value starts a run.

    Parameters
    ----------
    values : Iterable[float]
        Coordinates to snap.
    tol : float
        Distance within which a value joins a run.

    Returns
    -------
    dict[float, float]
        Each value's run's first value.
    """
    tracks: Dict[float, float] = {}
    first = None
    for value in sorted(set(values)):
        if first is None or value - first >= tol:
            first = value
        tracks[value] = first
    return tracks


def _tag_halo(u: "Unit", f) -> "Rect | None":
    """Return the box the halo behind a unit's tag blocks.

    Parameters
    ----------
    u : Unit
        Unit whose tag it is.
    f : Frame
        The unit's placed frame.

    Returns
    -------
    Rect or None
        The halo, or ``None`` for a flag, an untagged unit or a centred
        tag.
    """
    from pandid.portgeom import tag_width

    lpos = f.label_pos or "top"
    if u.kind in ("feed", "product") or lpos not in ("top", "bottom", "left", "right") or not u.tag:
        return None
    label_w = tag_width(u.tag) + 2 * TAG_CLEAR
    # Room for a valve's fail letters past its tag.
    fail = 25.0 if getattr(u, "fail", "") else 0.0
    if lpos == "top":
        cx = f.x + f.w / 2
        return Rect(cx - label_w / 2, cx + label_w / 2, f.y - 20, f.y)
    if lpos == "bottom":
        cx = f.x + f.w / 2
        return Rect(cx - label_w / 2, cx + label_w / 2, f.y + f.h, f.y + f.h + 25 + fail)
    cy = f.y + f.h / 2
    if lpos == "left":
        return Rect(f.x - label_w - 15, f.x, cy - 10, cy + 10)
    return Rect(f.x + f.w, f.x + f.w + label_w + 15 + fail, cy - 10, cy + 10)


class VisibilityGraph(LaneGrid):
    """Graph of clear orthogonal lanes around units, tags and package frames.

    Parameters
    ----------
    fs : Flowsheet
        Sheet with unit frames and port faces.

    Attributes
    ----------
    obstacles : list[Rect]
        Unit bodies, except inline balloons, and tag halos.
    body_obstacles : list[tuple[Unit, Rect]]
        Unit bodies with their units.
    port_anchors : dict[tuple[str, str], tuple[float, float]]
        Port anchor by ``(unit name, port name)``, each coordinate
        snapped to the least anchor coordinate within
        :data:`~pandid.route_geometry.SNAP` of it.
    port_dirs : dict[tuple[str, str], str]
        Port outward direction by ``(unit name, port name)``.
    port_projs : dict[tuple[str, str], tuple[float, float]]
        Port escape node by ``(unit name, port name)``.
    recycle_y : list[float]
        Recycle lanes above and below the drawing.

    Raises
    ------
    ValueError
        If a port's face cannot be reached under its placement.
    """

    def __init__(self, fs: "Flowsheet"):  # numpydoc ignore=GL08
        from pandid.layout.attach import is_attached
        from pandid.package import frame as package_frame
        from pandid.portgeom import COMPASS, port_anchor, unit_box
        from pandid.route_geometry import SNAP, straight_shaft

        margin = MARGIN

        self.obstacles: List[Rect] = []
        self.body_obstacles: List[Tuple["Unit", Rect]] = []
        x_set: Set[float] = set()
        y_set: Set[float] = set()

        self.port_anchors: Dict[Tuple[str, str], Tuple[float, float]] = {}
        self.port_dirs: Dict[Tuple[str, str], str] = {}
        self.port_projs: Dict[Tuple[str, str], Tuple[float, float]] = {}

        # Put nozzles that differ by rounding error on one track.
        # A free shaft end takes no track.
        anchors = {(u.name, name): port_anchor(u, u.frame, name)
                   for u in fs.units if u.frame is not None
                   for name, port in u.ports.items()
                   if port.role not in SHAFT_ROLES or port.stream is not None}
        on_x = _snap_tracks((a[0] for a in anchors.values()), SNAP)
        on_y = _snap_tracks((a[1] for a in anchors.values()), SNAP)

        for u in fs.units:
            f = u.frame
            if f is None:
                continue
            u_width, u_height = f.w, f.h

            tap = getattr(u, "tap", None)
            inline = (
                is_attached(u)
                and tap is not None
                and f.x <= tap[0] <= f.x + u_width
                and f.y <= tap[1] <= f.y + u_height
            )

            if not inline:
                x0, y0, x1, y1 = unit_box(u, f)
                body = Rect(x0, x1, y0, y1)
                self.obstacles.append(body)
                self.body_obstacles.append((u, body))

            lpos = f.label_pos or "top"
            halo = _tag_halo(u, f)
            if halo is not None:
                self.obstacles.append(halo)
                if lpos == "top":
                    y_set.add(f.y - 20.0 - margin)
                    y_set.add(f.y - 10.0)
                elif lpos == "bottom":
                    y_set.add(halo.y_max + margin)
                    y_set.add(f.y + u_height + 10.0)
                elif lpos == "left":
                    x_set.add(halo.x_min - margin)
                    x_set.add(f.x - 5.0)
                else:
                    x_set.add(halo.x_max + margin)
                    x_set.add(f.x + u_width + 5.0)

            x_set.add(f.x - margin)
            x_set.add(f.x + u_width + margin)
            y_set.add(f.y - margin)
            y_set.add(f.y + u_height + margin)

            for name in u.ports:
                if (u.name, name) not in anchors:
                    continue
                ax, ay, o_dir = anchors[(u.name, name)]
                ax, ay = on_x[ax], on_y[ay]
                self.port_anchors[(u.name, name)] = (ax, ay)
                self.port_dirs[(u.name, name)] = o_dir

                # Escape past a tag drawn on the port's side, except from a flag.
                if u.kind in ("feed", "product"):
                    proj_dist = MIN_ESCAPE
                elif (o_dir, lpos) in (("N", "top"), ("S", "bottom")):
                    proj_dist = 45.0
                elif (o_dir, lpos) in (("W", "left"), ("E", "right")):
                    proj_dist = 50.0
                else:
                    proj_dist = MIN_ESCAPE
                dx, dy = COMPASS[o_dir]
                px_proj, py_proj = ax + proj_dist * dx, ay + proj_dist * dy
                self.port_projs[(u.name, name)] = (px_proj, py_proj)
                x_set.add(px_proj)
                y_set.add(py_proj)

        # Lanes round each package's frame, outside layout.
        for pkg in [] if fs._laying_out else fs.packages:
            box = package_frame(pkg)
            if box is not None:
                x_set.update((box[0] - margin, box[2] + margin))
                y_set.update((box[1] - margin, box[3] + margin))

        # A straight shaft blocks the lanes across it.
        for stream in fs.streams:
            straight = straight_shaft(stream)
            if straight is not None:
                (x1, y1), (x2, y2) = straight
                self.obstacles.append(Rect(min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)))

        for stream in fs.streams:
            src, dst = stream.source, stream.dest
            s_key, d_key = (src.owner.name, src.name), (dst.owner.name, dst.name)
            if s_key not in self.port_projs or d_key not in self.port_projs:
                continue
            s_esc, d_esc = share_escape_room(
                self.port_anchors[s_key],
                self.port_dirs[s_key],
                self.port_projs[s_key],
                self.port_anchors[d_key],
                self.port_dirs[d_key],
                self.port_projs[d_key],
                self.obstacles,
            )
            for x, y in (s_esc, d_esc):
                x_set.add(x)
                y_set.add(y)

        self.recycle_y: List[float] = []

        if self.obstacles:
            min_y = min(o.y_min for o in self.obstacles)
            max_y = max(o.y_max for o in self.obstacles)
            self.recycle_y = [min_y - 40.0, max_y + 40.0]
            for y in self.recycle_y:
                y_set.add(y)

            min_x = min(o.x_min for o in self.obstacles)
            max_x = max(o.x_max for o in self.obstacles)
            for x in [min_x - 40.0, max_x + 40.0]:
                x_set.add(x)

        super().__init__(sorted(x_set), sorted(y_set), self.obstacles, self.recycle_y)

    def reachable_projection(
        self,
        anchor: Tuple[float, float],
        projection: Tuple[float, float],
        direction: str,
        owner: "Unit",
    ) -> Tuple[float, float] | None:
        """Return the furthest stub node clear of other units' bodies.

        Neither the stub nor its node may touch another unit's body,
        edges included.

        Parameters
        ----------
        anchor : tuple[float, float]
            Port anchor.
        projection : tuple[float, float]
            Furthest escape node.
        direction : str
            Outward port direction.
        owner : Unit
            Unit the port belongs to.

        Returns
        -------
        tuple[float, float] or None
            Furthest such node, ``projection`` if not outward, or None.
        """
        axis, sign = TRAVEL[direction]
        distance = sign * (projection[axis] - anchor[axis])
        if distance <= 0:
            return projection
        lanes = self.xs if axis == 0 else self.ys
        ordered = reversed(lanes) if sign > 0 else iter(lanes)
        for coordinate in ordered:
            reach = sign * (coordinate - anchor[axis])
            if reach <= 0:
                break
            if reach > distance:
                continue
            candidate = (coordinate, anchor[1]) if axis == 0 else (anchor[0], coordinate)
            if not self.clear_edges(candidate):
                continue
            cx, cy = candidate
            if any(
                other is not owner and (body.intersects_segment(*anchor, *candidate)
                                        or (body.x_min <= cx <= body.x_max
                                            and body.y_min <= cy <= body.y_max))
                for other, body in self.body_obstacles
            ):
                continue
            return candidate
        return None
