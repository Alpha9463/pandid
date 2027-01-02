"""Check obstacle geometry, path search, crossing pricing, and the default router."""

import heapq
import itertools
import re
import warnings
from collections.abc import Callable

import pytest

from pandid import ControlValve, ShellAndTubeExchanger
from pandid.flowsheet import Flowsheet
from pandid.geometry import Route
from pandid.route_geometry import SNAP
from pandid.streams import Stream
from pandid.units import Feed, Fitting, HeatExchanger, Product, Pump, Valve, Vessel
from pandid.portgeom import outward_dir
from pandid.routing import DefaultRouter, _fallback_path
from pandid.routing import astar
from pandid.routing.astar import CrossingIndex, committed_segments, find_path
from pandid.routing.visibility import TAG_CLEAR, LaneGrid, Rect, VisibilityGraph


#: Blocker width, height, label side and corner; whether the router recovers
#: exits; whether the blocker hides the feed's nominal projection from the
#: graph; whether the line is drawn as a fallback; and whether that runs
#: through the blocker.
_BLOCKED_NOZZLES = {
    "reachable-lane": ((44, 44, "bottom"), (83, 78), True, False, False),
    "sealed-nozzle": ((44, 44, "bottom"), (60, 78), True, True, True),
    "blocked-stub": ((12, 40, "center"), (68, 80), False, True, False),
}


@pytest.mark.parametrize("case", list(_BLOCKED_NOZZLES))
def test_a_blocked_nozzle_escapes_by_a_reachable_lane_or_reports_its_fallback(case: str) -> None:
    """Check that a blocked nozzle stub routes clear, or falls back round the blocker or reported."""
    (width, height, side), corner, hidden, fallback, through = _BLOCKED_NOZZLES[case]
    fs = Flowsheet(case)
    feed = fs.add(Feed("F")).pin(x=60, y=100)
    product = fs.add(Product("P")).pin(x=400, y=100)
    blocker = fs.add(Pump("Blocker", width=width, height=height, label_pos=side))
    blocker.pin(x=corner[0], y=corner[1])
    stream = fs.connect(feed.outlet, product.inlet)
    fs.layout()
    graph = VisibilityGraph(fs)
    assert graph.holds(graph.port_projs[("F", "outlet")]) is not hidden

    fs.route()

    assert stream.route is not None and stream.route.used_fallback is fallback
    assert feed.frame is not None and product.frame is not None and blocker.frame is not None
    assert [(f.x, f.y) for f in (feed.frame, product.frame, blocker.frame)] == [
        (10.0, 75.0),
        (400.0, 75.0),
        corner,
    ]
    assert any(issue.code == "route-crosses-unit" for issue in fs.validate()) is through


def test_a_default_router_takes_no_attribute() -> None:
    """Check that assigning an option to a ``DefaultRouter`` raises."""
    with pytest.raises(AttributeError, match="recover_exits"):
        setattr(DefaultRouter(), "recover_exits", False)


def test_rect_intersection():
    """Count segment contact with the rectangle's edge."""
    r = Rect(10, 20, 10, 20)
    # Intersect a segment that passes through.
    assert r.intersects_segment(5, 15, 25, 15)
    # Intersect a segment that lies on the edge.
    assert r.intersects_segment(10, 5, 10, 25)
    # Miss a segment that lies outside.
    assert not r.intersects_segment(5, 5, 25, 5)


@pytest.mark.parametrize("valve_at", [(440, 170), (446, 150)])
def test_a_lane_beside_a_tag_or_its_own_unit_stays_a_way_through(valve_at):
    """Route a cooler's outlet up the narrow lane between it and its valve."""
    fs = Flowsheet("product cooler")
    cooler = fs.add(ShellAndTubeExchanger("E-101")).pin(x=360, y=180)
    valve = fs.add(ControlValve("TV-101")).pin(x=valve_at[0], y=valve_at[1])
    feed, product = fs.add(Feed("Feed")), fs.add(Product("Product"))
    cws, cwr = fs.add(Feed("CWS")), fs.add(Product("CWR"))
    fs.connect(feed.outlet, cooler.tube_in)
    fs.connect(cooler.tube_out, valve.inlet)
    fs.connect(valve.outlet, product.inlet)
    fs.connect(cws.outlet, cooler.shell_in)
    fs.connect(cooler.shell_out, cwr.inlet)
    fs.add_control_loop("T", 101, measuring=cooler, acting_on=valve)
    fs.to_svg(diagram="p&id")
    # The narrow lane leaves the transmitter's tap no room beside the outlet.
    found = [i.code for i in fs.validate(diagram="p&id") if i.code != "tap-along-line"]
    assert found == []


def _hairline_runs(points: list[tuple[float, float]]) -> list[tuple[tuple[float, float], ...]]:
    """Return each run of a route shorter than ``SNAP``."""
    return [
        (p, q) for p, q in zip(points, points[1:]) if 0 < abs(p[0] - q[0]) + abs(p[1] - q[1]) < SNAP
    ]


def test_nozzles_out_of_line_by_rounding_error_are_joined_straight():
    """Route one straight run between nozzles 1e-14 px out of line."""
    fs = Flowsheet("rounding error")
    feed = fs.add(Feed("F")).pin(port="outlet", x=100, y=200.3)
    product = fs.add(Product("P")).pin(port="inlet", x=400, y=200.1 + 0.2)
    line = fs.connect(feed.outlet, product.inlet)
    fs.route()
    assert line.route is not None
    assert not _hairline_runs(line.route.waypoints), line.route.waypoints


def test_a_lane_a_pixel_off_a_unit_carries_no_route_along_it():
    """Route round a vessel rather than along a lane a pixel under it."""
    fs = Flowsheet("lane beside an edge")
    feed = fs.add(Feed("F")).pin(port="outlet", x=100, y=100)
    product = fs.add(Product("P")).pin(port="inlet", x=700, y=100)
    fs.add(Vessel("V-1", width=60, height=100)).pin(x=380, y=50)
    # V-2's lower lane runs one pixel under V-1.
    fs.add(Vessel("V-2", width=60, height=86)).pin(x=1000, y=50)
    line = fs.connect(feed.outlet, product.inlet)
    fs.route()
    assert line.route is not None
    # V-1's bottom edge is at y=150.
    assert all(abs(y - 150.0) >= 2.0 for _, y in line.route.waypoints), line.route.waypoints
    assert "route-along-unit" not in {issue.code for issue in fs.validate()}


def test_a_box_closes_the_gaps_it_reaches_into():
    """Close each gap a box overlaps, its edges included, and no gap it only meets at an end."""

    def gaps(lo: float, hi: float, across: tuple[float, float] = (-1.0, 1.0)) -> list[int]:
        """Return the gaps on the lane y=0, and on x=0 once turned, past a box ``lo`` to ``hi``."""
        lanes = [0.0, 10.0, 20.0, 30.0, 40.0]
        east = LaneGrid(lanes, [0.0], [Rect(lo, hi, *across)], []).east
        south = LaneGrid([0.0], lanes, [Rect(*across, lo, hi)], []).south
        assert east == south
        assert east[-1] == 0, "a gap leads off the last lane"
        return list(east[:-1])

    # Close every gap a box reaches into from between two lanes.
    assert gaps(15.0, 25.0) == [1, 0, 0, 1]
    # Keep the gaps that only touch the box's ends.
    assert gaps(20.0, 30.0) == [1, 1, 0, 1]
    assert gaps(0.0, 10.0) == [0, 1, 1, 1]
    # Keep every gap past either end of the lane, and close all a longer box covers.
    assert gaps(50.0, 60.0) == gaps(-20.0, -10.0) == [1, 1, 1, 1]
    assert gaps(-5.0, 45.0) == [0, 0, 0, 0]
    # Close a lane that runs along the box's side, and keep one beside it.
    assert gaps(-5.0, 45.0, (0.0, 9.0)) == gaps(-5.0, 45.0, (-9.0, 0.0)) == [0, 0, 0, 0]
    assert gaps(-5.0, 45.0, (0.5, 9.0)) == [1, 1, 1, 1]
    # A box with no width closes only the gap it stands in.
    assert gaps(15.0, 15.0) == [1, 0, 1, 1]
    assert gaps(20.0, 20.0) == [1, 1, 1, 1]
    # Build a grid with no lanes.
    assert LaneGrid([], [], [], []).node((0.0, 0.0)) is None


def test_the_obstacle_index_sees_what_an_exhaustive_scan_sees():
    """Match the indexed graph to an exhaustive obstacle scan."""
    fs = Flowsheet("obstacle index")
    feed = fs.add(Feed("Raw Feed")).pin(x=40, y=200)
    pump = fs.add(Pump("P-101", label_pos="bottom")).pin(x=180, y=180)
    hx = fs.add(HeatExchanger("E-101", width=120, height=60, label_pos="left")).pin(x=320, y=170)
    # Align the vessel with E-101's right edge (x=440) and label band (y=290).
    drum = fs.add(Vessel("V-101", width=90, height=140, label_pos="right")).pin(x=440, y=290)
    valve = fs.add(Valve("FV-101", label_pos="top")).pin(x=620, y=200)
    prod = fs.add(Product("To Unit 200")).pin(x=760, y=200)

    fs.connect(feed.outlet, pump.suction)
    fs.connect(pump.discharge, hx.tube_in)
    fs.connect(hx.tube_out, drum.inlet)
    fs.connect(drum.outlet, valve.inlet)
    fs.connect(valve.outlet, prod.inlet)
    fs.layout()

    graph = VisibilityGraph(fs)
    points = [(x, y) for y in graph.ys for x in graph.xs]
    assert len(graph.obstacles) >= 8 and len(points) >= 500  # Require a non-trivial graph.

    scanned = [
        not any(o.x_min < x < o.x_max and o.y_min < y < o.y_max for o in graph.obstacles)
        for x, y in points
    ]
    assert [graph.holds(point) for point in points] == scanned

    for lanes, neighbours in ((graph.xs, graph.ys), (graph.ys, graph.xs)):
        across = lanes is graph.xs
        for other in neighbours:
            for a, b in zip(lanes, lanes[1:]):
                p, q = ((a, other), (b, other)) if across else ((other, a), (other, b))
                clear = not any(o.intersects_segment(*p, *q) for o in graph.obstacles)
                there, back = graph.edges_between(p, q)
                assert graph.edges_between(q, p) == (back, there)
                assert (there in graph.clear_edges(p)) is clear
                assert (back in graph.clear_edges(q)) is clear


def test_outward_dir():
    """Name the box edge nearest a port coordinate."""
    assert outward_dir(0, 50, 100, 100) == "W"
    assert outward_dir(100, 50, 100, 100) == "E"
    assert outward_dir(50, 0, 100, 100) == "N"
    assert outward_dir(50, 100, 100, 100) == "S"


def test_router_integration():
    """Route around a vessel that blocks both fallback corners."""
    fs = Flowsheet("test")
    f = fs.add(Feed("F"))
    p = fs.add(Product("P"))
    # Block both L-shaped fallbacks so only a searched route can pass.
    wall = fs.add(Vessel("V-101", width=50, height=250))

    # Pin every unit to fix the geometry.
    f.pin(x=0, y=0)
    p.pin(x=200, y=200)
    wall.pin(x=100, y=0)

    s = fs.connect(f.outlet, p.inlet)
    fs.route()

    assert s.route is not None
    wp = s.route.waypoints
    # Check the endpoints, orthogonality, and that the route turns.
    graph = VisibilityGraph(fs)
    assert wp[0] == pytest.approx(graph.port_anchors[("F", "outlet")])
    assert wp[-1] == pytest.approx(graph.port_anchors[("P", "inlet")])
    for (x1, y1), (x2, y2) in zip(wp, wp[1:]):
        assert abs(x1 - x2) < 0.5 or abs(y1 - y2) < 0.5, f"diagonal segment in {wp}"
    turns = {
        ("E" if x2 > x1 else "W") if abs(x1 - x2) >= 0.5 else ("S" if y2 > y1 else "N")
        for (x1, y1), (x2, y2) in zip(wp, wp[1:])
        if abs(x1 - x2) >= 0.5 or abs(y1 - y2) >= 0.5
    }
    assert len(turns) >= 2, f"expected an orthogonal step, got {wp}"

    # Check every segment, including both nozzle stubs, against every box.
    for a, b in zip(wp, wp[1:]):
        hit = [o for o in graph.obstacles if o.intersects_segment(a[0], a[1], b[0], b[1])]
        assert not hit, f"segment {a}->{b} of {wp} runs through {hit}"


def test_no_obstacle_intersection():
    """Route around a drum that blocks both fallback corners."""
    from pandid.units import Separator, Compressor

    fs = Flowsheet("intersect_test")
    v = fs.add(Separator("V1"))
    c = fs.add(Compressor("C1"))
    drum = fs.add(Vessel("V-102", width=60, height=120))

    # Place the drum across the straight line between the two nozzles.
    v.pin(x=0, y=100)
    c.pin(x=200, y=100)
    drum.pin(x=90, y=40)

    s = fs.connect(v.vapor, c.suction)
    fs.route()

    graph = VisibilityGraph(fs)

    # Require a drawn route before checking it against obstacles.
    assert s.route is not None and s.route.waypoints, "V1 -> C1 was not routed"
    pts = s.route.waypoints
    assert pts[0] == pytest.approx(graph.port_anchors[("V1", "vapor")])
    assert pts[-1] == pytest.approx(graph.port_anchors[("C1", "suction")])

    # Exempt only the first and last segments from their own unit and label.
    stubs = {0, len(pts) - 2}
    for i, ((x1, y1), (x2, y2)) in enumerate(zip(pts, pts[1:])):
        for obs in graph.obstacles:
            if i in stubs:
                own = v.frame if i == 0 else c.frame
                if obs.x_min == own.x and obs.y_min == own.y:
                    continue
                if obs.y_max == own.y:
                    continue

            assert not obs.intersects_segment(x1, y1, x2, y2), (
                f"Segment {pts[i]}->{pts[i + 1]} intersects obstacle {obs}"
            )


def test_the_fallback_l_is_checked_against_the_obstacles():
    """Choose the fallback corner that crosses fewer obstacles."""
    start, start_proj = (0.0, 0.0), (25.0, 0.0)
    goal_proj, goal = (100.0, 100.0), (100.0, 125.0)
    across = [start, start_proj, (100.0, 0.0), goal_proj, goal]
    down = [start, start_proj, (25.0, 100.0), goal_proj, goal]

    # Take the across-first order when nothing is in the way.
    assert _fallback_path(start, start_proj, goal_proj, goal, []) == across

    # Take the other order when a box sits on the across-first leg.
    on_across = Rect(40.0, 60.0, -10.0, 10.0)
    assert _fallback_path(start, start_proj, goal_proj, goal, [on_across]) == down

    # Draw the across-first order when both legs are blocked.
    on_down = Rect(40.0, 60.0, 90.0, 110.0)
    assert _fallback_path(start, start_proj, goal_proj, goal, [on_across, on_down]) == across


def test_the_fallback_runs_a_z_along_a_clear_lane_where_both_ls_are_blocked():
    """Draw a Z through a clear lane where both L orders hit a box, and keep a clear L."""
    start, start_proj = (0.0, 0.0), (25.0, 0.0)
    goal_proj, goal = (100.0, 100.0), (100.0, 125.0)
    across = [start, start_proj, (100.0, 0.0), goal_proj, goal]
    on_across, on_down = Rect(40.0, 60.0, -10.0, 10.0), Rect(10.0, 40.0, 90.0, 110.0)
    blocked = [on_across, on_down]

    # Keep the L where no lane clears, and where no lanes are given.
    assert _fallback_path(start, start_proj, goal_proj, goal, blocked, lanes=([], [])) == across
    assert _fallback_path(start, start_proj, goal_proj, goal, blocked, lanes=None) == across
    # The x=70 lane runs into the box on the across leg; the y=50 lane is clear.
    z = [start, start_proj, (25.0, 50.0), (100.0, 50.0), goal_proj, goal]
    assert _fallback_path(start, start_proj, goal_proj, goal, blocked, lanes=([70.0], [50.0])) == z
    # Keep a clear L over any Z.
    assert _fallback_path(start, start_proj, goal_proj, goal, [], lanes=([70.0], [50.0])) == across


def test_the_fallback_l_also_breaks_an_obstacle_tie_on_a_drawn_crossing():
    """Break an obstacle tie by the number of recorded lines crossed."""
    start, start_proj = (0.0, 0.0), (25.0, 0.0)
    goal_proj, goal = (100.0, 100.0), (100.0, 125.0)
    across = [start, start_proj, (100.0, 0.0), goal_proj, goal]
    down = [start, start_proj, (25.0, 100.0), goal_proj, goal]

    # Take the across-first order without a crossing index.
    assert _fallback_path(start, start_proj, goal_proj, goal, []) == across

    # Record a vertical line at x=50 that only the across-first leg crosses.
    index = CrossingIndex()
    index.v[50.0] = [(-10.0, 10.0)]
    assert _fallback_path(start, start_proj, goal_proj, goal, [], index) == down

    # Rank an obstacle on the down leg above the recorded crossing.
    on_down = Rect(10.0, 40.0, 90.0, 110.0)
    assert _fallback_path(start, start_proj, goal_proj, goal, [on_down], index) == across


def test_the_fallback_drops_a_corner_that_repeats_the_projection():
    """Omit a corner that coincides with an escape node."""
    start, start_proj = (0.0, 0.0), (25.0, 0.0)
    goal_proj, goal = (25.0, 100.0), (25.0, 125.0)
    path = _fallback_path(start, start_proj, goal_proj, goal, [])
    assert path == [start, start_proj, goal_proj, goal]
    assert len(set(path)) == len(path)


def _straight_run(bad=None):
    """Build a feed, heat exchanger, and product in one row."""
    fs = Flowsheet("Non-finite")
    feed = fs.add(Feed("Raw Feed")).pin(x=0, y=100)
    hx = fs.add(HeatExchanger("E-101"))
    prod = fs.add(Product("To Unit 200")).pin(x=400, y=100)
    fs.connect(feed.outlet, hx.shell_in)
    fs.connect(hx.shell_out, prod.inlet)
    hx.pin(x=200.0 if bad is None else bad, y=100.0)
    return fs


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_non_finite_placement_is_refused_rather_than_routed_for_ever(bad):
    """Reject a non-finite coordinate before the path search starts."""
    with pytest.raises(ValueError, match="E-101: pin x must be a finite number"):
        _straight_run(bad)
    fs = _straight_run()
    fs.layout()
    frame = fs.units[1].frame
    assert frame is not None
    frame.x = bad
    with pytest.raises(ValueError, match="E-101 has a non-finite x="):
        fs.route()


def test_the_router_keeps_lines_off_the_tag_the_renderer_draws():
    """Block the halo drawn behind a tag and a pen beside it, and nothing for no tag."""
    fs = Flowsheet("tag-obstacle")
    name = "V-101-FEED-SURGE-DRUM-FIRST-STAGE"
    fs.add(Vessel(name, label_pos="top")).pin(x=300, y=200)
    element = fs.add(Fitting("FE-303", variant="venturi")).pin(x=100, y=400)
    fs.add_balloon(element, face="S", offset=46)
    fs.layout()
    graph = VisibilityGraph(fs)
    bodies = {id(rect) for _, rect in graph.body_obstacles}
    labels = [rect for rect in graph.obstacles if id(rect) not in bodies]
    svg = fs.to_svg(check=False)
    halo = re.search(rf'<rect [^>]*width="([\d.]+)"[^>]*/>\s*<text [^>]*>{name}</text>', svg)
    assert halo is not None
    assert [round(rect.x_max - rect.x_min, 1) for rect in labels] == [
        round(float(halo.group(1)) + 2 * TAG_CLEAR, 1)
    ]


def test_the_search_is_bounded_by_the_size_of_the_graph():
    """Stop a search that exceeds its expansion budget."""
    fs = _straight_run()
    fs.layout()
    original = (astar.MAX_EXPANSIONS_PER_NODE, astar.MIN_EXPANSION_BUDGET)
    astar.MAX_EXPANSIONS_PER_NODE, astar.MIN_EXPANSION_BUDGET = 0, 0
    try:
        with pytest.raises(RuntimeError, match="not converging"):
            fs.route()
    finally:
        astar.MAX_EXPANSIONS_PER_NODE, astar.MIN_EXPANSION_BUDGET = original

    # Route the same sheet with the default budget.
    fs = _straight_run()
    fs.route()
    assert all(s.route and s.route.waypoints for s in fs.streams)


def test_find_path_names_the_endpoint_it_cannot_search_from():
    """Reject a non-finite start or goal by name."""
    fs = _straight_run()
    fs.layout()
    graph = VisibilityGraph(fs)
    node = (graph.xs[0], graph.ys[0])
    with pytest.raises(ValueError, match="non-finite start"):
        find_path(graph, (float("nan"), 0.0), node)
    with pytest.raises(ValueError, match="non-finite goal"):
        find_path(graph, node, (0.0, float("inf")))


# Pricing drawn crossings.


def test_committed_segments_merges_a_straight_run_into_one_span():
    """Merge collinear waypoints into one segment."""
    path = [(602.0, 450.0), (615.0, 450.0), (640.0, 450.0)]
    assert committed_segments(path) == [("h", 450.0, 602.0, 640.0)]


def test_committed_segments_merges_across_a_repeated_point_on_the_same_axis():
    """Merge two same-axis segments that meet at a repeated waypoint."""
    path = [(0.0, 0.0), (10.0, 0.0), (10.0, 0.0), (20.0, 0.0)]
    assert committed_segments(path) == [("h", 0.0, 0.0, 20.0)]


def test_crossing_index_is_strict_interior_only():
    """Count a crossing only strictly inside a recorded span."""
    index = CrossingIndex()
    index.record([(0.0, 0.0), (100.0, 0.0)])  # Record y=0 for x in [0, 100].

    # Count a vertical run through the span's interior.
    assert index.crosses((50.0, 0.0), "v")
    # Treat a span endpoint as a tee, not a crossing.
    assert not index.crosses((100.0, 0.0), "v")
    assert not index.crosses((0.0, 0.0), "v")
    # Ignore a point off the recorded lane.
    assert not index.crosses((50.0, 5.0), "v")
    # Ignore the other axis, which reads vertical spans.
    assert not index.crosses((50.0, 0.0), "h")


def test_crossing_index_crosses_counts_rather_than_answers_yes_or_no():
    """Return the number of recorded spans crossed at a point."""
    index = CrossingIndex()
    index.record([(0.0, 0.0), (100.0, 0.0)])
    assert index.crosses((50.0, 0.0), "v") == 1

    index.record([(0.0, 0.0), (100.0, 0.0)])  # Record a second stream on the line.
    assert index.crosses((50.0, 0.0), "v") == 2

    # Return a falsy zero when nothing is crossed.
    assert not index.crosses((50.0, 5.0), "v")


def _graph(*paths: list[tuple[float, float]]) -> LaneGrid:
    """Build a grid whose only clear gaps join consecutive points of each path."""
    xs, ys = (sorted({point[k] for path in paths for point in path}) for k in (0, 1))
    graph = LaneGrid(xs, ys, [], [])
    graph.east[:] = graph.south[:] = bytes(len(xs) * len(ys))
    for path in paths:
        for a, b in zip(path, path[1:]):
            m, n = graph.node(a), graph.node(b)
            assert m is not None and n is not None
            step, clear = (1, graph.east) if a[1] == b[1] else (len(xs), graph.south)
            for node in range(min(m, n), max(m, n), step):
                clear[node] = 1
    return graph


def test_a_route_that_crosses_two_streams_costs_twice():
    """Charge one crossing penalty per stream crossed."""
    graph = _graph([(0.0, 0.0), (40.0, 0.0)])

    clear = _final_g(graph, (0.0, 0.0), (40.0, 0.0), None, "W")

    one = CrossingIndex()
    one.v[40.0] = [(-10.0, 10.0)]
    crossing_one = _final_g(graph, (0.0, 0.0), (40.0, 0.0), None, "W", crossing_index=one)

    two = CrossingIndex()
    two.v[40.0] = [(-10.0, 10.0), (-10.0, 10.0)]  # Add a second stream on the span.
    crossing_two = _final_g(graph, (0.0, 0.0), (40.0, 0.0), None, "W", crossing_index=two)

    assert crossing_one == pytest.approx(clear + astar.CROSSING_PENALTY)
    assert crossing_two == pytest.approx(clear + 2 * astar.CROSSING_PENALTY)


def test_crossing_index_protects_a_stubs_whole_span_not_just_its_ends():
    """Count a crossing anywhere inside a span recorded from two points."""
    index = CrossingIndex()
    index.record([(602.0, 450.0), (640.0, 450.0)])
    assert index.crosses((617.0, 450.0), "v")


def test_a_bend_and_length_tie_breaks_towards_the_route_that_does_not_cross():
    """Prefer the tied route that crosses no recorded line."""
    graph = _graph(
        [(0, 0), (0, 10), (20, 10), (40, 10), (40, 0)],
        [(0, 0), (0, -10), (20, -10), (40, -10), (40, 0)],
    )

    # Record a vertical run that only the north route crosses.
    crosses_north = CrossingIndex()
    crosses_north.v[20] = [(0.0, 20.0)]
    south = find_path(graph, (0, 0), (40, 0), "E", None, crossing_index=crosses_north)
    assert (20, 10) not in south, f"took the crossing route: {south}"
    assert (20, -10) in south, f"did not take the free alternative: {south}"

    # Record the mirrored run to confirm the graph favours neither side.
    crosses_south = CrossingIndex()
    crosses_south.v[20] = [(-20.0, 0.0)]
    north = find_path(graph, (0, 0), (40, 0), "E", None, crossing_index=crosses_south)
    assert (20, -10) not in north, f"took the crossing route: {north}"
    assert (20, 10) in north, f"did not take the free alternative: {north}"


def test_a_crossing_is_kept_rather_than_bought_off_with_two_more_bends():
    """Accept a crossing rather than add two bends to avoid it."""
    graph = _graph(
        [(0, 0), (0, 10), (20, 10), (40, 10), (40, 0)],
        [(0, 0), (0, -10), (20, -10), (20, -30), (40, -30), (40, 0)],
    )

    index = CrossingIndex()
    index.v[20] = [(0.0, 20.0)]  # Cross the north route at (20, 10).
    routed = find_path(graph, (0, 0), (40, 0), "E", None, crossing_index=index)
    assert (20, 10) in routed, f"detoured two extra bends to dodge a crossing: {routed}"


def test_a_route_goes_round_rather_than_cross_an_arrowhead():
    """Pay a longer route of the same bends to cross clear of a nozzle."""
    graph = _graph(
        [(0, 0), (0, 10), (20, 10), (40, 10), (40, 0)],
        [(0, 0), (0, -30), (20, -30), (40, -30), (40, 0)],
    )
    assert (20, 10) in find_path(graph, (0, 0), (40, 0), "E", None)

    heads = CrossingIndex()
    heads.record([(20, 4), (20, 16)])  # an arrowhead the north route crosses
    routed = find_path(graph, (0, 0), (40, 0), "E", None, nozzle_index=heads)
    assert (20, -30) in routed, f"crossed the arrowhead: {routed}"


def _final_g(graph, start, goal, start_dir, goal_dir, crossing_index=None):
    """Return the cost of the state ``find_path`` stops on."""
    original = heapq.heappop
    popped: list = []

    def logging_pop(heap):
        """Pop one search state and keep a copy."""
        item = original(heap)
        popped.append(item)
        return item

    heapq.heappop = logging_pop
    try:
        result = find_path(graph, start, goal, start_dir, goal_dir, crossing_index=crossing_index)
    finally:
        heapq.heappop = original
    assert result, f"no route found in a graph built to have exactly one: {popped}"
    return popped[-1][1]


def test_a_crossing_at_the_terminal_is_never_worth_a_bend():
    """Cross a line at the goal rather than turn into the stub to dodge it."""
    graph = _graph(
        [(0.0, -20.0), (0.0, 0.0), (20.0, 0.0)],  # Arrive in line with the stub.
        [(0.0, -20.0), (20.0, -20.0), (20.0, 0.0)],  # Arrive from the side.
    )

    index = CrossingIndex()
    index.v[20.0] = [(-30.0, 30.0)]  # Place the goal strictly inside the span.

    routed = find_path(graph, (0.0, -20.0), (20.0, 0.0), None, "W", crossing_index=index)
    assert (0.0, 0.0) in routed, f"bought a bend to dodge a 10px crossing: {routed}"
    assert (20.0, -20.0) not in routed, f"bought a bend to dodge a 10px crossing: {routed}"


@pytest.mark.parametrize("index", [None, CrossingIndex()], ids=["no-index", "empty-index"])
def test_a_side_arrival_pays_the_bend_it_draws_into_the_goal_stub(
    index: CrossingIndex | None,
) -> None:
    """Prefer the arrival in line with the goal stub, one bend fewer."""
    inline = [(0.0, 0.0), (40.0, 0.0), (40.0, 20.0)]
    side = [(0.0, 0.0), (0.0, 20.0), (40.0, 20.0)]
    graph = _graph(inline, side)
    dearer = {graph.edges_between(*inline[:2])[0]: 5.0}  # Make the inline arrival 5 px dearer.
    routed = find_path(graph, (0.0, 0.0), (40.0, 20.0), None, "N", dearer, crossing_index=index)
    assert routed == inline, f"turned into the stub from the side: {routed}"


def test_a_side_arrival_wins_a_tie_with_an_inline_arrival() -> None:
    """Keep the side arrival when both draw two bends over the same length."""
    inline = [(0.0, 0.0), (0.0, 10.0), (40.0, 10.0), (40.0, 20.0)]
    side = [(0.0, 0.0), (0.0, 20.0), (40.0, 20.0)]
    inline_cost = _final_g(_graph(inline), (0.0, 0.0), (40.0, 20.0), None, "N")
    side_cost = _final_g(_graph(side), (0.0, 0.0), (40.0, 20.0), None, "N")
    assert side_cost < inline_cost
    assert side_cost == pytest.approx(inline_cost)

    routed = find_path(_graph(inline, side), (0.0, 0.0), (40.0, 20.0), None, "N")
    assert (0.0, 20.0) in routed, f"broke the tie towards the inline arrival: {routed}"


def test_the_estimate_keeps_every_search_on_a_grid_cheapest(monkeypatch: pytest.MonkeyPatch):
    """Find the cost a blind search finds, for every end and direction."""
    ticks = [0.0, 10.0, 20.0, 30.0]
    graph = _graph(
        *[[(x, y) for x in ticks] for y in ticks],
        *[[(x, y) for y in ticks] for x in ticks],
    )
    points = [(x, y) for x in ticks for y in ticks]
    dirs = [None, "N", "S", "E", "W"]
    for start, goal, start_dir, goal_dir in itertools.product(points, points, dirs, dirs[1:]):
        if start == goal or not find_path(graph, start, goal, start_dir, goal_dir):
            continue
        guided = _final_g(graph, start, goal, start_dir, goal_dir)
        with monkeypatch.context() as patch:
            patch.setattr(astar, "heuristic", lambda *_: 0.0)
            blind = _final_g(graph, start, goal, start_dir, goal_dir)
        assert guided == pytest.approx(blind, abs=1e-9), (start, goal, start_dir, goal_dir)


def test_a_search_keeps_its_choice_among_equal_paths():
    """Return the same one of many equal paths, in every quarter and with lines to cross."""
    ticks = [0.0, 10.0, 20.1, 30.0]
    graph = LaneGrid(ticks, ticks, [], [])
    index = CrossingIndex()
    index.record([(5.0, 0.0), (5.0, 30.0)])
    nw, ne, sw, se = (0.0, 0.0), (30.0, 0.0), (0.0, 30.0), (30.0, 30.0)
    for start, goal, corner in ((nw, se, ne), (se, nw, sw), (ne, sw, se), (sw, ne, se)):
        path = find_path(graph, start, goal, crossing_index=index)
        assert len(path) == 7 and corner in path, (start, goal, path)

    # Pass a box in the middle on its west or north side, whichever way the line runs.
    even = [0.0, 10.0, 20.0]
    graph = LaneGrid(even, even, [Rect(5.0, 15.0, 5.0, 15.0)], [])
    top, bottom, left, right = (10.0, 0.0), (10.0, 20.0), (0.0, 10.0), (20.0, 10.0)
    for a, b, side in ((top, bottom, left), (left, right, top)):
        assert side in find_path(graph, a, b) and side in find_path(graph, b, a)


def test_a_recycle_search_returns_the_cheapest_path():
    """Estimate a recycle's remaining bend at the recycle's own bend cost."""
    west = [(0.0, 0.0), (0.0, 50.0), (0.0, 100.0), (100.0, 100.0)]
    east = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0)]
    graph = _graph(west, east)
    penalties = {graph.edges_between(*east[:2])[0]: 100.0}
    routed = find_path(graph, (0.0, 0.0), (100.0, 100.0), edge_penalties=penalties, is_recycle=True)
    assert routed == west, f"returned the dearer route: {routed}"


def test_committed_segments_refuses_a_diagonal_pair():
    """Reject a diagonal segment instead of guessing its axis."""
    with pytest.raises(ValueError, match="diagonal"):
        committed_segments([(0.0, 0.0), (10.0, 10.0)])


def test_crossing_index_crosses_refuses_an_invalid_axis():
    """Reject an axis other than ``"h"`` or ``"v"``."""
    index = CrossingIndex()
    index.record([(0.0, 0.0), (100.0, 0.0)])
    with pytest.raises(ValueError, match="axis"):
        index.crosses((50.0, 0.0), "garbage")  # type: ignore[arg-type]


def _obstacle_bypass_tie(fs):
    """Add a stream whose north and south bypasses are exactly tied."""
    f = fs.add(Feed("F")).pin(x=0, y=200)
    p = fs.add(Product("P")).pin(x=400, y=200)
    fs.add(Vessel("V-101", width=100, height=100, label_pos="center")).pin(x=150, y=150)
    return fs.connect(f.outlet, p.inlet)


def test_via_waypoints_on_a_shared_track_stay_where_they_were_put():
    """Never move a ``via()`` route to separate it from another line."""
    fs = Flowsheet("via-shared-track")
    f1 = fs.add(Feed("F1")).pin(x=40, y=90)
    p1 = fs.add(Product("P1")).pin(x=560, y=90)
    f2 = fs.add(Feed("F2")).pin(x=40, y=290)
    p2 = fs.add(Product("P2")).pin(x=560, y=290)
    upper = [(100.0, 100.0), (150.0, 100.0), (150.0, 200.0), (450.0, 200.0), (450.0, 100.0)]
    lower = [(100.0, 300.0), (200.0, 300.0), (200.0, 200.0), (400.0, 200.0), (400.0, 300.0)]
    s1 = fs.connect(f1.outlet, p1.inlet).via(list(upper))
    s2 = fs.connect(f2.outlet, p2.inlet).via(list(lower))
    for _ in range(3):
        fs.route()
        assert s1.route is not None and s1.route.waypoints == upper
        assert s2.route is not None and s2.route.waypoints == lower


@pytest.mark.parametrize("x", [175.0, 176.0], ids=["on-a-lane", "off-every-lane"])
def test_a_manual_routes_geometry_is_recorded_for_later_streams(x: float):
    """Record a manual route so a later stream avoids crossing it."""
    fs = Flowsheet("manual-recorded")
    f1 = fs.add(Feed("F1")).pin(x=1000, y=1000)
    p1 = fs.add(Product("P1")).pin(x=1000, y=1000)
    fs.connect(f1.outlet, p1.inlet).via([(x, 100.0), (x, 170.0)])
    stream = _obstacle_bypass_tie(fs)

    fs.layout()
    fs.route()

    assert stream.route is not None
    wp = stream.route.waypoints
    assert 135.0 not in {y for _, y in wp}, f"F -> P crossed the manual route's line: {wp}"
    assert 265.0 in {y for _, y in wp}, f"F -> P did not take the clear (south) bypass: {wp}"


def test_a_diagonal_manual_route_is_recorded_around_its_own_slant():
    """Record the orthogonal legs of a manual route that has a diagonal leg."""
    fs = Flowsheet("diagonal-manual")
    f1 = fs.add(Feed("F1")).pin(x=1000, y=1000)
    p1 = fs.add(Product("P1")).pin(x=1000, y=1000)
    fs.connect(f1.outlet, p1.inlet).via([(175.0, 100.0), (175.0, 170.0), (225.0, 220.0)])
    stream = _obstacle_bypass_tie(fs)

    fs.layout()
    fs.route()

    issues = fs.validate()
    assert any(i.code == "route-diagonal" for i in issues), (
        "the diagonal leg should still be reported by validate()"
    )

    assert stream.route is not None
    wp = stream.route.waypoints
    assert 135.0 not in {y for _, y in wp}, (
        f"F -> P crossed the manual route's orthogonal leg: {wp}"
    )
    assert 265.0 in {y for _, y in wp}, f"F -> P did not take the clear (south) bypass: {wp}"


def test_a_fallback_routes_geometry_is_recorded_for_later_streams():
    """Record a fallback route so a later stream avoids crossing it."""
    fs = Flowsheet("fallback-recorded")
    f1 = fs.add(Feed("F1")).pin(x=175, y=100)
    p1 = fs.add(Product("P1")).pin(x=175, y=170)
    fs.connect(f1.outlet, p1.inlet)
    stream = _obstacle_bypass_tie(fs)

    original_find_path = astar.find_path
    original_penalty = astar.CROSSING_PENALTY

    def forced_empty_for_first(graph, start, *args, **kwargs):
        """Return no path for a search that starts on F1's outlet row."""
        if start[1] == graph.port_anchors[("F1", "outlet")][1]:
            return []
        return original_find_path(graph, start, *args, **kwargs)

    astar.find_path = forced_empty_for_first
    astar.CROSSING_PENALTY = 100.0
    try:
        fs.layout()
        fs.route()
    finally:
        astar.find_path = original_find_path
        astar.CROSSING_PENALTY = original_penalty

    fallback_route = fs.streams[0].route
    assert fallback_route is not None and len(fallback_route.waypoints) > 2, (
        f"F1 -> P1 was not actually forced into the fallback path: {fallback_route}"
    )
    assert stream.route is not None
    wp = stream.route.waypoints
    assert 140.0 not in {y for _, y in wp}, f"F -> P crossed the fallback route's line: {wp}"
    assert 265.0 in {y for _, y in wp}, f"F -> P did not take the clear (south) bypass: {wp}"


def test_a_balloons_tap_line_is_counted_as_a_crossing():
    """Route a line clear of a balloon's tap line where an equal route crosses it."""
    from pandid.route_geometry import stream_polyline
    from pandid.render.svg import tap_lines, tap_route
    from pandid.routing.metrics import crossing_count

    fs = Flowsheet("tap-recorded")
    feed = fs.add(Feed("F")).pin(x=60, y=100)
    product = fs.add(Product("P")).pin(x=600, y=300)
    vessel = fs.add(Vessel("V-1")).pin(x=200, y=120)
    stream = fs.connect(feed.outlet, product.inlet)
    fs.add_instrument("LT", 1, sensing=vessel, face="W", offset=60)
    fs.route()

    taps = [tap_route(u, tap, centre) for u, tap, centre in tap_lines(fs)]
    assert len(taps) == 1
    assert crossing_count([stream_polyline(stream), *taps]) == 0


def test_crossings_along_counts_a_crossing_strictly_inside_the_span_open_on_both_ends():
    """Count recorded spans crossed strictly inside one edge."""
    index = CrossingIndex()
    index.v[50.0] = [(-10.0, 10.0)]
    index.v[100.0] = [(-10.0, 10.0)]  # Lie on the edge's endpoint, not inside it.
    assert index.crossings_along((0.0, 0.0), (100.0, 0.0)) == 1
    index.v[50.0].append((-10.0, 10.0))  # Add a second stream on the span.
    assert index.crossings_along((0.0, 0.0), (100.0, 0.0)) == 2
    # Count nothing for a diagonal or a zero-length edge.
    assert index.crossings_along((0.0, 0.0), (10.0, 10.0)) == 0
    assert index.crossings_along((5.0, 5.0), (5.0, 5.0)) == 0


def test_crossings_along_sees_a_track_added_after_its_own_sorted_cache_was_built():
    """Refresh the sorted track cache when a new track is recorded."""
    index = CrossingIndex()
    index.v[10.0] = [(-10.0, 10.0)]
    assert index.crossings_along((0.0, 0.0), (20.0, 0.0)) == 1  # Build the cache.

    index.record([(50.0, -10.0), (50.0, 10.0)])  # Add a track after the build.
    assert index.crossings_along((0.0, 0.0), (100.0, 0.0)) == 2


def test_find_path_prices_a_crossing_strictly_inside_a_long_edge_not_just_at_a_node():
    """Charge a crossing that lies inside an edge and on no graph node."""
    graph = _graph([(0.0, 0.0), (100.0, 0.0)])

    clear = _final_g(graph, (0.0, 0.0), (100.0, 0.0), None, "W")

    index = CrossingIndex()
    index.v[50.0] = [(-10.0, 10.0)]  # Use x=50, which is not a graph node.
    crossed = _final_g(graph, (0.0, 0.0), (100.0, 0.0), None, "W", crossing_index=index)

    assert crossed == pytest.approx(clear + astar.CROSSING_PENALTY)


def test_separation_keeps_a_run_out_of_the_unit_its_stream_joins() -> None:
    """Move a run off a shared track without passing it through its own end unit."""
    from pandid.geometry import Frame
    from pandid.routing.visibility import Rect
    from pandid.routing.separation import separate_streams
    from pandid.units import Tee

    fs = Flowsheet("own unit")
    feed = fs.add(Feed("F1"))
    tee = fs.add(Tee())
    other_feed = fs.add(Feed("F2"))
    other_product = fs.add(Product("P2"))
    for unit in (feed, other_feed, other_product):
        unit.frame = Frame(x=2000.0, y=2000.0, w=10.0, h=10.0)
    tee.frame = Frame(x=480.0, y=1039.0, w=12.0, h=12.0)
    run = fs.connect(feed.outlet, tee.inlet)
    run.route = Route(
        [
            (712.0, 828.0),
            (712.0, 853.0),
            (712.0, 1037.0),
            (454.0, 1037.0),
            (454.0, 1045.0),
            (480.0, 1045.0),
        ]
    )
    nearby = fs.connect(other_feed.outlet, other_product.inlet)
    nearby.route = Route([(500.0, 1033.0), (700.0, 1033.0), (700.0, 900.0)])

    separate_streams(fs)
    assert run.route is not None
    box = Rect(480.0, 492.0, 1039.0, 1051.0)
    points = run.route.waypoints
    assert not any(box.intersects_segment(*a, *b) for a, b in zip(points, points[1:]))
    assert points != [
        (712.0, 828.0),
        (712.0, 853.0),
        (712.0, 1037.0),
        (454.0, 1037.0),
        (454.0, 1045.0),
        (480.0, 1045.0),
    ]


@pytest.mark.parametrize("start", [1033.0, 1027.0], ids=["nozzle-on-face", "nozzle-inside"])
def test_separation_keeps_a_stretched_segment_out_of_its_streams_end_unit(start: float) -> None:
    """Refuse a track whose stretched first segment runs back through the source."""
    from pandid.geometry import Frame
    from pandid.routing.separation import separate_streams
    from pandid.units import Tee

    fs = Flowsheet("stretched leg")
    source = fs.add(Tee("T1"))
    dest = fs.add(Tee("T2"))
    other_feed = fs.add(Feed("F2"))
    other_product = fs.add(Product("P2"))
    for unit in (other_feed, other_product):
        unit.frame = Frame(x=2000.0, y=2000.0, w=10.0, h=10.0)
    source.frame = Frame(x=706.0, y=1021.0, w=12.0, h=12.0)
    dest.frame = Frame(x=480.0, y=1039.0, w=12.0, h=12.0)
    run = fs.connect(source.branch, dest.inlet)
    original = [(712.0, start), (712.0, 1037.0), (454.0, 1037.0), (454.0, 1045.0), (480.0, 1045.0)]
    run.route = Route(list(original))
    nearby = fs.connect(other_feed.outlet, other_product.inlet)
    nearby.route = Route([(500.0, 1033.0), (700.0, 1033.0), (700.0, 900.0)])

    separate_streams(fs)
    assert run.route is not None
    points = run.route.waypoints
    # The first segment still leaves the source downwards.
    assert points[1][1] > start
    boxes = [Rect(706.0, 718.0, 1021.0, 1033.0), Rect(480.0, 492.0, 1039.0, 1051.0)]
    assert not any(
        box.intersects_segment(*a, *b) for box in boxes for a, b in zip(points[1:], points[2:])
    )
    assert points != original


# The first moves a run whose leg also reaches into the pump; the
# second moves a run past the pump's middle with both legs clear of it.
_BESIDE_A_PUMP = {
    "leg-into-pump": (
        [
            (402.0, 234.5),
            (427.0, 234.5),
            (485.75, 234.5),
            (485.75, 289.0),
            (621.32, 289.0),
            (621.32, 234.5),
            (599.0, 234.5),
            (599.0, 259.5),
        ],
        [(648.42, 294.2), (623.42, 294.2), (623.42, 162.1), (561.7, 162.1), (561.7, 187.1)],
        4,
        1,
    ),
    "run-through-pump": (
        [
            (400.0, 150.0),
            (425.0, 150.0),
            (621.0, 150.0),
            (621.0, 300.0),
            (425.0, 300.0),
            (400.0, 300.0),
        ],
        [(623.0, 330.0), (623.0, 120.0)],
        2,
        0,
    ),
}


@pytest.mark.parametrize(
    ("route", "other", "turn", "other_turn"), _BESIDE_A_PUMP.values(), ids=_BESIDE_A_PUMP.keys()
)
def test_separation_keeps_a_run_out_of_a_unit_its_stream_does_not_join(
    route: list[tuple[float, float]],
    other: list[tuple[float, float]],
    turn: int,
    other_turn: int,
) -> None:
    """Move a run off a shared track without moving it into a pump beside it."""
    from pandid.geometry import Frame
    from pandid.routing.separation import separate_streams

    fs = Flowsheet("unrelated unit")
    pump = fs.add(Pump("P-1"))
    pump.frame = Frame(x=624.0, y=187.0, w=70.0, h=67.0)
    ends = [fs.add(Feed("F1")), fs.add(Product("P1")), fs.add(Feed("F2")), fs.add(Product("P2"))]
    for unit in ends:
        unit.frame = Frame(x=2000.0, y=2000.0, w=10.0, h=10.0)
    run = fs.connect(ends[0].outlet, ends[1].inlet)
    run.route = Route(list(route))
    nearby = fs.connect(ends[2].outlet, ends[3].inlet)
    nearby.route = Route(list(other))

    separate_streams(fs)
    assert run.route is not None and nearby.route is not None
    points = run.route.waypoints
    box = Rect(624.0, 694.0, 187.0, 254.0)
    assert not any(box.intersects_segment(*a, *b) for a, b in zip(points, points[1:]))
    assert abs(points[turn][0] - nearby.route.waypoints[other_turn][0]) >= 6.0 - 1e-9


def test_separation_leaves_a_run_boxed_between_two_units_on_its_track() -> None:
    """Keep a run where it was when every track near it enters a unit."""
    from pandid.geometry import Frame
    from pandid.routing.separation import separate_streams

    fs = Flowsheet("boxed run")
    pump = fs.add(Pump("P-1"))
    pump.frame = Frame(x=624.0, y=187.0, w=70.0, h=67.0)
    valve = fs.add(Valve("FV-202"))
    valve.frame = Frame(x=591.6, y=259.5, w=19.8, h=24.5)
    ends = [fs.add(Feed("F1")), fs.add(Product("P1")), fs.add(Feed("F2")), fs.add(Product("P2"))]
    for unit in ends:
        unit.frame = Frame(x=2000.0, y=2000.0, w=10.0, h=10.0)
    boxed = [
        (664.54, 293.08),
        (639.54, 293.08),
        (626.4, 293.08),
        (626.4, 258.66),
        (609.0, 258.66),
        (609.0, 162.1),
        (561.7, 162.1),
        (561.7, 187.1),
    ]
    run = fs.connect(ends[0].outlet, ends[1].inlet)
    run.route = Route(list(boxed))
    beside = fs.connect(ends[2].outlet, ends[3].inlet)
    beside.route = Route([(558.07, 258.66), (583.07, 258.66), (686.54, 258.66), (686.54, 315.08)])

    separate_streams(fs)
    assert run.route is not None
    points = run.route.waypoints
    bodies = [Rect(624.0, 694.0, 187.0, 254.0), Rect(591.6, 611.4, 259.5, 284.0)]
    assert not any(
        box.intersects_segment(*a, *b) for box in bodies for a, b in zip(points, points[1:])
    )
    assert points == boxed


def test_preview_separated_waypoints_does_not_mutate_and_matches_the_real_pass():
    """Preview separation without changing routes, and match the real pass."""
    from pandid.routing.separation import preview_separated_waypoints, separate_streams

    fs = Flowsheet("preview-vs-real")
    f1 = fs.add(Feed("F1")).pin(x=1000, y=1000)
    p1 = fs.add(Product("P1")).pin(x=1000, y=1000)
    s1 = fs.connect(f1.outlet, p1.inlet)
    s1.route = Route([(0.0, 50.0), (0.0, 100.0), (300.0, 100.0), (300.0, 150.0)])
    f2 = fs.add(Feed("F2")).pin(x=2000, y=1000)
    p2 = fs.add(Product("P2")).pin(x=2000, y=1000)
    s2 = fs.connect(f2.outlet, p2.inlet)
    s2.route = Route([(100.0, 50.0), (100.0, 100.0), (400.0, 100.0), (400.0, 150.0)])

    raw_s1, raw_s2 = list(s1.route.waypoints), list(s2.route.waypoints)
    preview = preview_separated_waypoints(fs.streams, fs.units)

    # Leave the stored waypoints unchanged.
    assert s1.route.waypoints == raw_s1
    assert s2.route.waypoints == raw_s2

    separate_streams(fs)

    # Match the waypoints the real pass writes.
    assert preview[id(s1)] == s1.route.waypoints
    assert preview[id(s2)] == s2.route.waypoints
    # Confirm that the overlapping runs at y=100 were separated.
    assert s1.route.waypoints != raw_s1 or s2.route.waypoints != raw_s2


def test_a_later_streams_recording_uses_separated_not_raw_geometry(monkeypatch):
    """Record the separated route so later streams price its drawn path."""
    from pandid.routing import separation

    def lowered(streams: list[Stream], units: object) -> dict[int, list[tuple[float, float]]]:
        """Return every route 6 px lower, as a separation preview."""
        return {
            id(s): [(x, y + 6.0) for x, y in s.route.waypoints]
            for s in streams
            if s.route is not None
        }

    monkeypatch.setattr(separation, "preview_separated_waypoints", lowered)
    recorded: list[list[tuple[float, float]]] = []
    original_record = CrossingIndex.record

    def spy(self, path):
        """Record one path and keep a copy of it."""
        recorded.append(list(path))
        return original_record(self, path)

    fs = Flowsheet("preview-separation-recorded")
    f1 = fs.add(Feed("F1")).pin(x=1000, y=1000)
    p1 = fs.add(Product("P1")).pin(x=1000, y=1000)
    fs.connect(f1.outlet, p1.inlet).via([(0.0, 50.0), (0.0, 100.0), (300.0, 100.0), (300.0, 150.0)])
    f2 = fs.add(Feed("F2")).pin(x=2000, y=1000)
    p2 = fs.add(Product("P2")).pin(x=2000, y=1000)
    s2 = fs.connect(f2.outlet, p2.inlet).via(
        [(100.0, 50.0), (100.0, 100.0), (400.0, 100.0), (400.0, 150.0)]
    )
    later = fs.add(Product("P3")).pin(x=3400, y=1000)
    fs.connect(fs.add(Feed("F3")).pin(x=3000, y=1000).outlet, later.inlet)

    fs.layout()
    CrossingIndex.record = spy
    try:
        # Keep layout-search trials out of the router's recording spy.
        fs.route(router=DefaultRouter())
    finally:
        CrossingIndex.record = original_record

    assert s2.route is not None
    assert s2.route.waypoints[1][1] == 100.0, f"the via() route moved: {s2.route.waypoints}"
    s2_recordings = [p for p in recorded if p and p[0][0] == 100.0]
    assert s2_recordings, f"s2's geometry was never recorded: {recorded}"
    assert any(p[1][1] == 106.0 for p in s2_recordings), s2_recordings


def test_a_stream_to_a_unit_with_no_frame_is_left_unrouted_with_a_warning(
    same_file: Callable[[str], str],
) -> None:
    """Check that routing before layout skips the stream and says to call layout()."""
    fs = Flowsheet("unplaced")
    feed, product = fs.add(Feed("F")), fs.add(Product("P"))
    line = fs.connect(feed.outlet, product.inlet, name="S1")

    with pytest.warns(
        UserWarning, match=r"'F' has no frame.*Call layout\(\) before route\(\)"
    ) as caught:
        DefaultRouter().route(fs)

    assert line.route is None
    assert [same_file(w.filename) for w in caught] == [same_file(__file__)]


def test_a_stream_to_a_port_the_graph_does_not_anchor_is_left_unrouted_with_a_warning(
    same_file: Callable[[str], str],
) -> None:
    """Check that a stream to a placed unit off the sheet's unit list is skipped and named."""
    fs = Flowsheet("unanchored")
    feed = fs.add(Feed("F")).pin(x=100, y=100)
    product = fs.add(Product("P")).pin(x=400, y=100)
    line = fs.connect(feed.outlet, product.inlet, name="S1")
    fs.layout()
    fs.units.remove(product)

    with pytest.warns(UserWarning, match=r"no anchor for port P\.inlet") as caught:
        DefaultRouter().route(fs)

    assert line.route is None
    assert [same_file(w.filename) for w in caught] == [same_file(__file__)]


def test_a_stream_whose_separated_route_crosses_unpriced_lines_is_routed_clear():
    """Route a stream again where separation drew crossings its search did not price."""
    from _layout_cases import build

    from pandid.route_geometry import stream_polyline
    from pandid.routing.metrics import crossing_count

    fs = build(pinned=True)[0]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fs.route()
    feeds = {s.dest.name: stream_polyline(s) for s in fs.streams if s.dest.owner.name == "S-103"}
    # Separation swaps the two feeds' risers into S-103, crossing them twice.
    assert crossing_count([feeds["feed_1"], feeds["feed_2"]]) == 0
