"""Check the check valve forms: ISO 10628-2 items 22.2 to 22.4 and the forms practice draws."""

import base64
import re
import urllib.parse
import zlib

import pytest

from pandid import Flowsheet, devices, spec, units as U
from pandid.render.drawio import DrawioRenderer
from pandid.render.symbols import default_registry
from pandid.route_geometry import stream_polyline
from pandid.routing.metrics import crossing_count

# Every form sits on a 24.5 x 15 body whose top-left corner is at (3.75, 3.75),
# under the check dot centred on that corner; the seat is at (16, 11.25).
_CORNER_DOT = '<circle cx="3.75" cy="3.75" r="3.75" fill="#111"'
_SEAT_DOT = '<circle cx="16" cy="11.25" r="3.75" fill="#111"'
_CONES = '<path d="M 3.75 18.75 L 3.75 3.75 L 28.25 18.75 L 28.25 3.75 Z" fill="white"'
_BOX = '<rect x="3.75" y="3.75" width="24.5" height="15" fill="white"'

#: Each form's registry variant, and the marks that tell it from its neighbours.
_MARKS = {
    "lift": ("lift_check", [_CONES, _CORNER_DOT, _SEAT_DOT]),
    "swing": ("swing_check", [_CONES, _CORNER_DOT, _SEAT_DOT, '<path d="M 16 3.75 L 16 18.75"']),
    "swing_form_2": (
        "swing_check_form_2",
        [_BOX, _CORNER_DOT, '<path d="M 3.75 3.75 L 28.25 18.75"'],
    ),
    "ball": ("ball_check", [_CONES, _CORNER_DOT, '<circle cx="16" cy="11.25" r="5" fill="white"']),
    "dual_plate": (
        "dual_plate_check",
        [_BOX, _CORNER_DOT, '<path d="M 28.25 3.75 L 16 11.25 L 28.25 18.75"'],
    ),
    "stop": (
        "stop_check",
        [_CONES, _CORNER_DOT, _SEAT_DOT, '<path d="M 16 11.25 L 16 2.5 L 23.5 2.5"'],
    ),
    "foot": (
        "foot",
        [
            '<path d="M 18.75 24.5 L 3.75 24.5 L 18.75 0 L 3.75 0 Z" fill="white"',
            '<path d="M 11.25 24.5 L 11.25 29.5"',
            '<rect x="6.25" y="29.5" width="10" height="20" fill="white"',
            '<path d="M 6.25 29.5 L 16.25 49.5" fill="none" stroke="#111" stroke-width="2" '
            'stroke-dasharray="4 4"',
            '<circle cx="3.75" cy="24.5" r="3.75" fill="#111"',
        ],
    ),
}

#: The same marks in each form's draw.io outline.
_DRAWIO_CORNER = '<save/><fillcolor color="#111"/><ellipse x="0" y="0" w="7.5" h="7.5"/>'
_DRAWIO_SEAT = '<save/><fillcolor color="#111"/><ellipse x="12.25" y="7.5" w="7.5" h="7.5"/>'
_DRAWIO_MARKS = {
    "lift": [_DRAWIO_CORNER, _DRAWIO_SEAT],
    "swing": [_DRAWIO_CORNER, _DRAWIO_SEAT, '<move x="16" y="3.75"/><line x="16" y="18.75"/>'],
    "swing_form_2": [
        _DRAWIO_CORNER,
        '<rect x="3.75" y="3.75" w="24.5" h="15"/>',
        '<move x="3.75" y="3.75"/><line x="28.25" y="18.75"/>',
    ],
    "ball": [_DRAWIO_CORNER, '<ellipse x="11" y="6.25" w="10" h="10"/>'],
    "dual_plate": [
        _DRAWIO_CORNER,
        '<rect x="3.75" y="3.75" w="24.5" h="15"/>',
        '<move x="28.25" y="3.75"/><line x="16" y="11.25"/><line x="28.25" y="18.75"/>',
    ],
    "stop": [
        _DRAWIO_CORNER,
        _DRAWIO_SEAT,
        '<move x="16" y="11.25"/><line x="16" y="2.5"/><line x="23.5" y="2.5"/>',
    ],
    "foot": [
        '<save/><fillcolor color="#111"/><ellipse x="0" y="20.75" w="7.5" h="7.5"/>',
        '<rect x="6.25" y="29.5" w="10" h="20"/>',
        '<save/><dashed dashed="1"/><path><move x="6.25" y="29.5"/><line x="16.25" y="49.5"/>',
    ],
}


@pytest.mark.parametrize("form", sorted(_MARKS))
def test_each_form_draws_the_marks_that_tell_it_apart(form):
    """Draw each form's body, its check dot and its own mark where they are stated."""
    variant, marks = _MARKS[form]
    valve = devices.CheckValve("NRV-1", variant=form)
    assert valve.variant == variant
    svg = default_registry.for_unit(valve).svg
    for mark in marks:
        assert mark in svg, mark


@pytest.mark.parametrize("form", sorted(_MARKS))
def test_no_form_draws_a_neighbour_s_mark(form):
    """Keep the hinge, the ball, the plates and the handwheel each on its own form."""
    svg = default_registry.get("valve", _MARKS[form][0]).svg
    own = set(_MARKS[form][1])
    for other, (_, marks) in _MARKS.items():
        for mark in set(marks) - own:
            if mark not in (_CONES, _BOX, _CORNER_DOT, _SEAT_DOT):
                assert mark not in svg, (form, other, mark)


@pytest.mark.parametrize("form", sorted(_DRAWIO_MARKS))
def test_draw_io_draws_each_form_s_marks(form):
    """Export each form's dots filled, its strainer screen dashed and its marks in place."""
    fs = Flowsheet("checks")
    fs.add(devices.CheckValve("NRV-1", variant=form)).pin(x=100, y=100)
    fs.layout()
    cell = next(
        line for line in DrawioRenderer().render(fs).splitlines() if 'value="NRV-1"' in line
    )
    packed = re.search(r"shape=stencil\(([^)]*)\)", cell)
    assert packed is not None
    outline = urllib.parse.unquote(
        zlib.decompressobj(-15).decompress(base64.b64decode(packed.group(1))).decode("ascii")
    )
    for mark in _DRAWIO_MARKS[form]:
        assert mark in outline, mark


def test_a_straight_check_runs_through_its_body_under_the_dot():
    """Pipe a straight form through the middle of its body, the dot overhanging its corner."""
    sym = default_registry.get("valve", "swing_check")
    assert (sym.width, sym.height) == (28.25, 18.75)
    assert sym.ports == {"inlet": (3.75, 11.25), "outlet": (28.25, 11.25), "actuator": (16, 0)}


def test_the_foot_valve_stands_over_its_strainer():
    """Rise from the strainer's foot to the body's top, and refuse to be turned."""
    sym = default_registry.get("valve", "foot")
    assert (sym.width, sym.height) == (18.75, 49.5)
    assert (sym.ports["inlet"], sym.ports["outlet"]) == ((11.25, 49.5), (11.25, 0))
    assert sym.gravity_fixed


def test_the_iso_forms_carry_their_registration_numbers():
    numbers = {
        form: default_registry.get("valve", variant).iso_reg
        for form, (variant, _) in _MARKS.items()
    }
    assert numbers == {
        "lift": "X2113",
        "swing": "X8078",
        "swing_form_2": "X8165",
        "ball": "",
        "dual_plate": "",
        "stop": "",
        "foot": "",
    }


@pytest.mark.parametrize("form", sorted(_MARKS))
def test_a_check_form_has_no_fail_position(form):
    with pytest.raises(ValueError, match="no actuator"):
        U.Valve("NRV-1", variant=_MARKS[form][0], fail="closed")


@pytest.mark.parametrize("form", sorted(_MARKS))
def test_a_normally_closed_check_form_says_so_in_letters(form):
    """Letter a closed check form NC rather than darken it (ISO 15519-1 11.4.5)."""
    fs = Flowsheet("nc")
    fs.add(devices.CheckValve("NRV-1", variant=form, normal_position="closed")).pin(x=100, y=100)
    assert ">NC</text>" in fs.to_svg()


@pytest.mark.parametrize("form", sorted(_MARKS))
def test_a_check_form_round_trips_through_a_spec(form):
    fs = Flowsheet("round trip")
    fs.add(devices.CheckValve("NRV-1", variant=form))
    written = spec.to_dict(fs)
    rebuilt = Flowsheet.from_dict(written).units[0]
    assert (type(rebuilt), rebuilt.variant) == (devices.CheckValve, _MARKS[form][0])
    assert spec.to_dict(Flowsheet.from_dict(written)) == written


def test_a_foot_valve_piped_from_a_tank_to_a_pump_stays_upright():
    """Keep the strainer under the body, flow rising, when the run lays it on its pipe."""
    from pandid.render.drawio import DrawioRenderer

    fs = Flowsheet("foot")
    tank = fs.add(U.Tank("TK-1"))
    foot = fs.add(devices.CheckValve("NRV-1", variant="foot"))
    pump = fs.add(U.Pump("P-1"))
    product = fs.add(U.Product("Out"))
    fs.connect(tank.outlet, foot.inlet)
    fs.connect(foot.outlet, pump.suction)
    fs.connect(pump.discharge, product.inlet)
    svg = fs.to_svg()
    frame = foot.frame
    assert frame is not None
    assert (frame.orientation, frame.mirror_y) == (0, False)
    assert (frame.w, frame.h) == (18.75, 49.5), "upright: taller than wide"
    assert "gravity-turned" not in [i.code for i in fs.validate()]
    use = re.search(r'<use href="#sym_valve_foot[^"]*"[^>]*>', svg)
    assert use is not None and "rotate" not in use.group(0)
    cell = next(
        line for line in DrawioRenderer().render(fs).splitlines() if 'value="NRV-1"' in line
    )
    assert "direction=" not in cell


@pytest.mark.parametrize("gate", [False, True])
def test_a_foot_valve_under_a_tank_stands_on_a_rise_of_its_pipe(gate):
    """Draw tank, foot valve and pump in series, with no run over another."""
    fs = Flowsheet("sump")
    tank = fs.add(U.Tank("TK-1", variant="open_top"))
    foot = fs.add(devices.CheckValve("FV-1", variant="foot"))
    pump = fs.add(U.Pump("P-1"))
    fs.connect(fs.add(U.Feed("Rain")).outlet, tank.inlet)
    down = fs.connect(tank.outlet, foot.inlet)
    up = fs.connect(foot.outlet, pump.suction)
    fs.connect(pump.discharge, fs.add(U.Product("Out")).inlet)
    if gate:
        fs.add(U.Valve("HV-1", variant="gate"), on=up)
    fs.route()
    assert {i.code for i in fs.validate()} <= {"stream-table-missing"}
    assert tank.frame is not None and foot.frame is not None and pump.frame is not None
    assert tank.frame.cx < foot.frame.x and foot.frame.x_max < pump.frame.x
    assert stream_polyline(down)[-2][1] > foot.frame.y_max


def _sump(
    pump: U.Unit, tank_xy: tuple[int, int] | None = None, tank: U.Unit | None = None
) -> tuple[Flowsheet, U.Unit]:
    """Build a tank, a foot valve and a pump, and return the sheet and the valve."""
    fs = Flowsheet("sump")
    tank = fs.add(tank or U.Tank("TK-1", variant="open_top"))
    if tank_xy is not None:
        tank.pin(x=tank_xy[0], y=tank_xy[1])
    foot = fs.add(devices.CheckValve("FV-1", variant="foot"))
    fs.add(pump)
    fs.connect(tank.ports["out_1"], foot.inlet)
    fs.connect(foot.outlet, pump.ports["suction"])
    fs.connect(pump.ports["discharge"], fs.add(U.Product("Out")).inlet)
    return fs, foot


@pytest.mark.parametrize("source", [U.Tank, U.Vessel])
@pytest.mark.parametrize("variant", ["submersible", "vertical_turbine"])
def test_a_foot_valve_stands_clear_of_a_pump_drawn_from_below(variant, source):
    """Hang the valve between tank and pump, off the short rise into the suction."""
    pump = U.Pump("P-1", variant=variant)
    fs, foot = _sump(pump, tank=source("TK-1"))
    fs.to_svg(diagram="p&id")
    assert foot.frame is not None and pump.frame is not None
    assert foot.frame.x_max < pump.frame.x
    assert {i.code for i in fs.validate()} <= {"stream-table-missing"}


@pytest.mark.parametrize("x", [150, 200, 230, 260, 300])
def test_a_foot_valve_stands_clear_of_a_pump_pinned_under_its_tank(x):
    """Draw the sheet, with the valve above the pump and below the tank."""
    pump = U.Pump("P-1")
    pump.pin(x=x, y=350)
    fs, foot = _sump(pump, (200, 100))
    fs.to_svg(diagram="p&id")
    assert foot.frame is not None and pump.frame is not None
    assert foot.frame.y_max < pump.frame.y


def test_a_foot_valve_on_a_long_drop_hangs_from_the_level_run():
    """Take the level leg over a longer falling one, so no run is drawn over another."""
    pump = U.Pump("P-1")
    pump.pin(x=350, y=500)
    fs, foot = _sump(pump, (100, 100))
    fs.to_svg(diagram="p&id")
    assert foot.frame is not None
    assert foot.frame.x > 140
    assert {i.code for i in fs.validate()} <= {"stream-table-missing"}


def test_a_foot_valve_ahead_of_a_pump_left_of_its_tank_crosses_no_line():
    """Leave the valve under the tank, clear of the pump's discharge."""
    pump = U.Pump("P-1")
    pump.pin(x=240, y=510)
    fs, _ = _sump(pump, (400, 300))
    fs.to_svg(diagram="p&id")
    assert crossing_count([stream_polyline(s) for s in fs.streams]) == 0


def test_a_foot_valve_takes_the_longest_level_run():
    """Leave the short level stub at the nozzle for the longer run beyond it."""
    pump = U.Pump("P-1", variant="submersible")
    pump.pin(x=490, y=460)
    fs, _ = _sump(pump, (400, 400), U.Vessel("V-1"))
    fs.to_svg(diagram="p&id")
    assert {i.code for i in fs.validate()} <= {"stream-table-missing"}


def test_a_foot_valve_alone_on_its_run_stands_midway_along_it():
    """Leave room for a pipe between the valve and the pump past it."""
    pump = U.Pump("P-1", variant="submersible")
    pump.pin(x=650, y=400)
    fs, _ = _sump(pump, (400, 400), U.Vessel("V-1"))
    fs.to_svg(diagram="p&id")
    assert {i.code for i in fs.validate()} <= {"stream-table-missing"}


@pytest.mark.parametrize("variant", ["default", "submersible"])
def test_a_foot_valve_stands_clear_of_the_gate_after_it(variant):
    """Draw both on one pipe, with neither over the other nor the pump."""
    fs = Flowsheet("sump")
    vessel = fs.add(U.Vessel("V-1"))
    foot = fs.add(devices.CheckValve("FV-1", variant="foot"))
    gate = fs.add(U.Valve("HV-1", variant="gate"))
    pump = fs.add(U.Pump("P-1", variant=variant))
    fs.connect(vessel.outlet, foot.inlet)
    fs.connect(foot.outlet, gate.inlet)
    fs.connect(gate.outlet, pump.suction)
    fs.connect(pump.discharge, fs.add(U.Product("Out")).inlet)
    fs.to_svg(diagram="p&id")
    assert {i.code for i in fs.validate()} <= {"stream-table-missing"}


@pytest.mark.parametrize("ahead", [["gate"], ["strainer", "strainer"]])
def test_foot_valves_on_parallel_pumps_stand_clear_of_the_lines_beside_them(ahead):
    """Draw three pumps, each behind its fittings and a foot valve, with none over another."""
    fs = Flowsheet("sump")
    split = fs.add(U.Splitter("H", n_outlets=3))
    fs.connect(fs.add(U.Feed("Pond")).outlet, split.inlet)
    for k in range(3):
        kinds = {"gate": U.Valve, "strainer": U.Fitting}
        fittings = [fs.add(kinds[v](f"{v[:2]}-{k}{n}", variant=v)) for n, v in enumerate(ahead)]
        foot = fs.add(devices.CheckValve(f"FV-{k}", variant="foot"))
        pump = fs.add(U.Pump(f"P-{k}"))
        line = [split.outlets[k]]
        for device in (*fittings, foot):
            line += [device.inlet, device.outlet]
        line += [pump.suction, pump.discharge, fs.add(U.Product(f"O{k}")).inlet]
        for source, dest in zip(line[::2], line[1::2]):
            fs.connect(source, dest)
    fs.to_svg(diagram="p&id")
    assert not [i for i in fs.validate() if i.code == "unit-overlap"]


def test_four_parallel_pumps_drawn_from_below_keep_their_fittings_apart():
    """Draw each check valve and gate after a pump clear of the next pump's."""
    fs = Flowsheet("sump")
    split = fs.add(U.Splitter("H", n_outlets=4))
    fs.connect(fs.add(U.Feed("Feed")).outlet, split.inlet)
    mix = fs.add(U.Mixer("M", n_inlets=4))
    for k in range(4):
        foot = fs.add(devices.CheckValve(f"FV-{k}", variant="foot"))
        pump = fs.add(U.Pump(f"P-{k}", variant="vertical_turbine"))
        check = fs.add(devices.CheckValve(f"NRV-{k}"))
        gate = fs.add(U.Valve(f"HD-{k}", variant="gate"))
        fs.connect(split.outlets[k], foot.inlet)
        fs.connect(foot.outlet, pump.suction)
        fs.connect(pump.discharge, check.inlet)
        fs.connect(check.outlet, gate.inlet)
        fs.connect(gate.outlet, mix.inlets[k])
    fs.connect(mix.outlet, fs.add(U.Product("Out")).inlet)
    fs.to_svg(diagram="p&id")
    assert not [i for i in fs.validate() if i.code == "unit-overlap"]
