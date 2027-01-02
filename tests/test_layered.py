"""Check the two-pass layout: equipment by layered drawing, furniture on its pipes."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable

import pytest

from _layout_cases import build as build_biodiesel, build_unpinned
from _render_cases import _script
from pandid import Annotation, Block, Feed, Flowsheet, GravitySeparator, Product, Reactor
from pandid import devices as D, units as U
from _quality import measure_final
from pandid.layout.control import _flaws
from pandid.portgeom import port_point, resolve_port
from pandid.geometry import Frame, Route
from pandid.streams import Stream
from pandid.validate import Issue
from pandid.routing.metrics import real_bends


def _fingerprint(fs: Flowsheet) -> str:
    """Hash the resolved frames, port faces, routes, and convergence state."""
    geometry = {
        "units": [
            (
                u.name,
                None
                if u.frame is None
                else (
                    round(u.frame.x, 6),
                    round(u.frame.y, 6),
                    round(u.frame.w, 6),
                    round(u.frame.h, 6),
                    u.frame.col,
                    u.frame.row,
                    u.frame.orientation,
                    u.frame.mirrored,
                    u.frame.mirror_y,
                    u.frame.label_pos,
                    sorted(u.frame.port_faces.items()),
                ),
            )
            for u in fs.units
        ],
        "streams": [
            (
                s.name,
                None
                if s.route is None
                else (s.route.manual, [(round(x, 6), round(y, 6)) for x, y in s.route.waypoints]),
            )
            for s in fs.streams
        ],
        "converged": fs.route_converged,
    }
    encoded = json.dumps(geometry, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("stem", ["03_control_loop", "07_from_data", "15_demineralised_water"])
def test_layout_repeats_from_author_intent_and_fresh_builds(stem: str) -> None:
    """Draw the same sheet from author intent and from a fresh build."""
    fs, _ = build_unpinned(stem)
    fs.layout()
    fs.route()
    fingerprint = _fingerprint(fs)
    fs.route()
    assert _fingerprint(fs) == fingerprint
    fs.layout()
    fs.route()
    assert _fingerprint(fs) == fingerprint

    fresh, _ = build_unpinned(stem)
    fresh.layout()
    fresh.route()
    assert _fingerprint(fresh) == fingerprint


def _sealed_by_alignment(pinned: bool = False) -> tuple[Flowsheet, Frame, Frame, Route]:
    """Lay out a sheet where lining up S-2's feed with R-1's outlet can seal S-1's exit."""
    fs = Flowsheet("Sealed exit")
    reactor = fs.add(Reactor("R-1"))
    upper = fs.add(GravitySeparator("S-1"))
    lower = fs.add(GravitySeparator("S-2"))
    drain = fs.add(Product("Drain"))
    if pinned:
        reactor.pin(x=50, y=50)
        upper.pin(x=232, y=56)
        lower.pin(x=232, y=185)
        drain.pin(x=432, y=91)
    else:
        reactor.pin(col=0, row=0)
        upper.pin(col=1, row=0)
        lower.pin(col=1, row=1)
        drain.pin(col=2, row=0)
    fs.connect(reactor.outlet, lower.feed)
    underflow = fs.connect(upper.underflow, drain.inlet)
    fs.route()
    assert upper.frame is not None and lower.frame is not None and underflow.route is not None
    return fs, upper.frame, lower.frame, underflow.route


def test_grid_pins_keep_a_connected_exit_clear() -> None:
    """Keep a separator's connected exit clear on a sheet pinned by grid rank."""
    fs, upper, lower, underflow = _sealed_by_alignment()
    assert not underflow.used_fallback
    assert not measure_final(fs).hard_conflicts
    assert lower.y - upper.y_max >= 25
    assert (upper.row, lower.row) == (0, 1)

    fingerprint = _fingerprint(fs)
    fs.route()
    assert _fingerprint(fs) == fingerprint
    fresh = _sealed_by_alignment()[0]
    assert _fingerprint(fresh) == fingerprint


def test_pixel_pins_hold_when_an_exit_is_sealed() -> None:
    """Keep pinned units where the author put them when an exit is sealed."""
    fs, upper, lower, underflow = _sealed_by_alignment(pinned=True)
    assert (upper.x, upper.y, lower.x, lower.y) == (232, 56, 232, 185)
    assert underflow.used_fallback
    assert any(issue.code == "route-crosses-unit" for issue in fs.validate())


def test_default_route_clears_the_unpinned_biodiesel_sheet() -> None:
    """Route the unpinned biodiesel sheet without a line through equipment."""
    fs, _ = build_biodiesel(pinned=False)
    fs.route()

    quality = measure_final(fs)
    assert all(stream.route is not None and not stream.route.used_fallback for stream in fs.streams)
    assert not quality.hard_conflicts and not any(quality.hard)
    assert not any(issue.code == "route-crosses-unit" for issue in fs.validate())


@pytest.mark.parametrize("mirror", [None, "y", True])
def test_a_valve_on_an_upright_leg_runs_along_it(mirror: str | bool | None) -> None:
    """Turn an in-line valve to run along an upright pipe, mirror or not."""
    fs = Flowsheet("Upright valve")
    top = fs.add(U.Tank("T-1"))
    bottom = fs.add(U.Tank("T-2")).nozzle("in_1", "N")
    line = fs.connect(top.ports["out_1"], bottom.ports["in_1"])
    valve = U.Valve("HV-1")
    if mirror is not None:
        valve.pin(mirrored=mirror)
    fs.add(valve, on=line)
    fs.route()

    assert top.frame is not None and valve.frame is not None
    pipe_x = port_point(top, top.frame, "out_1")[0]
    assert valve.frame.orientation in (90, 270)
    for name in ("inlet", "outlet"):
        assert port_point(valve, valve.frame, name)[0] == pytest.approx(pipe_x)
    for stream in fs.streams:
        assert stream.route is not None
        assert real_bends(stream.route.waypoints) == 0


def _upright_line(valve: U.Valve) -> tuple[Flowsheet, U.Valve]:
    """Put a valve on a pipe that runs straight down from one tank into another."""
    fs = Flowsheet("Upright line")
    top = fs.add(U.Tank("T-1"))
    bottom = fs.add(U.Tank("T-2")).nozzle("in_1", "N")
    line = fs.connect(top.ports["out_1"], bottom.ports["in_1"])
    return fs, fs.add(valve, on=line)


def test_a_stated_level_turn_holds_and_round_trips() -> None:
    """Keep a valve level on an upright pipe when its author stated a 0 turn."""
    fs, valve = _upright_line(U.Valve("HV-1").pin(orientation=0))
    fs.route()
    assert valve.frame is not None and valve.frame.orientation == 0

    (entry,) = [u for u in fs.to_dict()["units"] if u["name"] == "HV-1"]
    assert entry["pin"]["orientation"] == 0
    again = Flowsheet.from_dict(fs.to_dict())
    again.route()
    (copy,) = [u for u in again.units if u.name == "HV-1"]
    assert copy.frame is not None and copy.frame.orientation == 0

    loose, free = _upright_line(U.Valve("HV-2").pin(mirrored="y"))
    (entry,) = [u for u in loose.to_dict()["units"] if u["name"] == "HV-2"]
    assert "orientation" not in entry["pin"]
    loose.route()
    assert free.frame is not None and free.frame.orientation in (90, 270)


@pytest.mark.parametrize("pins", [((0, None), (1, None)), ((0, 1), (0, 0))])
def test_grid_pins_win_over_a_stack(pins: tuple[tuple[int, int | None], ...]) -> None:
    """Keep two blocks where their grid pins put them, though their pipe would stack them."""
    fs = Flowsheet("Pinned stack")
    a = fs.add(Block("A", outputs=["S"]))
    b = fs.add(Block("B", inputs=["N"]))
    fs.connect(a.ports["out_1"], b.ports["in_1"])
    for unit, (col, row) in zip((a, b), pins):
        unit.pin(col=col, row=row)
    fs.route()

    assert a.frame is not None and b.frame is not None
    if pins[0][0] != pins[1][0]:
        assert b.frame.x >= a.frame.x_max
    else:
        assert b.frame.y_max <= a.frame.y
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


def test_a_grid_pin_drawn_out_of_order_is_reported() -> None:
    """Report two units drawn in the other order from their column pins."""
    fs = Flowsheet("Swapped")
    a = fs.add(Block("A")).pin(col=0)
    b = fs.add(Block("B")).pin(col=1)
    fs.connect(a.ports["out_1"], b.ports["in_1"])
    fs.layout()
    assert a.frame is not None and b.frame is not None
    a.frame.x, b.frame.x = b.frame.x, a.frame.x

    found = [i for i in fs.validate() if i.code == "pin-not-honored"]
    assert found and "col" in found[0].message


def _line() -> tuple[Flowsheet, Stream]:
    """Return a sheet with one level line from a feed to a product."""
    fs = Flowsheet("Line")
    feed = fs.add(Feed("Feed"))
    product = fs.add(Product("Product"))
    return fs, fs.connect(feed.outlet, product.inlet)


def test_a_stated_mirror_holds_on_a_line() -> None:
    """Keep the mirror its author stated on a control valve set on a line."""
    fs, line = _line()
    valve = fs.add(D.ControlValve("CV-1").pin(mirrored=True), on=line)
    fs.route()

    assert valve.frame is not None and valve.frame.mirrored is True
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


def test_a_station_member_keeps_its_stated_turn() -> None:
    """Keep the turn its author stated on a station's control valve."""
    fs, line = _line()
    station = fs.add_valve_station("CV-101", on=line)
    assert station.control is not None
    station.control.pin(orientation=90)
    fs.route()

    assert station.control.frame is not None and station.control.frame.orientation == 90
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


@pytest.mark.parametrize(
    "kind, port, face",
    [(U.Valve, "inlet", "W"), (D.ControlValve, "outlet", "E"), (D.ControlValve, "inlet", "W")],
)
def test_a_stated_nozzle_face_is_kept_in_every_pose(
    kind: type[U.Valve], port: str, face: str
) -> None:
    """Set a valve with a stated nozzle face on a line, skipping poses that lose it."""
    fs, line = _line()
    valve = fs.add(kind("V-1").nozzle(port, face), on=line)
    fs.route()

    assert valve.frame is not None
    assert resolve_port(valve, valve.frame, port).face == face
    assert not any(measure_final(fs).hard)


def test_row_pins_order_a_whole_stack() -> None:
    """Keep row pins in order down a stack of three, not only between neighbours."""
    fs = Flowsheet("Three")
    a = fs.add(Block("A", outputs=["S"])).pin(col=0, row=2)
    b = fs.add(Block("B", inputs=["N"], outputs=["S"]))
    c = fs.add(Block("C", inputs=["N"])).pin(col=0, row=0)
    fs.connect(a.ports["out_1"], b.ports["in_1"])
    fs.connect(b.ports["out_1"], c.ports["in_1"])
    fs.route()

    assert a.frame is not None and c.frame is not None
    assert c.frame.y_max <= a.frame.y
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


@pytest.mark.parametrize(
    "upper, out, lower, inlet",
    [
        (U.HeatExchanger("A"), "shell_out", U.HeatExchanger("B"), "shell_in"),
        (U.Feeder("A"), "discharge", U.Crusher("B"), "feed"),
        (U.Tank("A"), "out_1", U.Tank("B").nozzle("in_1", "N"), "in_1"),
        (U.Column("A"), "bottoms", U.Tank("B").nozzle("in_1", "N"), "in_1"),
        (U.Separator("A"), "liquid", U.Tank("B").nozzle("in_1", "N"), "in_1"),
    ],
)
def test_a_row_pin_between_two_stacking_units_holds(
    upper: U.Unit, out: str, lower: U.Unit, inlet: str
) -> None:
    """Draw a unit pinned between two units whose pipe would stack them."""
    fs = Flowsheet("Interleaved")
    a = fs.add(upper).pin(col=0, row=0)
    b = fs.add(lower).pin(col=0, row=2)
    c = fs.add(Block("C")).pin(col=0, row=1)
    fs.connect(a.ports[out], b.ports[inlet])
    fs.route()

    assert a.frame is not None and b.frame is not None and c.frame is not None
    assert a.frame.cy < c.frame.cy < b.frame.cy
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


@pytest.mark.parametrize("col", [None, 0])
def test_a_stack_holds_where_unstacking_would_cross_lines(col: int | None) -> None:
    """Keep a stack whose unstacking crosses lines, reporting the row pin it breaks."""
    fs = Flowsheet("Row pins")
    a = fs.add(Block("A", inputs=[], outputs=["S"])).pin(col=0, row=0)
    b = fs.add(Block("B", inputs=["N"], outputs=["E"])).pin(col=col, row=2)
    c = fs.add(Block("C", inputs=["W"], outputs=[])).pin(col=0, row=1)
    d = fs.add(Block("D", inputs=["W"], outputs=["E"])).pin(row=3)
    fs.connect(a.ports["out_1"], b.ports["in_1"])
    fs.connect(b.ports["out_1"], d.ports["in_1"])
    fs.connect(d.ports["out_1"], c.ports["in_1"])
    fs.route()

    assert a.frame is not None and b.frame is not None
    assert c.frame is not None and d.frame is not None
    assert a.frame.cy < b.frame.cy < c.frame.cy
    found = [i for i in fs.validate() if i.code == "pin-not-honored"]
    if col is None:
        assert b.frame.cy < d.frame.cy and not found
    else:
        assert found


def test_a_stack_holds_where_unstacking_would_draw_lines_through_units() -> None:
    """Keep a stack whose unstacking routes lines through units, reporting the row pin."""
    fs = Flowsheet("Recovery")
    a = fs.add(U.Column("T-101")).pin(col=0, row=0)
    b = fs.add(U.Tank("V-101").nozzle("in_1", "N")).pin(col=0, row=2)
    c = fs.add(U.HeatExchanger("E-101")).pin(col=0, row=1)
    feed = fs.add(Feed("Feed")).pin(row=0)
    top = fs.add(Product("Distillate")).pin(col=1, row=1)
    bottoms = fs.add(Product("Bottoms")).pin(row=3)
    fs.connect(a.ports["bottoms"], b.ports["in_1"])
    line = fs.connect(a.ports["overhead"], c.ports["tube_in"])
    fs.connect(feed.ports["outlet"], a.ports["feed_1"])
    fs.connect(c.ports["tube_out"], top.ports["inlet"])
    fs.connect(b.ports["out_1"], bottoms.ports["inlet"])
    valve = fs.add(D.ControlValve("FV-101"), on=line)
    fs.add_control_loop("F", 101, measuring=line, acting_on=valve)
    fs.route()

    assert b.frame is not None and c.frame is not None
    assert b.frame.cy < c.frame.cy
    codes = [i.code for i in fs.validate()]
    assert "pin-not-honored" in codes and "route-crosses-unit" not in codes


@pytest.mark.parametrize("unstacked", [False, True])
def test_a_second_route_redraws_a_sheet_that_tried_unstacking(unstacked: bool) -> None:
    """Draw the same sheet on a second route() after an unstacked layout was refused or kept."""
    fs = Flowsheet("Recovery")
    a = fs.add(U.Column("T-101")).pin(col=0, row=0)
    b = fs.add(U.Tank("V-101").nozzle("in_1", "N")).pin(col=0, row=2)
    c = fs.add(U.HeatExchanger("E-101")).pin(col=0, row=1)
    feed = fs.add(Feed("Feed")).pin(row=0)
    top = fs.add(Product("Distillate")).pin(col=1, row=1)
    bottoms = fs.add(Product("Bottoms")).pin(row=3)
    fs.connect(a.ports["bottoms"], b.ports["in_1"])
    line = fs.connect(a.ports["overhead"], c.ports["tube_in"])
    fs.connect(feed.ports["outlet"], a.ports["feed_1"])
    fs.connect(c.ports["tube_out"], top.ports["inlet"])
    fs.connect(b.ports["out_1"], bottoms.ports["inlet"])
    valve = fs.add(D.ControlValve("FV-101"), on=line)
    fs.add_control_loop("F", 101, measuring=line, acting_on=valve)
    if unstacked:
        feed.pin(row=1)
        bottoms.pin(col=-1, row=None)
        fs.add_instrument("PI", 201, sensing=fs.streams[0])
    fs.route()
    fingerprint = _fingerprint(fs)
    assert (
        a.frame is not None
        and b.frame is not None
        and c.frame is not None
        and (b.frame.cy > c.frame.cy) is unstacked
    )
    fs.route()

    assert _fingerprint(fs) == fingerprint


def test_saved_geometry_put_back_twice_is_unchanged_by_edits_between() -> None:
    """Put back saved frames and routes as saved, after editing the ones put back."""
    fs, line = _line()
    fs.route()
    saved = fs._geometry()
    unit = fs.units[0]
    assert unit.frame is not None and line.route is not None
    x, waypoints = unit.frame.x, list(line.route.waypoints)
    fs._put_geometry(saved, keep_manual=False)
    assert unit.frame is not None and line.route is not None
    unit.frame.x += 50
    line.route.waypoints.append((0.0, 0.0))
    fs._put_geometry(saved, keep_manual=False)

    assert unit.frame is not None and line.route is not None
    assert unit.frame.x == x and line.route.waypoints == waypoints


def test_unstacking_is_tried_on_the_drawing_lanes_won() -> None:
    """Keep the lanes drawing of a bank whose column a row pin would unstack."""
    fs = Flowsheet("Recovery")
    a = fs.add(U.Column("T-101")).pin(col=0, row=0)
    b = fs.add(U.Tank("V-101").nozzle("in_1", "N")).pin(col=0, row=2)
    c = fs.add(U.HeatExchanger("E-101")).pin(col=0, row=1)
    feed = fs.add(Feed("Feed")).pin(col=-1, row=1)
    top = fs.add(Product("Distillate"))
    bottom = fs.add(Product("Bottoms")).pin(row=3)
    splitter = fs.add(U.Splitter("SP-101", n_outlets=6))
    mixer = fs.add(U.Mixer("MX-101", n_inlets=6))
    for source, dest in [
        (a.ports["bottoms"], b.ports["in_1"]),
        (a.ports["overhead"], c.ports["tube_in"]),
        (feed.ports["outlet"], a.ports["feed_1"]),
        (c.ports["tube_out"], splitter.ports["inlet"]),
        (mixer.ports["outlet"], top.ports["inlet"]),
        (b.ports["out_1"], bottom.ports["inlet"]),
    ]:
        fs.connect(source, dest)
    for i, (outlet, inlet) in enumerate(zip(splitter.outlets, mixer.inlets)):
        bank = fs.add(D.ShellAndTubeExchanger(f"E-{i}"))
        fs.connect(outlet, bank.ports["tube_in"])
        fs.connect(bank.ports["tube_out"], inlet)

    for _ in range(2):
        fs.route()
        assert measure_final(fs).crossings <= 1
        assert not [i for i in fs.validate() if i.code == "lines-crowded"]


def test_row_only_pins_hold_beside_a_column_split_by_a_row_pin() -> None:
    """Keep two units pinned by row alone in order beside a column whose stack splits."""
    fs = Flowsheet("Mixed pins")
    a = fs.add(Block("A", inputs=[], outputs=["S"])).pin(col=0, row=0)
    b = fs.add(Block("B", inputs=["N"], outputs=["E", "E"])).pin(col=0, row=2)
    c = fs.add(Block("C")).pin(col=0, row=1)
    d = fs.add(Block("D", inputs=["W"], outputs=[])).pin(row=3)
    e = fs.add(Block("E", inputs=["W"], outputs=[])).pin(row=4)
    fs.connect(a.ports["out_1"], b.ports["in_1"])
    fs.connect(b.ports["out_1"], d.ports["in_1"])
    fs.connect(b.ports["out_2"], e.ports["in_1"])
    fs.route()

    assert a.frame is not None and b.frame is not None and c.frame is not None
    assert d.frame is not None and e.frame is not None
    assert a.frame.cy < c.frame.cy < b.frame.cy
    assert d.frame.cy < e.frame.cy
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


def test_row_only_pins_order_units_in_different_layers() -> None:
    """Draw a unit pinned to a lower row above one pinned to a higher row in the next layer."""
    fs = Flowsheet("Row pins")
    b = fs.add(Block("B", inputs=["W"], outputs=["E"])).pin(row=2)
    d = fs.add(Block("D", inputs=["W"], outputs=["E"])).pin(row=3)
    fs.connect(b.ports["out_1"], d.ports["in_1"])
    fs.route()

    assert b.frame is not None and d.frame is not None
    assert b.frame.cx < d.frame.cx
    assert b.frame.cy < d.frame.cy
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


def test_row_only_pins_order_a_train_across_three_layers() -> None:
    """Draw three units pinned by row alone in row order, each in a layer of its own."""
    fs = Flowsheet("Row pins")
    a = fs.add(Block("A", inputs=["W"], outputs=["E"])).pin(row=1)
    b = fs.add(Block("B", inputs=["W"], outputs=["E"])).pin(row=3)
    c = fs.add(Block("C", inputs=["W"], outputs=["E"])).pin(row=2)
    fs.connect(a.ports["out_1"], b.ports["in_1"])
    fs.connect(b.ports["out_1"], c.ports["in_1"])
    fs.route()

    assert a.frame is not None and b.frame is not None and c.frame is not None
    assert a.frame.cx < b.frame.cx < c.frame.cx
    assert a.frame.cy < c.frame.cy < b.frame.cy
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


def test_row_only_pins_hold_level_where_row_order_would_cross_lines() -> None:
    """Keep a drawing whose row order crosses lines, reporting the row pin it breaks."""
    fs = Flowsheet("Row pins")
    a = fs.add(Block("A", inputs=[], outputs=["E", "E"])).pin(row=1)
    b = fs.add(Block("B", inputs=["W"], outputs=["E"])).pin(row=2)
    c = fs.add(Block("C", inputs=["W", "W"], outputs=[]))
    fs.connect(a.ports["out_1"], b.ports["in_1"])
    fs.connect(b.ports["out_1"], c.ports["in_1"])
    fs.connect(a.ports["out_2"], c.ports["in_2"])
    fs.route()

    assert measure_final(fs).crossings == 0
    assert [i for i in fs.validate() if i.code == "pin-not-honored"]


def test_row_and_column_pins_in_different_columns_stay_level() -> None:
    """Leave units pinned by row and column in different columns level on their pipe."""
    fs = Flowsheet("Row pins")
    b = fs.add(Block("B", inputs=["W"], outputs=["E"])).pin(col=0, row=2)
    d = fs.add(Block("D", inputs=["W"], outputs=["E"])).pin(col=1, row=3)
    fs.connect(b.ports["out_1"], d.ports["in_1"])
    fs.route()

    assert b.frame is not None and d.frame is not None
    assert b.frame.cy == d.frame.cy
    assert not [i for i in fs.validate() if i.code == "pin-not-honored"]


def test_a_stated_turn_drawn_otherwise_is_reported() -> None:
    """Report a unit drawn in another turn or mirror than its author stated."""
    fs, line = _line()
    valve = fs.add(D.ControlValve("CV-1").pin(orientation=0, mirrored=True), on=line)
    fs.layout()
    assert valve.frame is not None
    valve.frame.orientation, valve.frame.mirrored = 90, False

    said = " ".join(i.message for i in fs.validate() if i.code == "pin-not-honored")
    assert "orientation" in said and "mirror" in said


def test_a_turned_device_with_a_stated_face_is_set_on_its_line() -> None:
    """Set a turned control valve whose inlet face is stated for that turn."""
    fs, line = _line()
    valve = fs.add(D.ControlValve("CV-1").pin(orientation=90).nozzle("inlet", "N"), on=line)
    fs.route()

    assert valve.frame is not None and valve.frame.orientation == 90
    assert resolve_port(valve, valve.frame, "inlet").face == "N"


@pytest.mark.parametrize("reverse", [False, True])
def test_side_draw_peers_follow_their_nozzle_heights(reverse: bool) -> None:
    """Draw the stripper on the higher side draw above the other."""
    fs = Flowsheet("Crude")
    tower = fs.add(
        U.Column("T-101", internals="valve_tray", trays=30, n_draws=2, draw_stages=[10, 20])
    )
    upper, lower = U.Stripper("T-102"), U.Stripper("T-103")
    for stripper in (lower, upper) if reverse else (upper, lower):
        fs.add(stripper)
    fs.connect(tower.draw_1, upper.feed)
    fs.connect(tower.draw_2, lower.feed)
    fs.route()

    assert upper.frame is not None and lower.frame is not None
    assert upper.frame.y < lower.frame.y


def _column_sheet() -> Flowsheet:
    """Build a small unpinned column with its condenser, drum and reflux."""
    fs = Flowsheet("Small column")
    feed = fs.add(Feed("Feed"))
    pump = fs.add(U.Pump("P-1"))
    column = fs.add(U.DistillationColumn("C-1"))
    condenser = fs.add(D.Condenser("E-1"))
    drum = fs.add(U.Vessel("D-1", variant="horizontal"))
    split = fs.add(U.Splitter("SP"))
    top = fs.add(Product("Top"))
    bottoms = fs.add(Product("Bottoms"))
    fs.connect(feed.outlet, pump.suction)
    fs.connect(pump.discharge, column.feed)
    fs.connect(column.overhead, condenser.tube_in)
    fs.connect(condenser.tube_out, drum.inlet)
    fs.connect(drum.outlet, split.inlet)
    fs.connect(split.outlets[0], column.reflux_in, draw_as_recycle=True)
    fs.connect(split.outlets[1], top.inlet)
    fs.connect(column.bottoms, bottoms.inlet)
    return fs


def _drawn(build: Callable[[], Flowsheet], pins: dict[str, float]) -> dict[str, Frame]:
    """Draw a fresh sheet with each named unit's corner pinned at a height."""
    fs = build()
    for unit in fs.units:
        if unit.name in pins:
            unit.pin(port=None, y=pins[unit.name])
    fs.route()
    frames = {unit.name: unit.frame for unit in fs.units if unit.frame is not None}
    assert len(frames) == len(fs.units)
    return frames


def _moved(before: dict[str, Frame], after: dict[str, Frame], by: float = 1e-6) -> set[str]:
    """Name each unit drawn in two places."""
    return {
        name
        for name, frame in before.items()
        if abs(frame.x - after[name].x) > by or abs(frame.y - after[name].y) > by
    }


def test_a_y_pin_where_a_unit_is_drawn_moves_nothing() -> None:
    before = _drawn(_column_sheet, {})
    for name, frame in before.items():
        assert not _moved(before, _drawn(_column_sheet, {name: frame.y})), name


def test_a_y_pin_rounded_to_the_pixel_moves_nothing_further() -> None:
    before = _drawn(_column_sheet, {})
    after = _drawn(_column_sheet, {"C-1": before["C-1"].y + 0.4})
    # The whole drawing moves with the unit, so its level pipes stay level.
    assert {n: f.y for n, f in after.items()} == pytest.approx(
        {n: f.y + 0.4 for n, f in before.items()}
    )


def test_a_port_y_pin_where_the_port_is_drawn_moves_nothing() -> None:
    drawn = _column_sheet()
    drawn.route()
    column = next(u for u in drawn.units if u.name == "C-1")
    assert column.frame is not None
    fs = _column_sheet()
    pinned = next(u for u in fs.units if u.name == "C-1")
    pinned.pin(port="feed", y=port_point(column, column.frame, "feed")[1])
    fs.route()
    assert _fingerprint(fs) == _fingerprint(drawn)


@pytest.mark.parametrize("by", [-60.0, 100.0])
def test_a_y_pin_elsewhere_moves_only_the_units_level_with_it(by: float) -> None:
    before = _drawn(_column_sheet, {})
    after = _drawn(_column_sheet, {"P-1": before["P-1"].y + by})
    assert after["P-1"].y == before["P-1"].y + by
    # The feed and the column stay level with the pump; the rest stay put.
    assert _moved(before, after) == {"Feed", "P-1", "C-1"}
    assert after["Feed"].y - before["Feed"].y == pytest.approx(by)
    assert min(frame.y for frame in after.values()) >= 0.0


def test_a_second_y_pin_where_a_unit_is_drawn_moves_nothing() -> None:
    pins = {"Feed": _drawn(_column_sheet, {})["Feed"].y + 100.0}
    before = _drawn(_column_sheet, pins)
    for name in before.keys() - pins:
        assert not _moved(before, _drawn(_column_sheet, {**pins, name: before[name].y})), name


def _pump_bank() -> Flowsheet:
    """Build a tank feeding two pumps into a common header."""
    fs = Flowsheet("Pump bank")
    tank, split = fs.add(U.Tank("TK-1")), fs.add(U.Splitter("SP"))
    header, product = fs.add(U.Mixer("MX")), fs.add(Product("Product"))
    fs.connect(tank.outlet, split.inlet)
    for i in range(2):
        pump = fs.add(U.Pump(f"P-{i + 1}"))
        fs.connect(split.outlets[i], pump.suction)
        fs.connect(pump.discharge, header.inlets[i])
    fs.connect(header.outlet, product.inlet)
    return fs


def test_a_unit_pinned_to_the_sheets_top_passes_the_one_above_it() -> None:
    before = _drawn(_pump_bank, {})
    assert before["P-1"].y < before["P-2"].y
    after = _drawn(_pump_bank, {"P-2": 10.0})
    assert after["P-2"].y == 10.0
    assert after["P-1"].y >= after["P-2"].y + after["P-2"].h
    assert min(frame.y for frame in after.values()) >= 0.0


def test_a_y_pin_where_a_unit_is_drawn_keeps_a_folded_sheet_folded() -> None:
    def train() -> Flowsheet:
        """Build a train of vessels too wide for one band."""
        fs = Flowsheet("Train")
        source = fs.add(Feed("Feed")).outlet
        for i in range(20):
            vessel = fs.add(U.Vessel(f"V-{i}"))
            fs.connect(source, vessel.inlet)
            source = vessel.outlet
        fs.connect(source, fs.add(Product("Product")).inlet)
        return fs

    before = _drawn(train, {})
    assert before["V-19"].x < before["V-9"].x
    assert not _moved(before, _drawn(train, {"V-3": before["V-3"].y}))
    after = _drawn(train, {"V-3": before["V-3"].y + 40.0})
    assert {n for n in _moved(before, after) if before[n].y > before["V-3"].y + 200.0} == set()


def _gauged_train(units: int, recycle: bool = False, product: bool = True) -> Flowsheet:
    """Build a train of pumps and exchangers in turn, a gauge before each."""
    fs = Flowsheet("Gauged train")
    source = fs.add(Feed("Feed")).outlet
    header, tee = U.Mixer("MX"), U.Tee()
    if recycle:
        fs.connect(source, fs.add(header).inlets[0])
        source = header.outlet
    for i in range(units):
        if i % 2:
            exchanger = fs.add(D.ShellAndTubeExchanger(f"E-{i}"))
            line, source = fs.connect(source, exchanger.tube_in), exchanger.tube_out
        else:
            pump = fs.add(U.Pump(f"P-{i}"))
            line, source = fs.connect(source, pump.suction), pump.discharge
        fs.add_instrument("PI", i, sensing=line)
    if recycle:
        fs.connect(source, fs.add(tee).inlet)
        source, pump = tee.outlet, fs.add(U.Pump("P-R"))
        fs.connect(tee.branch, pump.suction)
        fs.connect(pump.discharge, header.inlets[1], draw_as_recycle=True)
    if product:
        fs.connect(source, fs.add(Product("Product")).inlet)
    return fs


def _folded(frames: dict[str, Frame]) -> bool:
    """Return whether an exchanger or the product is drawn west of the first pump."""
    return any(
        frame.x < frames["P-0"].x
        for name, frame in frames.items()
        if name.startswith(("E-", "Product"))
    )


def test_a_sheet_is_folded_only_where_it_is_too_wide_once_drawn() -> None:
    assert not _folded(_drawn(lambda: _gauged_train(7), {}))
    assert _folded(_drawn(lambda: _gauged_train(7, recycle=True), {}))


def test_a_sheet_that_would_print_smaller_in_one_band_is_folded() -> None:
    assert _folded(_drawn(lambda: _gauged_train(8, product=False), {}))


def test_a_sheet_with_more_flaws_in_one_band_is_folded() -> None:
    fs = _gauged_train(7)
    fs.streams[-1].via([(1900.0, 300.0)])
    assert _folded(_drawn(lambda: fs, {}))


def test_a_sheet_whose_one_band_would_cover_a_note_is_folded() -> None:
    fs = _gauged_train(7)
    fs.add_annotation(Annotation("NOTE 1", ["Insulate all lines"], position=(3000.0, 180.0)))
    assert _folded(_drawn(lambda: fs, {}))


def test_a_sheet_refused_in_one_band_is_folded(monkeypatch: pytest.MonkeyPatch) -> None:
    refusal = Issue("error", "unit-overlap", "P-0 overlaps E-1")
    monkeypatch.setattr(
        Flowsheet, "_findings", lambda self, *args, **kwargs: [refusal] if self._unfolded else []
    )
    assert _folded(_drawn(lambda: _gauged_train(7), {}))


def test_a_sheet_that_fits_in_one_band_draws_the_same_again() -> None:
    before = _drawn(lambda: _gauged_train(7), {})
    fs = _gauged_train(7)
    fs.route()
    assert not _moved(before, _drawn(lambda: fs, {}))
    again = Flowsheet.from_dict(json.loads(json.dumps(fs.to_dict())))
    assert not _moved(before, _drawn(lambda: again, {}))
    for sheet in (fs, again, _gauged_train(7)):
        sheet.layout()
        assert not _moved(before, _drawn(lambda: sheet, {}))


def test_a_y_pin_keeps_a_sheet_that_fits_in_one_band() -> None:
    before = _drawn(lambda: _gauged_train(7), {})
    assert not _moved(before, _drawn(lambda: _gauged_train(7), {"E-1": before["E-1"].y}))
    after = _drawn(lambda: _gauged_train(7), {"E-1": before["E-1"].y + 40.0})
    assert not _folded(after)


def test_a_sheet_edited_until_it_is_too_wide_is_folded() -> None:
    fs = _gauged_train(7)
    fs.route()
    last = next(u for u in fs.units if u.name == "E-5")
    assert isinstance(last, D.ShellAndTubeExchanger)
    exchanger = fs.add(D.ShellAndTubeExchanger("E-7"))
    fs.connect(last.shell_out, exchanger.tube_in)
    fs.connect(exchanger.tube_out, fs.add(U.Pump("P-8")).suction)
    assert _folded(_drawn(lambda: fs, {}))


@pytest.mark.parametrize("by", [0.0, 100.0])
def test_a_y_pin_draws_the_same_laid_out_first(by: float) -> None:
    pins = {"P-1": _drawn(_column_sheet, {})["P-1"].y + by}
    fs = _column_sheet()
    for unit in fs.units:
        if unit.name in pins:
            unit.pin(y=pins[unit.name])
    fs.layout()
    fs.route()
    laid = {unit.name: unit.frame for unit in fs.units if unit.frame is not None}
    assert not _moved(_drawn(_column_sheet, pins), laid)


def _exchanger_bank() -> Flowsheet:
    """Build three valved exchangers in parallel between a splitter and a mixer."""
    fs = Flowsheet("Exchanger bank")
    feed, tank = fs.add(Feed("Feed")), fs.add(U.Tank("TK-1"))
    split = fs.add(U.Splitter("SP", n_outlets=3))
    header = fs.add(U.Mixer("MX", n_inlets=3))
    fs.connect(feed.outlet, tank.inlet)
    fs.connect(tank.outlet, split.inlet)
    for i, name in enumerate(("E-A", "E-B", "E-C")):
        exchanger = fs.add(D.ShellAndTubeExchanger(name))
        inlet = fs.connect(split.outlets[i], exchanger.tube_in)
        fs.connect(exchanger.tube_out, header.inlets[i])
        fs.add(U.Valve(f"HV-{i}", variant="gate"), on=inlet)
    fs.connect(header.outlet, fs.add(Product("Product")).inlet)
    return fs


def test_two_parallel_trains_can_be_swapped_by_y_pins() -> None:
    before = _drawn(_exchanger_bank, {})
    fs = _exchanger_bank()
    swap = {"E-B": before["E-C"].y, "E-C": before["E-B"].y}
    for unit in fs.units:
        if unit.name in swap:
            unit.pin(y=swap[unit.name])
    fs.route()
    assert not [i for i in fs.validate() if i.code == "unit-overlap"]
    assert {u.name: u.frame.y for u in fs.units if u.frame and u.name in swap} == swap


def test_a_moved_feed_leaves_the_heights_of_units_drawn_close_together() -> None:
    build = _script("auto_sheets").simple_cooler
    before = _drawn(build, {})
    after = _drawn(build, {"Feed": before["Feed"].y + 30.0})
    assert [name for name, frame in before.items() if after[name].y != frame.y] == ["Feed"]


def _exchanger_pair(loop: bool) -> Flowsheet:
    """Build two valved exchangers in parallel, block valves or one flow loop after."""
    fs = Flowsheet("Exchanger pair")
    feed, tank = fs.add(Feed("Feed")), fs.add(U.Tank("TK-1"))
    split, header = fs.add(U.Splitter("SP")), fs.add(U.Mixer("MX"))
    fs.connect(feed.outlet, tank.inlet)
    fs.connect(tank.outlet, split.inlet)
    for i, name in enumerate(("E-A", "E-B")):
        exchanger = fs.add(D.ShellAndTubeExchanger(name))
        inlet = fs.connect(split.outlets[i], exchanger.tube_in)
        outlet = fs.connect(exchanger.tube_out, header.inlets[i])
        fs.add(U.Valve(f"HV-{i}1", variant="gate"), on=inlet)
        fs.add(D.CheckValve(f"NRV-{i}2"), on=outlet)
        if not loop:
            fs.add(U.Valve(f"HV-{i}3", variant="gate"), on=outlet)
        elif i:
            valve = fs.add(D.ControlValve("FV-1"), on=outlet)
            fs.add_control_loop("F", 201, measuring=outlet, acting_on=valve)
    fs.connect(header.outlet, fs.add(Product("Product")).inlet)
    return fs


@pytest.mark.parametrize("loop", [False, True])
def test_two_swapped_trains_draw_as_levelled_afresh(
    loop: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _drawn(lambda: _exchanger_pair(loop), {})

    def swapped() -> Flowsheet:
        fs = _exchanger_pair(loop)
        for name, other in (("E-A", "E-B"), ("E-B", "E-A")):
            next(u for u in fs.units if u.name == name).pin(y=before[other].y)
        fs.route()
        return fs

    fs = swapped()
    flaws = _flaws(fs)
    assert not [code for code in ("unit-overlap", "line-through-unit") if flaws[code]]
    assert not [s.name for s in fs.streams if s.route is None or s.route.used_fallback]

    def levelled(fs: Flowsheet, *_: object, **__: object) -> bool:
        fs._afresh = True
        return False

    monkeypatch.setattr(Flowsheet, "_drawn_unpinned", levelled)
    afresh = swapped()
    assert [u.frame for u in fs.units] == [u.frame for u in afresh.units]
    assert [s.route for s in fs.streams] == [s.route for s in afresh.streams]
