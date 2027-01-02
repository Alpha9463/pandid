"""Check where a balloon's tap line meets what it measures."""

from __future__ import annotations

import json
from collections import Counter
from importlib import import_module

import pytest

from _render_cases import _script
from pandid import (
    ControlValve,
    Cooler,
    Feed,
    Flowsheet,
    HeatExchanger,
    Instrument,
    KnockoutDrum,
    Product,
    Pump,
    Reactor,
    Separator,
    ShellAndTubeExchanger,
    SpectacleBlind,
    Tank,
    Unit,
    Valve,
    Vessel,
)
from pandid.layout.attach import logical_stream_path
from pandid.layout.taps import misread_taps, open_face, taps_over_lines
from pandid.portgeom import motor_box, unit_box
from pandid.render.svg import tap_lines, tap_route
from pandid.streams import Stream
from pandid.validate import Issue


def _separated(cls: type[Separator] | type[KnockoutDrum], faces: str) -> Flowsheet:
    """Return a drum with a line on W, N and S and a balloon on each named face."""
    fs = Flowsheet("drum")
    drum = fs.add(cls("V-1"))
    fs.connect(fs.add(Feed("Feed")).outlet, drum.feed)
    fs.connect(drum.vapor, fs.add(Product("Gas")).inlet)
    fs.connect(drum.liquid, fs.add(Product("Liquid")).inlet)
    for number, face in enumerate(faces, 1):
        fs.add_instrument("TI", number, sensing=drum, face=face)
    return fs


def _through(unit: Unit) -> Flowsheet:
    """Return a sheet with one line into a unit and one out."""
    fs = Flowsheet("through")
    fs.add(unit)
    inlet = next(p for p in unit.ports.values() if p.direction == "inlet")
    outlet = next(p for p in unit.ports.values() if p.direction == "outlet")
    fs.connect(fs.add(Feed("Feed")).outlet, inlet)
    fs.connect(outlet, fs.add(Product("Out")).inlet)
    return fs


def _loop(at: float | None = None) -> tuple[Flowsheet, Instrument]:
    """Return a flow loop on a line whose valve is at the line's middle, and its FT."""
    fs = Flowsheet("loop")
    line = fs.connect(fs.add(Feed("F")).outlet, fs.add(Product("P")).inlet)
    valve = fs.add(ControlValve("FV-1"), on=line)
    loop = fs.add_control_loop("F", 1, measuring=line, acting_on=valve)
    if at is not None:
        loop.transmitter.attach(line, at=at)
    fs.route()
    return fs, loop.transmitter


def _taps(fs: Flowsheet) -> list[Issue]:
    """Return the sheet's findings about tap lines."""
    return [i for i in fs.validate(diagram="p&id") if i.code.startswith("tap-")]


@pytest.mark.parametrize("cls", [Separator, KnockoutDrum])
def test_a_tap_on_a_face_a_line_joins_is_drawn_clear_of_the_line(
    cls: type[Separator] | type[KnockoutDrum],
) -> None:
    """Keep each balloon on its stated face, beside the nozzle there."""
    fs = _separated(cls, "WNS")
    fs.route()
    assert misread_taps(fs) == []
    for inst, tap, centre in tap_lines(fs):
        route = tap_route(inst, tap, centre)
        dx, dy = route[1][0] - tap[0], route[1][1] - tap[1]
        assert {"W": dx < 0, "N": dy < 0, "S": dy > 0}[inst.face], f"{inst.name} leaves {route}"


def test_taps_on_every_face_of_an_exchanger_are_drawn_clear_of_its_lines() -> None:
    """Keep four balloons clear of four lines on a round shell."""
    fs = Flowsheet("exchanger")
    e = fs.add(HeatExchanger("E-1"))
    for port in (e.tube_in, e.shell_in):
        fs.connect(fs.add(Feed(f"F {port.name}")).outlet, port)
    for port in (e.tube_out, e.shell_out):
        fs.connect(port, fs.add(Product(f"P {port.name}")).inlet)
    for number, face in enumerate("NESW", 1):
        fs.add_instrument("TI", number, sensing=e, face=face)
    fs.route()
    assert misread_taps(fs) == []
    assert "route-crosses-unit" not in [i.code for i in fs.validate()]


@pytest.mark.parametrize("cls", [Tank, Vessel, Reactor])
def test_a_tap_on_a_stirred_units_top_is_drawn_beside_the_motor(
    cls: type[Tank] | type[Vessel] | type[Reactor],
) -> None:
    """Keep a pressure tap off the motor on the face it shares."""
    unit = cls("V-1", agitator="turbine")
    fs = _through(unit)
    pi = fs.add_instrument("PI", 1, sensing=unit, face="N")
    fs.route()
    motor = motor_box(unit, unit.frame)
    assert motor is not None and pi.tap is not None
    assert not motor[0] <= pi.tap[0] <= motor[2]
    assert misread_taps(fs) == []


def test_a_flow_loop_taps_the_line_upstream_of_its_valve() -> None:
    """Move the default tap off the valve, against the flow."""
    fs, ft = _loop()
    valve = next(u for u in fs.units if u.name == "FV-1")
    assert ft.tap is not None and valve.frame is not None
    assert ft.tap[0] < unit_box(valve, valve.frame)[0]
    assert ft.at == 0.5
    assert misread_taps(fs) == []


def test_a_sheet_with_no_misread_tap_is_drawn_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Try no spot where every tap is clear, and one where the first clears it."""
    redraw, tried = Flowsheet._redraw_balloons, []

    def counted(fs: Flowsheet, router: object, insts: list[Instrument], whole: bool) -> bool:
        """Record the balloons drawn again."""
        tried.extend(inst.name for inst in insts)
        return redraw(fs, router, insts, whole)

    monkeypatch.setattr(Flowsheet, "_redraw_balloons", counted)
    _loop(at=0.2)
    assert tried == []
    _loop()
    assert tried == ["FT-1"]


@pytest.mark.parametrize("pumped", [False, True])
def test_a_transmitter_held_while_another_tap_moves_keeps_its_tap(pumped: bool) -> None:
    """Keep TT-1's tap straight and off its own signal as TI-2 straightens the line."""
    fs = Flowsheet("exchanger")
    e = fs.add(ShellAndTubeExchanger("E-1"))
    feed = fs.add(Feed("Feed")).outlet
    if pumped:
        pump = fs.add(Pump("P-1"))
        fs.connect(feed, pump.suction)
        feed = pump.discharge
    fs.connect(feed, e.tube_in)
    out = fs.connect(e.tube_out, fs.add(Product("Product")).inlet)
    steam = fs.connect(fs.add(Feed("Steam")).outlet, e.shell_in)
    cond = fs.connect(e.shell_out, fs.add(Product("Cond")).inlet)
    valve = fs.add(ControlValve("TV-1"), on=cond if pumped else steam)
    tt = fs.add_control_loop("T", 1, measuring=out, acting_on=valve).transmitter
    fs.add_instrument("TI", 2, sensing=e)
    fs.route()
    assert misread_taps(fs) == []
    assert taps_over_lines(fs)["tap-along-signal"] == 0
    (route,) = [tap_route(*tap) for tap in tap_lines(fs) if tap[0] is tt]
    assert len(route) == 2 and route[0][0] == pytest.approx(route[1][0])


@pytest.mark.parametrize(
    "measure",
    [
        "pandid.routing.lanes._line_counts",
        "pandid.layout.control._flaws",
        "pandid.layout.taps.taps_over_lines",
        "pandid.layout.taps.tap_marks",
    ],
)
def test_a_move_that_makes_any_count_grow_is_put_back(
    monkeypatch: pytest.MonkeyPatch, measure: str
) -> None:
    """Leave the tap on the valve when moving it adds one of any count."""
    module, name = measure.rsplit(".", 1)
    real = getattr(import_module(module), name)

    def grown(fs: Flowsheet, **kwargs: bool) -> Counter[str]:
        """Count one more where the tap is clear of the valve."""
        return real(fs, **kwargs) + Counter({"grown": not misread_taps(fs)})

    monkeypatch.setattr(measure, grown)
    fs, ft = _loop()
    assert [inst for inst, _ in misread_taps(fs)] == [ft]


@pytest.mark.parametrize("cls", [Separator, KnockoutDrum])
def test_level_balloons_move_to_the_height_they_measure(
    cls: type[Separator] | type[KnockoutDrum],
) -> None:
    """Keep a gauge and low switches off the top, and a high switch off the bottom."""
    fs = _separated(cls, "")
    drum = next(u for u in fs.units if u.name == "V-1")
    balloons = [
        fs.add_instrument(tag, n, sensing=drum)
        for n, tag in enumerate(("LT", "LG", "LSLL", "LSHH"), 1)
    ]
    fs.route()
    assert misread_taps(fs) == []
    _, y0, _, y1 = unit_box(drum, drum.frame)
    _, gauge, low, high = [
        (inst.tap[1] - y0) / (y1 - y0) for inst in balloons if inst.tap is not None
    ]
    assert gauge >= 0.4 and low >= 0.5 and high <= 0.5


def test_a_stated_at_is_kept_where_it_taps_a_valve() -> None:
    """Keep ``at=0.5`` on the valve, though the default 0.5 would move."""
    _, ft = _loop(at=0.5)
    assert isinstance(ft.host, Stream) and ft.tap is not None
    path = logical_stream_path(ft.host)
    assert ft.tap[0] == pytest.approx((path[0][0] + path[-1][0]) / 2, abs=0.5)


def test_a_tap_on_a_cooler_meets_its_shell_and_not_its_arrow() -> None:
    """Tap the half of the face the arrow's head is not on."""
    cooler = Cooler("E-101")
    fs = _through(cooler)
    ti = fs.add_instrument("TI", 103, sensing=cooler, face="E")
    fs.route()
    assert misread_taps(fs) == []
    assert ti.tap is not None and cooler.frame is not None
    _, y0, _, y1 = unit_box(cooler, cooler.frame)
    assert ti.tap[1] > (y0 + y1) / 2


def test_a_tap_is_drawn_clear_of_another_unit() -> None:
    """Move a spectacle blind's tap off the flag beside it."""
    fs = Flowsheet("blind")
    pump, blind = fs.add(Pump("P-1")), fs.add(SpectacleBlind("SB-1"))
    fs.connect(fs.add(Feed("Feed")).outlet, pump.suction)
    fs.connect(pump.discharge, blind.inlet)
    fs.connect(blind.outlet, fs.add(Product("Product")).inlet)
    fs.add_instrument("PI", 1, sensing=blind)
    fs.route()
    assert misread_taps(fs) == []


def test_moved_taps_are_kept_by_the_spec_and_by_routing_again() -> None:
    """Draw the same sheet from its spec and from a second ``route()``."""
    fs = _separated(Separator, "WNS")
    svg = fs.to_svg()
    data = json.loads(json.dumps(fs.to_dict()))
    assert any("tap_spot" in unit for unit in data["layout"]["units"].values())
    again = Flowsheet.from_dict(data)
    assert again.to_svg() == svg
    assert again.to_dict() == data
    fs.route()
    assert fs.to_svg() == svg


def test_a_default_at_is_left_out_of_the_spec_and_a_stated_one_kept() -> None:
    """Read back which taps ``route()`` may move."""
    for at in (None, 0.5):
        fs, ft = _loop(at)
        read = next(u for u in Flowsheet.from_dict(fs.to_dict()).units if isinstance(u, Instrument))
        assert (read.at, read._at_stated) == (ft.at, at is not None)


def test_a_tap_along_a_line_is_reported_with_a_face_that_clears_it() -> None:
    """Report a valve's tap on the face its pipe joins, and follow the advice."""
    valve = Valve("HV-1")
    fs = _through(valve)
    zt = fs.add_instrument("ZT", 1, sensing=valve, face="W")
    fs.route()
    (found,) = _taps(fs)
    assert found.code == "tap-along-line"
    assert found.message == (
        "ZT-1's tap line is drawn along stream S1 (Feed.outlet to HV-1.inlet), so it reads as "
        "tapping that line. HV-1's N face has room: call .attach(<the HV-1 unit>, face='N') on ZT-1"
    )
    zt.attach(valve, face="N")
    fs.route()
    assert _taps(fs) == []


def test_a_face_that_carries_a_nozzle_is_named_where_the_balloon_has_room() -> None:
    """Name a face beside a nozzle once every other face is taken."""
    fs = Flowsheet("exchanger")
    e = fs.add(HeatExchanger("E-1"))
    for port in (e.tube_in, e.shell_in):
        fs.connect(fs.add(Feed(f"F {port.name}")).outlet, port)
    for port in (e.tube_out, e.shell_out):
        fs.connect(port, fs.add(Product(f"P {port.name}")).inlet)
    ti = fs.add_instrument("TI", 1, sensing=e, face="N")
    fs.route()
    face = open_face(ti, e)
    assert face is not None and face != "N"
    ti.attach(e, face=face)
    fs.route()
    assert _taps(fs) == []


def test_a_tap_through_its_units_motor_is_reported_with_a_face_that_clears_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Report a tap with nowhere else to go, and follow the advice."""
    monkeypatch.setattr("pandid.layout.taps.tap_spots", lambda inst: [])
    tank = Tank("TK-1", agitator="turbine")
    fs = _through(tank)
    pi = fs.add_instrument("PI", 1, sensing=tank, face="N")
    fs.route()
    assert [(i.code, i.message) for i in _taps(fs)] == [
        (
            "tap-through-motor",
            "PI-1's tap line is drawn through TK-1's motor, so it reads as tapping the "
            "motor. TK-1's S face has room: call .attach(<the TK-1 unit>, face='S') "
            "on PI-1",
        )
    ]
    pi.attach(tank, face="S")
    fs.route()
    assert _taps(fs) == []


def test_a_sheet_with_a_moved_tap_laid_out_again_draws_as_it_did() -> None:
    fs = _script("auto_sheets").relief_drum()
    fs.route()
    drawn = fs.to_svg(check=False)
    fs.layout()
    fs.route()
    assert fs.to_svg(check=False) == drawn
