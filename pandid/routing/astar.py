"""Routing primitives for orthogonal flowsheet paths."""

import bisect
import heapq
import math
from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional, Sequence, Tuple
from pandid.portgeom import COMPASS
from pandid.routing.visibility import DIRECTIONS, LaneGrid

BEND_PENALTY = 500.0


Axis = Literal["h", "v"]


#: Spans ``(lo, hi)`` of the lines at each lane.
_Spans = List[Sequence[Tuple[float, float]]]


CROSSING_PENALTY = 10.0


#: Cost of crossing another line within an arrowhead of its nozzle.
NOZZLE_PENALTY = BEND_PENALTY


#: Cost of a lane edge run within EDGE_TOL beside a unit's side.
TOUCH_PENALTY = BEND_PENALTY


#: Cost of a lane edge run inside the frame of a package the line has
#: no end in.
FENCE_PENALTY = 4 * BEND_PENALTY


#: Discount on the bend a side arrival turns into the goal stub, so the
#: side arrival wins an exact tie.
SIDE_ARRIVAL_TIE = 1e-6


@dataclass
class CrossingIndex:
    """Index of orthogonal route segments for crossing queries.

    Attributes
    ----------
    h : dict[float, list[tuple[float, float]]]
        Horizontal spans ``(lo, hi)`` keyed by their y.
    v : dict[float, list[tuple[float, float]]]
        Vertical spans ``(lo, hi)`` keyed by their x.
    """

    h: Dict[float, List[Tuple[float, float]]] = field(default_factory=dict)
    v: Dict[float, List[Tuple[float, float]]] = field(default_factory=dict)

    _h_sorted: Optional[Tuple[int, List[float]]] = field(default=None, repr=False, compare=False)
    _v_sorted: Optional[Tuple[int, List[float]]] = field(default=None, repr=False, compare=False)

    def record(self, path: List[Tuple[float, float]]) -> None:
        """Record each same-axis run of a route by its two ends.

        Parameters
        ----------
        path : list[tuple[float, float]]
            Route waypoints.

        Raises
        ------
        ValueError
            If two consecutive waypoints form a diagonal segment.
        """
        for axis, fixed, lo, hi in committed_segments(path):
            (self.h if axis == "h" else self.v).setdefault(fixed, []).append((lo, hi))

    def _sorted_keys(self, axis: Axis) -> List[float]:
        """Return the sorted fixed coordinates of one axis, cached.

        Parameters
        ----------
        axis : {"h", "v"}
            Axis whose segments to read.

        Returns
        -------
        list[float]
            Sorted y of horizontal or x of vertical segments.
        """
        d = self.h if axis == "h" else self.v
        cached = self._h_sorted if axis == "h" else self._v_sorted
        if cached is not None and cached[0] == len(d):
            return cached[1]
        keys = sorted(d)
        if axis == "h":
            self._h_sorted = (len(d), keys)
        else:
            self._v_sorted = (len(d), keys)
        return keys

    def crosses(self, node: Tuple[float, float], axis: Axis) -> int:
        """Count perpendicular segments strictly containing ``node``.

        Parameters
        ----------
        node : tuple[float, float]
            Point the route passes through.
        axis : {"h", "v"}
            Axis on which the route continues through ``node``.

        Returns
        -------
        int
            Number of segments crossed at ``node``.

        Raises
        ------
        ValueError
            If ``axis`` is not ``"h"`` or ``"v"``.
        """
        if axis not in ("h", "v"):
            raise ValueError(f"axis must be 'h' or 'v', got {axis!r}")
        x, y = node
        if axis == "v":
            return sum(1 for lo, hi in self.h.get(y, ()) if lo < x < hi)
        return sum(1 for lo, hi in self.v.get(x, ()) if lo < y < hi)

    def crossings_along(self, p1: Tuple[float, float], p2: Tuple[float, float]) -> int:
        """Count perpendicular segments crossing inside run p1-p2.

        Parameters
        ----------
        p1, p2 : tuple[float, float]
            Ends of the run.

        Returns
        -------
        int
            Number of crossings, 0 for a diagonal or empty run.
        """
        if p1[1] == p2[1] and p1[0] != p2[0]:
            y = p1[1]
            xlo, xhi = sorted((p1[0], p2[0]))
            keys = self._sorted_keys("v")
            i0, i1 = bisect.bisect_right(keys, xlo), bisect.bisect_left(keys, xhi)
            if i0 == i1:
                return 0
            return sum(1 for x in keys[i0:i1] for lo, hi in self.v[x] if lo < y < hi)
        if p1[0] == p2[0] and p1[1] != p2[1]:
            x = p1[0]
            ylo, yhi = sorted((p1[1], p2[1]))
            keys = self._sorted_keys("h")
            i0, i1 = bisect.bisect_right(keys, ylo), bisect.bisect_left(keys, yhi)
            if i0 == i1:
                return 0
            return sum(1 for y in keys[i0:i1] for lo, hi in self.h[y] if lo < x < hi)
        return 0


def committed_segments(path: List[Tuple[float, float]]) -> List[Tuple[Axis, float, float, float]]:
    """Return each same-axis run of a route as a span between its ends.

    Parameters
    ----------
    path : list[tuple[float, float]]
        Route waypoints.

    Returns
    -------
    list[tuple[str, float, float, float]]
        One ``(axis, fixed, lo, hi)`` per straight run.

    Raises
    ------
    ValueError
        If two consecutive waypoints form a diagonal segment.
    """

    def axis_of(p: Tuple[float, float], q: Tuple[float, float]) -> Optional[Axis]:
        """Return the axis of segment p-q.

        Parameters
        ----------
        p, q : tuple[float, float]
            Segment ends.

        Returns
        -------
        {"h", "v"} or None
            Segment axis, or None for equal points.

        Raises
        ------
        ValueError
            If the segment is diagonal.
        """
        dx, dy = p[0] != q[0], p[1] != q[1]
        if dx and dy:
            raise ValueError(f"committed_segments: {p!r} -> {q!r} is diagonal, not orthogonal")
        if dx:
            return "h"
        if dy:
            return "v"
        return None

    dedup = [p for i, p in enumerate(path) if i == 0 or p != path[i - 1]]

    segs = []
    n = len(dedup)
    i = 0
    while i < n - 1:
        ax = axis_of(dedup[i], dedup[i + 1])
        assert ax is not None
        j = i + 1
        while j < n - 1 and axis_of(dedup[j], dedup[j + 1]) == ax:
            j += 1
        p0, p1 = dedup[i], dedup[j]
        idx = 0 if ax == "h" else 1
        fixed = p0[1 - idx]
        lo, hi = (p0[idx], p1[idx]) if p0[idx] <= p1[idx] else (p1[idx], p0[idx])
        segs.append((ax, fixed, lo, hi))
        i = j
    return segs


MAX_EXPANSIONS_PER_NODE = 16
MIN_EXPANSION_BUDGET = 50_000


def _by_lane(lines: Dict[float, List[Tuple[float, float]]], lanes: List[float],
             index: Dict[float, int]) -> Tuple[_Spans, _Spans]:
    """Split the lines on one axis into those on a lane and those between.

    Parameters
    ----------
    lines : dict[float, list[tuple[float, float]]]
        Spans ``(lo, hi)`` by track.
    lanes : list[float]
        Sorted lane coordinates.
    index : dict[float, int]
        Index of each lane.

    Returns
    -------
    tuple[list[Sequence], list[Sequence]]
        Spans on each lane, and between each lane and the next.
    """
    on: _Spans = [()] * len(lanes)
    between: _Spans = [()] * len(lanes)
    for track, spans in lines.items():
        if track in index:
            on[index[track]] = spans
        elif lanes and lanes[0] < track < lanes[-1]:
            gap = bisect.bisect_left(lanes, track) - 1
            between[gap] = (*between[gap], *spans)
    return on, between


def _around(spans: Sequence[Tuple[float, float]], at: float) -> int:
    """Count the spans that strictly contain a coordinate.

    Parameters
    ----------
    spans : Sequence[tuple[float, float]]
        Spans ``(lo, hi)``.
    at : float
        Coordinate.

    Returns
    -------
    int
        Number of spans.
    """
    count = 0
    for lo, hi in spans:
        if lo < at < hi:
            count += 1
    return count


def heuristic(a: Tuple[float, float], b: Tuple[float, float],
              bend_cost: float = BEND_PENALTY, goal_dir: Optional[str] = None) -> float:
    """Return the Manhattan distance plus the fewest bends still to draw.

    Without ``goal_dir``, count one bend if not aligned. With it, count
    the turn into the goal stub too: none on the stub's line outward of
    ``b``, one beside that line, two inward of ``b``.

    Parameters
    ----------
    a, b : tuple[float, float]
        Points to measure between.
    bend_cost : float, default=BEND_PENALTY
        Cost of one bend.
    goal_dir : str or None, optional
        Outward direction at the port whose escape node is ``b``.

    Returns
    -------
    float
        Estimated path cost.
    """
    dx = abs(a[0] - b[0])
    dy = abs(a[1] - b[1])
    h = dx + dy

    if goal_dir is None:
        return h + bend_cost if dx > 0 and dy > 0 else h
    ux, uy = COMPASS[goal_dir]
    ahead = (a[0] - b[0]) * ux + (a[1] - b[1]) * uy
    beside = dx if ux == 0 else dy
    if ahead < 0:
        h += 2 * bend_cost - SIDE_ARRIVAL_TIE
    elif beside > 0:
        h += bend_cost if ahead > 0 else bend_cost - SIDE_ARRIVAL_TIE
    return h


def find_path(
    graph: LaneGrid,
    start: Tuple[float, float],
    goal: Tuple[float, float],
    start_dir: Optional[str] = None,
    goal_dir: Optional[str] = None,
    edge_penalties: Optional[Dict[int, float]] = None,
    is_recycle: bool = False,
    crossing_index: Optional[CrossingIndex] = None,
    nozzle_index: Optional[CrossingIndex] = None,
) -> List[Tuple[float, float]]:
    """Return the cheapest orthogonal path on the graph.

    Parameters
    ----------
    graph : LaneGrid
        Lanes to search.
    start, goal : tuple[float, float]
        Escape nodes of the source and destination ports.
    start_dir, goal_dir : str or None, optional
        Outward directions at the source and destination ports.
    edge_penalties : dict, optional
        Penalties by directed edge of ``graph``: lanes beside a unit and
        runs used by earlier routes.
    is_recycle : bool, default=False
        Favour recycle lanes and halve the bend cost.
    crossing_index : CrossingIndex or None, optional
        Routes drawn before this one.
    nozzle_index : CrossingIndex or None, optional
        The first arrowhead length of each line from each of its
        nozzles, each on a lane of the graph.

    Returns
    -------
    list[tuple[float, float]]
        Path from ``start`` to ``goal``, or ``[]`` if none.

    Raises
    ------
    ValueError
        If ``start`` or ``goal`` is non-finite.
    RuntimeError
        If the search exceeds its expansion budget.
    """
    for role, point in (("start", start), ("goal", goal)):
        if not (math.isfinite(point[0]) and math.isfinite(point[1])):
            raise ValueError(
                f"cannot route from a non-finite {role} {point!r}: every "
                f"comparison against it is false, so the search would settle "
                f"no state and never return."
            )

    source, target = graph.node(start), graph.node(goal)
    if source is None or target is None:
        return [start] if start == goal else []

    xs, ys, width = graph.xs, graph.ys, len(graph.xs)
    bend = BEND_PENALTY / 2.0 if is_recycle else BEND_PENALTY
    penalties = edge_penalties or {}
    # The rows other lines pay to run on, and the only ones free to a recycle.
    recycle_rows = {graph.rows[y] for y in graph.recycle_y}
    if is_recycle:
        recycle_rows |= {source // width, target // width}
    lines = crossing_index or CrossingIndex()
    on_col, in_col_gap = _by_lane(lines.v, xs, graph.cols)
    on_row, in_row_gap = _by_lane(lines.h, ys, graph.rows)
    heads = nozzle_index or CrossingIndex()
    head_on_col, _ = _by_lane(heads.v, xs, graph.cols)
    head_on_row, _ = _by_lane(heads.h, ys, graph.rows)

    # Direction 4 is that of a start, or a goal, with no direction.
    came = DIRECTIONS.index(start_dir) if start_dir else 4
    out = DIRECTIONS.index(goal_dir) if goal_dir else 4
    at_goal = CROSSING_PENALTY * lines.crosses(goal, "h" if out < 2 else "v") if goal_dir else 0.0

    # Each direction's step to the next node, the gaps that way, and how
    # far before the node, and before its lane, that gap is kept. The next
    # direction may be any but back.
    steps = ((0, -1, graph.east, 1, 1), (1, 1, graph.east, 0, 0),
             (2, -width, graph.south, width, 1), (3, width, graph.south, 0, 0))
    onward = [[step for step in steps if step[0] != d ^ 1] for d in range(5)]

    budget = max(MIN_EXPANSION_BUDGET, MAX_EXPANSIONS_PER_NODE * len(xs) * len(ys))
    expansions = 0
    heappop, heappush = heapq.heappop, heapq.heappush

    # A state is a node and the direction it was reached in, and links to
    # the nodes before it.
    queue: List[Tuple[float, float, int, int, int, Optional[tuple]]] = [
        (0, 0, 0, source, came, None)]

    # Cheapest cost each state was queued at, and each node's estimate.
    best: Dict[int, float] = {5 * source + came: 0.0}
    estimates: Dict[int, float] = {}

    counter = 1

    while queue:
        expansions += 1
        if expansions > budget:
            raise RuntimeError(
                f"routing {start} -> {goal} expanded {expansions} states over "
                f"{len(xs) * len(ys)} graph nodes, past the {budget} this graph "
                f"is allowed, without settling. The search is not converging: "
                f"suspect a coordinate that does not compare, or a cost that "
                f"keeps falling."
            )
        _, g, _, node, came, parent = heappop(queue)

        if node == target:
            path = [node]
            while parent is not None:
                node, parent = parent
                path.append(node)
            return [start] + [(xs[k % width], ys[k // width]) for k in path[-2::-1]]

        if best[5 * node + came] < g:
            continue
        link = (node, parent)
        row, col = divmod(node, width)
        x, y = xs[col], ys[row]

        for d, step, clear, before, back in onward[came]:
            if not clear[node - before]:
                continue
            neighbor = node + step
            if neighbor == target and d == out:
                continue

            if d < 2:
                gap = col - back
                cost = g + (xs[gap + 1] - xs[gap])
                crossed, at = in_col_gap[gap], y
            else:
                gap = row - back
                cost = g + (ys[gap + 1] - ys[gap])
                crossed, at = in_row_gap[gap], x
            penalty = penalties.get(4 * node + d)
            if penalty:
                cost += penalty
            if crossed:
                cost += CROSSING_PENALTY * _around(crossed, at)

            # Charge passing straight through another line's arrowhead.
            if d == came:
                crossed = head_on_col[col] if d < 2 else head_on_row[row]
                if crossed:
                    cost += NOZZLE_PENALTY * _around(crossed, at)

            if d < 2:
                if is_recycle:
                    if row not in recycle_rows:
                        cost += (xs[gap + 1] - xs[gap]) * 10.0
                elif row in recycle_rows:
                    cost += 100000.0

            if d == came:
                crossed = on_col[col] if d < 2 else on_row[row]
                if crossed:
                    cost += CROSSING_PENALTY * _around(crossed, at)
            elif came < 4:
                cost += bend

            if neighbor == target and goal_dir:
                cost += at_goal if d == out ^ 1 else bend - SIDE_ARRIVAL_TIE

            state = 5 * neighbor + d
            seen = best.get(state)
            if seen is not None and seen <= cost:
                continue
            best[state] = cost

            h = estimates.get(neighbor)
            if h is None:
                h = estimates[neighbor] = heuristic(
                    (xs[neighbor % width], ys[neighbor // width]), goal, bend, goal_dir)

            counter += 1
            heappush(queue, (cost + h, cost, counter, neighbor, d, link))

    return []
