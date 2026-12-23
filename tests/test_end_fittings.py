"""Check the end fittings: blind flange, cap, plug, hose connection and sample point."""

import pytest
from marks import assert_inked, off_ink
from test_drawio import _model, _style

from pandid import (
    BlindFlange,
    Cap,
    EndFitting,
    Feed,
    Flowsheet,
    Heater,
    HoseConnection,
    Plug,
    Product,
    Pump,
    Reactor,
    SamplePoint,
    ShellAndTubeExchanger,
    Tank,
    Tee,
    Valve,
    Vessel,
)
from pandid.document import equipment_table
from pandid.layout.attach import _free_face, _nozzle_keepouts
from pandid.layout.conflicts import boxes_overlap
from pandid.portgeom import port_point, resolve_port, unit_box
from pandid.render.drawio import label_box
from pandid.render.svg import _erases, _ink, _obstacle, _unit_label_box, unit_tags
from pandid.render.symbols import default_registry
from pandid.units import Unit
from pandid.validate import _pin_call

#: Each class, its variant, its box and the points its mark passes
#: through: the neck from the nozzle, then the closure.
ROWS = [
    (
        BlindFlange,
        "blind_flange",
        (15.0, 12.5),
        [(0, 6.25), (5, 6.25), (10, 6.25), (10, 0), (10, 3), (10, 12.5), (15, 0), (15, 12.5)],
    ),
    (Cap, "cap", (10.0, 12.5), [(0, 6.25), (5, 6.25), (10, 6.25), (10, 0), (10, 12.5)]),
    (
        Plug,
        "plug",
        (16.25, 6.25),
        [(0, 3.125), (5, 3.125), (10, 3.125), (10, 0), (16.25, 0), (16.25, 6.25), (10, 6.25)],
    ),
    (
        HoseConnection,
        "hose_connection",
        (16.25, 12.5),
        [(0, 6.25), (5, 6.25), (10, 6.25), (16.25, 0), (10, 0), (10, 3), (10, 12.5), (16.25, 12.5)],
    ),
    (
        SamplePoint,
        "sample_point",
        (23.0, 15.0),
        [
            (0, 7.5),
            (5, 7.5),
            (10, 7.5),
            (10, 0),
            (10, 4),
            (10, 15),
            (23, 7.5),
            (16.5, 3.75),
            (16.5, 11.25),
        ],
    ),
]

#: Every end fitting class.
ALL = [BlindFlange, Cap, Plug, HoseConnection, SamplePoint]


def _vessel_sheet() -> tuple[Flowsheet, Vessel]:
    """Return a fed vessel whose vent, relief and drain are free."""
    fs = Flowsheet("Ends")
    vessel = fs.add(Vessel("V-101"))
    fs.connect(fs.add(Feed("Feed")).outlet, vessel.inlet)
    fs.connect(vessel.outlet, fs.add(Product("Product")).inlet)
    return fs, vessel


def _drain_sheet() -> tuple[Flowsheet, Valve]:
    """Return a line with a drain valve on a tee, its outlet free."""
    fs = Flowsheet("Drain")
    tee = fs.add(Tee())
    valve = fs.add(Valve("HV-1"))
    fs.connect(fs.add(Feed("Feed")).outlet, tee.inlet)
    fs.connect(tee.outlet, fs.add(Product("Product")).inlet)
    fs.connect(tee.branch, valve.inlet)
    return fs, valve


def _assert_seated(fitting: Unit, host: Unit, port: str) -> None:
    """Check a fitting's neck starts on the nozzle and it reaches away from the host."""
    assert fitting.frame is not None and host.frame is not None
    (px, py), _, face = resolve_port(host, host.frame, port)
    assert port_point(fitting, fitting.frame, "inlet") == pytest.approx((px, py))
    x0, y0, x1, y1 = unit_box(fitting, fitting.frame)
    reach = {"N": py - y0, "S": y1 - py, "E": x1 - px, "W": px - x0}[face]
    back = {"N": y1 - py, "S": py - y0, "E": px - x0, "W": x1 - px}[face]
    assert reach == pytest.approx(default_registry.for_unit(fitting).width)
    assert back == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize("cls,variant,box,ink", ROWS)
def test_each_class_draws_its_row(cls, variant: str, box, ink):
    """Check each class draws its variant in its box, the neck's start its one port."""
    unit = cls()
    sym = default_registry.for_unit(unit)
    assert sym is default_registry.for_unit(EndFitting(variant=variant))
    assert (sym.width, sym.height) == box
    assert sym.ports == {"inlet": (0.0, box[1] / 2)}
    assert unit.tag == ""
    assert_inked(unit, ink)
    w, h = box
    outline = [((0, 0), (w, 0)), ((w, 0), (w, h)), ((w, h), (0, h)), ((0, h), (0, 0))]
    assert off_ink(ink, outline), "an empty box would pass this guard"


def test_a_bare_end_fitting_is_a_cap():
    """Check the base class draws the cap, as Fitting draws a flanged joint."""
    assert EndFitting().variant == "cap"


def test_the_flange_faces_stand_apart_and_the_cap_has_one():
    """Check the blind flange draws two faces and the cap one, on the neck's end."""
    flange = default_registry.for_unit(BlindFlange()).svg
    cap = default_registry.for_unit(Cap()).svg
    assert flange.count('y1="0" x2=') == 2
    assert cap.count('y1="0" x2=') == 1


@pytest.mark.parametrize("port", ["vent", "drain", "relief"])
@pytest.mark.parametrize("cls", ALL)
def test_an_end_fitting_closes_a_free_nozzle(cls, port: str):
    """Check a fitting sits on a vessel nozzle, its neck on the nozzle, reaching out."""
    fs, vessel = _vessel_sheet()
    fitting = fs.add(cls(), on=vessel.ports[port])
    fs.route()
    _assert_seated(fitting, vessel, port)
    assert fs.validate(diagram="p&id") == []


@pytest.mark.parametrize("cls", ALL)
def test_an_end_fitting_closes_a_line_end(cls):
    """Check a fitting sits on the free outlet of a drain valve."""
    fs, valve = _drain_sheet()
    fitting = fs.add(cls(), on=valve.outlet)
    fs.route()
    _assert_seated(fitting, valve, "outlet")
    assert fs.validate(diagram="p&id") == []


def test_a_fitting_follows_its_nozzle_when_the_host_moves():
    """Check a fitting is drawn where the host's nozzle is, wherever the host goes."""
    fs, vessel = _vessel_sheet()
    plug = fs.add(Plug(), on=vessel.drain)
    fs.route()
    vessel.pin(x=400, y=300)
    fs.route()
    _assert_seated(plug, vessel, "drain")


def test_a_closed_nozzle_takes_no_line():
    """Check connect() refuses a nozzle a fitting closes, and the fitting's own end."""
    fs, vessel = _vessel_sheet()
    flange = fs.add(BlindFlange(), on=vessel.vent)
    flare = fs.add(Product("Flare"))
    with pytest.raises(ValueError, match="BLIND_FLANGE closes V-101.vent"):
        fs.connect(vessel.vent, flare.inlet)
    feed = fs.add(Feed("Gas"))
    with pytest.raises(ValueError, match="BLIND_FLANGE closes V-101.vent"):
        fs.connect(feed.outlet, flange.inlet)
    loose = fs.add(Cap())
    with pytest.raises(ValueError, match="takes no line. An end fitting is put on the end"):
        fs.connect(feed.outlet, loose.inlet)
    assert vessel.vent.stream is None and flange.inlet.stream is None
    assert feed.outlet.stream is None


def test_on_takes_a_free_end_and_an_end_fitting():
    """Check each refusal of on= names the cure and leaves the sheet as it was."""
    fs, vessel = _vessel_sheet()
    line = vessel.inlet.stream
    assert line is not None
    before = len(fs.units)
    cases = [
        (lambda: fs.add(Cap(), on=vessel.inlet), "already carries"),
        (lambda: fs.add(Cap(), on=line), "Give the port it closes"),
        (lambda: fs.add(Valve("HV-2"), on=vessel.vent), "closes a free nozzle"),
        (lambda: fs.add(Cap(), on=vessel.vent, at=0.5), "at= is a position"),
    ]
    for call, words in cases:
        with pytest.raises(ValueError, match=words):
            call()
        assert len(fs.units) == before
    fs.add(Cap(), on=vessel.vent)
    with pytest.raises(ValueError, match="already closes"):
        fs.add(Plug(), on=vessel.vent)
    assert len(fs.units) == before + 1


def test_a_spare_numbered_nozzle_closed_by_a_blind_is_accounted_for():
    """Check a blind on a spare numbered nozzle leaves no unconnected-nozzle finding."""
    fs = Flowsheet("Spare")
    vessel = fs.add(Vessel("V-101", inputs=2))
    fs.connect(fs.add(Feed("Feed")).outlet, vessel.in_1)
    fs.connect(vessel.outlet, fs.add(Product("Product")).inlet)
    assert "nozzle-unconnected" in [i.code for i in fs.validate(diagram="p&id")]
    fs.add(BlindFlange(), on=vessel.in_2)
    assert fs.validate(diagram="p&id") == []


def test_a_tag_keeps_off_the_side_a_fitting_closes():
    """Check the vessel's tag leaves the top when a blind closes its vent."""
    fs, vessel = _vessel_sheet()
    fs.route()
    assert vessel.frame is not None and vessel.frame.label_pos == "top"
    fs.add(BlindFlange(), on=vessel.vent)
    fs.route()
    assert vessel.frame is not None and vessel.frame.label_pos != "top"


def test_the_spec_round_trip_keeps_each_fitting_on_its_nozzle():
    """Check to_dict() writes each seat and from_dict() puts it back."""
    fs, vessel = _vessel_sheet()
    fs.add(Cap(), on=vessel.vent)
    fs.add(Cap(), on=vessel.relief)
    fs.add(Plug(), on=vessel.drain)
    spec = fs.to_dict()
    assert [(u["name"], u["on"]) for u in spec["units"] if "on" in u] == [
        ("CAP", ["V-101", "vent"]),
        ("CAP (2)", ["V-101", "relief"]),
        ("PLUG", ["V-101", "drain"]),
    ]
    again = Flowsheet.from_dict(spec)
    assert again.to_dict() == spec
    fs.route()
    again.route()
    for one, other in zip(fs.units, again.units):
        assert one.frame == other.frame


def test_each_fitting_exports_to_drawio_turned_as_the_svg_draws_it():
    """Check the draw.io export draws a seated fitting in its own cell, turned with it."""
    fs, vessel = _vessel_sheet()
    plug = fs.add(Plug(), on=vessel.drain)
    fs.route()
    assert plug.frame is not None and plug.frame.orientation == 90
    cell = next(
        c
        for c in _model(fs, diagram="p&id").iter("mxCell")
        if c.get("id") == f"u{fs.units.index(plug)}"
    )
    style = _style(cell)
    assert style["shape"].startswith("stencil(")
    assert style["direction"] == "south"


def test_a_tap_keeps_off_a_closed_nozzle():
    """Check a balloon on a closed nozzle's face taps beside the fitting, not through it."""
    fs = Flowsheet("Tap")
    vessel = fs.add(Vessel("V-101"))
    fs.connect(fs.add(Feed("Feed")).outlet, vessel.inlet)
    fs.add(BlindFlange(), on=vessel.outlet)
    fs.add_instrument("PI", 1, sensing=vessel, face="E")
    fs.route()
    assert "tap-crosses-unit" not in [i.code for i in fs.validate(diagram="p&id")]


def test_an_unfaced_balloon_takes_no_closed_face():
    """Check a free face for a balloon is one no line leaves and no fitting closes."""
    fs, vessel = _vessel_sheet()
    fs.route()
    assert _free_face(vessel) == "N"
    fs.add(Cap(), on=vessel.vent)
    fs.route()
    assert _free_face(vessel) == "S"
    fs.add(Plug(), on=vessel.drain)
    fs.route()
    assert _free_face(vessel) == "E"


def test_an_off_centre_closed_nozzle_leaves_its_face_free():
    """Check a capped relief beside the top's middle leaves the top free for a balloon."""
    fs, vessel = _vessel_sheet()
    fs.add(Cap(), on=vessel.relief)
    fs.add_instrument("PI", 1, sensing=vessel)
    fs.route()
    assert _free_face(vessel) == "N"
    assert fs.validate(diagram="p&id") == []


def test_a_closed_nozzle_keeps_its_escape_clear():
    """Check balloons keep off a closed nozzle as off a connected one."""
    fs, vessel = _vessel_sheet()
    fs.route()
    before = len(_nozzle_keepouts(fs))
    fs.add(Cap(), on=vessel.vent)
    fs.route()
    assert len(_nozzle_keepouts(fs)) == before + 1


def test_an_overlap_with_a_seated_fitting_names_its_host():
    """Check the cure for a seated fitting's overlap moves its host, not the fitting."""
    fs, vessel = _vessel_sheet()
    vessel.pin(x=300, y=200)
    cap = fs.add(Cap(), on=vessel.vent)
    fs.route()
    assert cap.frame is not None
    valve = fs.add(Valve("HV-9"))
    valve.pin(x=cap.frame.x - 5, y=cap.frame.y - 8)
    fs.route()
    found = [i.message for i in fs.validate(diagram="p&id") if i.code == "unit-overlap"]
    assert found and all("CAP is drawn on V-101.vent and moves with V-101" in m for m in found)
    assert not any("on CAP" in m for m in found)


def test_two_fittings_on_one_host_are_parted_by_a_larger_host():
    """Check the cure for two fittings overlapping on one host is a larger host, and works."""

    def overlaps(width: float) -> list[str]:
        fs = Flowsheet("Crowded")
        tank = fs.add(Tank("T", width=width, height=40))
        fs.connect(fs.add(Feed("Feed")).outlet, tank.inlet)
        fs.connect(tank.outlet, fs.add(Product("Product")).inlet)
        fs.add(Cap(), on=tank.vent)
        fs.add(Cap(), on=tank.relief)
        fs.route()
        return [i.message for i in fs.validate(diagram="p&id") if i.code == "unit-overlap"]

    (found,) = overlaps(25)
    assert "No pin parts them" in found and "a larger width= or height=" in found
    assert ".pin(" not in found
    assert overlaps(40) == []


def test_the_pin_call_for_a_seated_fitting_pins_its_host():
    """Check the pin() advice for a seated fitting names its host."""
    fs, vessel = _vessel_sheet()
    assert _pin_call(fs.add(Cap(), on=vessel.vent)) == "call .pin(x=..., y=...) on V-101"


def test_a_fitting_on_a_packaged_unit_is_in_its_package():
    """Check a fitting drawn on a package member is not reported outside the package."""
    fs, vessel = _vessel_sheet()
    fs.add(Cap(), on=vessel.vent)
    fs.package("PK-1", [vessel])
    fs.route()
    assert "package-encloses" not in [i.code for i in fs.validate(diagram="p&id")]


@pytest.mark.parametrize("call", ["nozzle", "pin"])
def test_a_fitting_is_placed_only_by_the_port_it_closes(call: str):
    """Check a seated fitting refuses nozzle() and pin(), and a placed one is not seated."""
    fs, vessel = _vessel_sheet()
    cap = fs.add(Cap(), on=vessel.vent)
    cure = (
        r"reaches out of V-101\.vent, which is drawn on N only"
        if call == "nozzle"
        else r"call \.pin\(\) on V-101"
    )
    with pytest.raises(ValueError, match=f"placed by the port it closes.*{cure}"):
        if call == "nozzle":
            cap.nozzle("inlet", "W")
        else:
            cap.pin(x=500, y=500)
    assert cap._port_faces == {} and cap.pin_ is None
    placed = Plug().nozzle("inlet", "W") if call == "nozzle" else Plug().pin(x=500, y=500)
    before = len(fs.units)
    with pytest.raises(ValueError, match=f"takes no {call}"):
        fs.add(placed, on=vessel.drain)
    assert len(fs.units) == before and placed.on is None


def test_on_names_the_unit_given_for_a_port():
    """Check on= with a unit says to give one of its ports."""
    fs, vessel = _vessel_sheet()
    with pytest.raises(
        ValueError,
        match=r"line end, but V-101 is a unit\. Give the port it closes, as on=V-101\.vent",
    ):
        fs.add(Cap(), on=vessel)  # type: ignore[arg-type]


def test_on_names_no_closed_port_as_the_example():
    """Check on= with a unit suggests only a port still free, else a generic one."""
    fs, vessel = _vessel_sheet()
    fs.add(Cap(), on=vessel.vent)
    with pytest.raises(ValueError, match=r"as on=V-101\.relief"):
        fs.add(Cap(), on=vessel)  # type: ignore[arg-type]
    valve = fs.add(Valve("HV"))
    fs.add(Cap(), on=valve.inlet)
    fs.add(Cap(), on=valve.outlet)
    with pytest.raises(
        ValueError, match=r"but HV is a unit\. Give the port it closes, as on=valve\.outlet"
    ):
        fs.add(Cap(), on=valve)  # type: ignore[arg-type]


def test_the_nozzle_refusal_names_the_host_call_that_turns_the_fitting():
    """Check a seated fitting's nozzle() refusal names a host nozzle() call that works."""
    fs = Flowsheet("Turn")
    reactor = fs.add(Reactor("R-1"))
    flange = fs.add(BlindFlange(), on=reactor.outlet)
    with pytest.raises(ValueError, match=r"R-1\.nozzle\('outlet', face\) turns it"):
        flange.nozzle("inlet", "E")
    reactor.nozzle("outlet", "E")
    fs.route()
    assert flange.frame is not None and flange.frame.orientation == 0
    _assert_seated(flange, reactor, "outlet")


@pytest.mark.parametrize("port", ["signal", "energy", "drive"])
def test_on_refuses_a_port_that_is_no_pipe(port: str):
    """Check on= refuses a signal, energy or shaft port and leaves the sheet as it was."""
    fs, vessel = _vessel_sheet()
    if port == "signal":
        end = fs.add_instrument("PI", 1, sensing=vessel).ports["sig_out"]
    elif port == "energy":
        end = fs.add(Heater("E-1")).utility_in
    else:
        end = fs.add(Pump("P-1")).drive
    before = len(fs.units)
    with pytest.raises(ValueError, match=f"is a {end.role} connection"):
        fs.add(Cap(), on=end)
    assert len(fs.units) == before


def test_on_refuses_a_port_on_another_sheet():
    """Check on= refuses a port of a unit on no sheet or another sheet."""
    fs, _ = _vessel_sheet()
    other, vessel = _vessel_sheet()
    loose = Vessel("V-9")
    for end in (vessel.vent, loose.vent):
        with pytest.raises(ValueError, match="not on 'Ends'"):
            fs.add(Cap(), on=end)
    assert not any(isinstance(u, EndFitting) for u in (*fs.units, *other.units))


def _seats(seat: bool) -> list[tuple[str, float, float]]:
    """Return where a pump train's units are drawn, with or without fittings seated."""
    fs = Flowsheet("Seats")
    pump = fs.add(Pump("P-1"))
    vessel = fs.add(Vessel("V-101"))
    if seat:
        fs.add(BlindFlange(), on=vessel.vent)
    fs.connect(vessel.outlet, pump.suction)
    fs.connect(fs.add(Feed("Feed")).outlet, vessel.inlet)
    if seat:
        fs.add(Cap(), on=pump.discharge)
    fs.route()
    return [
        (u.name, u.frame.x, u.frame.y)
        for u in fs.units
        if u.frame is not None and not isinstance(u, EndFitting)
    ]


def test_a_seated_fitting_takes_no_place_in_the_layout():
    """Check seating fittings moves no unit of the sheet."""
    assert _seats(True) == _seats(False)


def test_a_sample_points_triangle_points_away_from_the_line():
    """Check a sample point on a line coming down draws its apex below its base."""
    fs, valve = _drain_sheet()
    valve.pin(orientation=90)
    point = fs.add(SamplePoint(), on=valve.outlet)
    fs.route()
    assert point.frame is not None and point.frame.orientation == 90
    _assert_seated(point, valve, "outlet")


def test_a_sampling_station_draws_a_cooled_sample_to_its_point():
    """Check a sample taken off a line through a tee and a coil cooler draws clean."""
    fs = Flowsheet("Sampling")
    tee = fs.add(Tee())
    fs.connect(fs.add(Feed("Feed")).outlet, tee.inlet)
    fs.connect(tee.outlet, fs.add(Product("Product")).inlet)
    root = fs.add(Valve("HV-101"))
    fs.connect(tee.branch, root.inlet)
    cooler = fs.add(
        ShellAndTubeExchanger("SC-101", variant="coil_tube", description="Sample cooler")
    )
    fs.connect(root.outlet, cooler.tube_in)
    fs.connect(fs.add(Feed("CWS")).outlet, cooler.shell_in)
    fs.connect(cooler.shell_out, fs.add(Product("CWR")).inlet)
    outlet = fs.add(Valve("HV-102"))
    fs.connect(cooler.tube_out, outlet.inlet)
    point = fs.add(SamplePoint(), on=outlet.outlet)
    fs.route()
    _assert_seated(point, outlet, "outlet")
    assert fs.validate(diagram="p&id") == []
    assert [r["tag"] for r in fs.equipment_list()] == ["SC-101"]


@pytest.mark.parametrize("cls", ALL)
def test_a_typed_name_is_drawn_as_the_tag_and_a_default_one_is_not(cls):
    """Check a typed name is drawn beside the fitting in SVG and draw.io, a default one nowhere."""
    fs, vessel = _vessel_sheet()
    tagged = fs.add(cls("AP-101"), on=vessel.drain)
    plain = fs.add(cls(), on=vessel.vent)
    again = fs.add(cls(), on=vessel.relief)
    assert (tagged.tag, plain.tag, again.tag) == ("AP-101", "", "")
    svg = fs.to_svg()
    values = [c.get("value") or "" for c in _model(fs).iter("mxCell")]
    assert svg.count(">AP-101<") == 1 and values.count("AP-101") == 1
    for name in (plain.name, again.name):
        assert f">{name}<" not in svg and name not in values


def _assert_tags_clear(fs: Flowsheet) -> None:
    """Check each fitting's tag erases no symbol or line and covers no other label."""
    placed = unit_tags(fs, None, "vertical")
    ink = _ink(fs, "vertical")
    tags = [(u, tag, items) for u, tag, items in placed if isinstance(u, EndFitting)]
    assert tags and all(tag is not None for _, tag, _ in tags)
    for u, tag, items in tags:
        obstacles = [
            _obstacle(unit_box(v, v.frame)) for v in fs.units if v is not u and v.frame is not None
        ]
        for box, labels in (
            (
                _unit_label_box(tag),
                [_unit_label_box(t) for v, t, _ in placed if v is not u and t is not None],
            ),
            (label_box(u, tag, items), [label_box(v, t, i) for v, t, i in placed if v is not u]),
        ):
            assert box is not None
            assert _erases(box, ink, obstacles) == (0, 0, 0), (u.name, box)
            assert not any(b is not None and boxes_overlap(box, b) for b in labels), u.name


@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("orientation", [0, 90, 180, 270])
def test_a_fitting_tag_keeps_clear_at_every_turn(orientation: int, mirrored: bool):
    """Check a tagged fitting on a line end labels clear of its valve, the line and their tags."""
    fs, valve = _drain_sheet()
    valve.pin(orientation=orientation, mirrored=mirrored)
    fs.add(SamplePoint("AP-101"), on=valve.outlet)
    fs.route()
    _assert_tags_clear(fs)


def test_tags_on_neighbouring_nozzles_keep_clear_of_each_other():
    """Check fittings tagged on the vessel's adjacent vent and relief, and its drain, label apart."""
    fs, vessel = _vessel_sheet()
    fs.add(BlindFlange("BF-1"), on=vessel.vent)
    fs.add(Cap("CAP-7"), on=vessel.relief)
    fs.add(SamplePoint("AP-101"), on=vessel.drain)
    fs.add_instrument("LI", 1, sensing=vessel)
    fs.route()
    _assert_tags_clear(fs)
    assert fs.validate(diagram="p&id") == []


def test_the_spec_keeps_a_typed_tag_and_a_default_name_apart():
    """Check a spec, as written before tags were drawn too, reads back each fitting's tag."""
    spec = {
        "name": "Ends",
        "units": [
            {"kind": "Valve", "name": "HV"},
            {"kind": "Cap", "name": "CAP", "variant": "cap", "on": ["HV", "inlet"]},
            {"kind": "Cap", "name": "CAP (2)", "variant": "cap", "on": ["HV", "outlet"]},
            {"kind": "Vessel", "name": "V-101"},
            {
                "kind": "SamplePoint",
                "name": "AP-101",
                "variant": "sample_point",
                "on": ["V-101", "drain"],
            },
        ],
    }
    fs = Flowsheet.from_dict(spec)
    assert [u.tag for u in fs.units] == ["HV", "", "", "V-101", "AP-101"]
    assert fs.to_dict()["units"] == spec["units"]
    fs.route()
    again = Flowsheet.from_dict(fs.to_dict())
    assert again.to_svg() == fs.to_svg()


def test_a_typed_fitting_tag_names_one_item():
    """Check a typed tag may not repeat, while untagged fittings may."""
    fs, vessel = _vessel_sheet()
    fs.add(SamplePoint("AP-101"), on=vessel.drain)
    with pytest.raises(ValueError, match="A unit with the name 'AP-101' already exists"):
        fs.add(SamplePoint("AP-101"), on=vessel.vent)
    with pytest.raises(ValueError, match="A unit with the name 'AP-101' already exists"):
        fs.add(Cap("AP-101"), on=vessel.vent)
    fs.add(Cap(), on=vessel.vent)
    fs.add(Cap(), on=vessel.relief)
    assert [u.name for u in fs.units if isinstance(u, EndFitting)] == ["AP-101", "CAP", "CAP (2)"]


def test_a_tagged_fitting_is_scheduled_like_a_valve():
    """Check a tagged fitting stays off the equipment list but an included table lists it."""
    fs, vessel = _vessel_sheet()
    fs.add(SamplePoint("AP-101", description="Spec 5"), on=vessel.drain)
    assert [r["tag"] for r in fs.equipment_list()] == ["V-101"]
    assert [row[:2] for row in equipment_table(fs, include=["AP-101"]).rows] == [
        ("AP-101", "Spec 5")
    ]


def test_on_names_no_shaft_port_as_the_example():
    """Check on= with a pump whose pipe ports are closed suggests no shaft port."""
    fs = Flowsheet("Shaft")
    pump = fs.add(Pump("P-1"))
    fs.add(Cap(), on=pump.suction)
    fs.add(Cap(), on=pump.discharge)
    with pytest.raises(
        ValueError, match=r"but P-1 is a unit\. Give the port it closes, as on=valve\.outlet"
    ):
        fs.add(Cap(), on=pump)  # type: ignore[arg-type]


def test_a_typed_tag_takes_a_side_and_a_default_name_takes_none():
    """Check label_pos sets a tagged fitting's side and is refused without a tag."""
    fs, vessel = _vessel_sheet()
    point = fs.add(SamplePoint("AP-101", label_pos="left"), on=vessel.drain)
    fs.route()
    assert point.frame is not None and point.frame.label_pos == "left"
    with pytest.raises(TypeError, match="give it a name to tag it"):
        Cap(label_pos="left")
