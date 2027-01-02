"""What validate() reports after a render, and that following a finding's advice clears it."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

import pandid as P
from pandid.cli import EXIT_FAILED, EXIT_OK, main


def _codes(fs: P.Flowsheet, **kw: Any) -> list[str]:
    return [i.code for i in fs.validate(**kw)]


def _said(fs: P.Flowsheet, code: str) -> str:
    (issue,) = [i for i in fs.validate() if i.code == code]
    assert issue.severity == "warning"
    return issue.message


def _labelled(offset: float = 26) -> P.Flowsheet:
    """Build a valve whose fail letters fall on a trip balloon at a small offset."""
    fs = P.Flowsheet("labelled")
    feed, product = fs.add(P.Feed("F")), fs.add(P.Product("P"))
    valve = fs.add(P.Valve("XV-601", actuator="piston", fail="closed"))
    fs.connect(feed.outlet, valve.inlet)
    fs.connect(valve.outlet, product.inlet)
    fs.add_instrument("PSLL", 508, acting_on=valve, face="S", offset=offset, variant="sis")
    return fs


def test_a_render_finding_is_in_validate_once_until_the_sheet_is_edited() -> None:
    fs = _labelled()
    fs.route()
    assert "label-over-balloon" not in _codes(fs)

    for _ in range(2):
        fs.to_svg(diagram="p&id")
        fs.to_drawio(diagram="p&id")
        assert _codes(fs).count("label-over-balloon") == 1
        assert fs.validate() == fs.validate()

    fs.streams[0].properties["Flow (kg/h)"] = "100"
    assert "label-over-balloon" not in _codes(fs)
    fs.to_svg(diagram="p&id")
    assert "label-over-balloon" in _codes(fs)


@pytest.mark.parametrize(
    "edit",
    [
        lambda fs: fs.add(P.Tank("TK-9")),
        lambda fs: fs.units[2].pin(x=300, y=300),
        lambda fs: fs.streams[0].via([(150, 60)]),
        lambda fs: setattr(fs.units[2], "fail", "open"),
        lambda fs: setattr(fs.stream_labels, "enclosure", "box"),
        lambda fs: setattr(fs, "auto_faces", False),
        lambda fs: setattr(fs, "stream_naming_scheme", "L{n}"),
        lambda fs: setattr(fs, "stream_number_start", 50),
        lambda fs: setattr(fs, "line_number_start", 50),
    ],
)
def test_every_kind_of_edit_drops_the_findings_of_the_render(
    edit: Callable[[P.Flowsheet], object],
) -> None:
    fs = _labelled()
    fs.to_svg(diagram="p&id")
    assert "label-over-balloon" in _codes(fs)
    edit(fs)
    assert "label-over-balloon" not in _codes(fs)


def test_validate_includes_the_findings_of_the_diagram_type_asked_for() -> None:
    fs = _labelled()
    fs.to_svg(diagram="p&id")
    assert "label-over-balloon" not in _codes(fs, diagram="pfd")
    fs.to_svg(diagram="bfd", check=False)
    fs.streams[0].name = "S1"
    assert "label-over-balloon" in _codes(fs, diagram="p&id")
    with pytest.raises(ValueError, match="diagram"):
        fs.validate(diagram="sketch")


def test_validate_keeps_the_table_sheets_findings_beside_the_diagrams() -> None:
    fs = _labelled()
    fs.streams[0].properties = {"Flow (kg/h)": "100"}
    fs.to_svg(diagram="p&id")
    fs.to_svg(diagram="p&id", show_stream_table="sheet")
    assert {"label-over-balloon", "table-sheet-unnumbered"} <= set(_codes(fs))


def test_validate_lists_a_finding_of_both_formats_once() -> None:
    fs = P.Flowsheet("dense")
    for i, (y, x) in enumerate([(100, 60), (112, 60)]):
        feed = fs.add(P.Feed(f"F{i}")).pin(x=x, y=y * 3)
        product = fs.add(P.Product(f"P{i}")).pin(x=300, y=y * 3)
        fs.connect(feed.outlet, product.inlet, name=f"LONG-NUMBER-{i}")
    fs.stream_labels.enclosure = "circle"
    fs.to_svg(check=False)
    svg = {i.message for i in fs.warnings if i.code.startswith("enclosure-over-")}
    fs.to_drawio(check=False)
    assert svg and svg == {i.message for i in fs.warnings if i.code.startswith("enclosure-over-")}
    found = [i.message for i in fs.validate() if i.code.startswith("enclosure-over-")]
    assert sorted(found) == sorted(svg)


def test_validate_leaves_out_what_only_the_draw_io_export_loses() -> None:
    fs = P.Flowsheet("approximated")
    fs.add(P.Crusher("CR-1"))
    fs.to_svg()
    before = fs.validate()
    fs.to_drawio()
    assert "drawio-approximated" in [i.code for i in fs.warnings]
    assert fs.validate() == before


def test_validate_judges_the_stream_table_it_is_asked_about_not_the_one_last_drawn() -> None:
    fs = P.Flowsheet("table")
    line = fs.connect(fs.add(P.Feed("F")).outlet, fs.add(P.Product("P")).inlet)
    line.properties = {"Flow (kg/h)": "100"}
    fs.to_svg()
    assert _codes(fs) == ["stream-table-undrawn"]
    assert _codes(fs, show_stream_table=True) == []


def test_a_label_over_a_balloon_clears_with_the_offset_it_names() -> None:
    fs = _labelled()
    fs.to_svg(diagram="p&id")
    said = _said(fs, "label-over-balloon")
    assert "offset= (now 26)" in said and "on PSLL-508" in said
    fs = _labelled(offset=60)
    fs.to_svg(diagram="p&id")
    assert fs.validate() == []


def test_the_command_line_validates_the_findings_of_a_render(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    spec = tmp_path / "labelled.json"
    spec.write_text(json.dumps(_labelled().to_dict()), encoding="utf-8")
    assert main(["validate", "--diagram", "p&id", str(spec)]) == EXIT_OK
    assert "label-over-balloon" in capsys.readouterr().out
    assert [p.name for p in tmp_path.iterdir()] == ["labelled.json"]


def test_draw_prints_what_only_the_draw_io_export_loses(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    fs = P.Flowsheet("approximated")
    fs.add(P.Crusher("CR-1"))
    spec = tmp_path / "crusher.json"
    spec.write_text(json.dumps(fs.to_dict()), encoding="utf-8")
    assert main(["draw", str(spec), "-o", str(tmp_path / "x.drawio")]) == EXIT_OK
    said = capsys.readouterr().err
    assert said.count("warning: CR-1 has no draw.io stencil") == 1
    assert "see: pandid validate" not in said


def test_the_command_line_refuses_the_table_sheet_draw_refuses(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    fs = _labelled()
    fs.title_block = P.TitleBlock(drawing_number="PID-1")
    fs.stream_table.sheet_drawing_number = "PID-1"
    fs.streams[0].properties = {"Flow (kg/h)": "100"}
    spec = tmp_path / "numbered.json"
    spec.write_text(json.dumps(fs.to_dict()), encoding="utf-8")
    said = []
    for command in (["draw", "-o", str(tmp_path / "x.svg")], ["validate"]):
        assert main([*command, "--stream-table", "sheet", "--", str(spec)]) == EXIT_FAILED
        said.append(capsys.readouterr().err)
    assert "PID-1" in said[0] and said[0] == said[1]


# --- row pins -----------------------------------------------------------------


def _column(**pins: dict[str, Any]) -> P.Flowsheet:
    """Build three tanks feeding one mixer, which stack in a column, with some pinned."""
    fs = P.Flowsheet("column")
    mixer = fs.add(P.Mixer("M", n_inlets=3))
    for i in range(3):
        tank = fs.add(P.Tank(f"T{i}"))
        fs.connect(tank.outlet, mixer.ports[f"in_{i + 1}"])
        if tank.name in pins:
            tank.pin(**pins[tank.name])
    fs.connect(mixer.outlet, fs.add(P.Product("P")).inlet)
    fs.route()
    return fs


def test_a_row_pin_drawn_lower_than_its_row_is_reported_and_the_rows_it_names_clear_it() -> None:
    fs = _column(T2={"row": 0})
    said = _said(fs, "pin-not-honored")
    assert said.startswith(
        "T2 was pinned row=0, the top of its column, and is drawn below T0 and T1."
    )
    assert said.endswith("call T0.pin(row=1) and T1.pin(row=2)")
    fs = _column(T2={"row": 0}, T0={"row": 1}, T1={"row": 2})
    assert "pin-not-honored" not in _codes(fs)
    tops = {u.name: u.frame.y for u in fs.units if u.frame is not None}
    assert tops["T2"] < min(tops["T0"], tops["T1"])


@pytest.mark.parametrize(
    "pins",
    [
        {},
        {"T0": {"row": 0}},
        {"T2": {"row": 2}},
        {"T2": {"row": 0}, "T0": {"row": 1}, "T1": {"row": 2}},
        {"T2": {"row": -1}, "T0": {"row": 3}, "T1": {"row": 0}},
    ],
)
def test_a_row_pin_the_drawing_keeps_is_not_reported(pins: dict[str, dict[str, Any]]) -> None:
    assert "pin-not-honored" not in _codes(_column(**pins))


# --- advice that clears its finding -------------------------------------------


def test_a_row_pin_with_one_unit_too_many_above_it_names_that_unit() -> None:
    said = _said(_column(T2={"row": 1}), "pin-not-honored")
    assert said.startswith("T2 was pinned row=1 and is drawn below T0 and T1.")
    assert said.endswith("call T1.pin(row=2)")
    assert "pin-not-honored" not in _codes(_column(T2={"row": 1}, T1={"row": 2}))


def _level(a: dict[str, Any], b: dict[str, Any]) -> P.Flowsheet:
    """Build two units of two columns that row order would draw with lines crossing."""
    fs = P.Flowsheet("level")
    first = fs.add(P.Block("A", inputs=[], outputs=["E", "E"])).pin(**a)
    second = fs.add(P.Block("B", inputs=["W"], outputs=["E"])).pin(**b)
    last = fs.add(P.Block("C", inputs=["W", "W"], outputs=[]))
    fs.connect(first.ports["out_1"], second.ports["in_1"])
    fs.connect(second.ports["out_1"], last.ports["in_1"])
    fs.connect(first.ports["out_2"], last.ports["in_2"])
    fs.route()
    return fs


def test_a_row_order_broken_across_columns_is_reported_with_both_ways_out() -> None:
    said = _said(_level({"row": 1}, {"row": 2}), "pin-not-honored")
    assert said == (
        "A was pinned row=1, above B's row=2, and is not drawn so. With no col=, row= orders "
        "units down the whole sheet. If the order of these two does not matter, give each its "
        "column: call A.pin(col=0) and B.pin(col=1). If it does, place both by coordinate "
        "instead: call A.pin(y=...), above B.pin(y=...)"
    )
    for a, b in [
        ({"row": 1, "col": 0}, {"row": 2, "col": 1}),
        ({"row": 1, "y": 50}, {"row": 2, "y": 250}),
    ]:
        fs = _level(a, b)
        assert "pin-not-honored" not in _codes(fs)
        for unit, pins in zip(fs.units, (a, b)):
            assert all(getattr(unit.frame, k) == v for k, v in pins.items())


def test_a_row_pin_under_a_unit_pinned_by_height_says_to_pin_its_height() -> None:
    fs = _column(T2={"row": 0}, T0={"y": 100})
    assert (
        "T0 is pinned by y, so place T2 by y too: call T2.pin(y=...), above T0 at y=100"
        in _said(fs, "pin-not-honored")
    )


def test_an_off_sheet_flag_clears_with_the_pin_it_names() -> None:
    fs = P.Flowsheet("off")
    tank = fs.add(P.Tank("T")).pin(x=200, y=0)
    flag = fs.add(P.Feed("F"))
    fs.connect(flag.outlet, tank.in_1)
    fs.route()
    assert flag.frame is not None
    flag.frame = P.Frame(**{**vars(flag.frame), "y": -30.0})
    said = _said(fs, "unit-off-sheet")
    assert "F.pin(port=None, y=...) with y= at least 0." in said
    flag.pin(port=None, y=0)
    fs.layout()
    fs.route()
    assert "unit-off-sheet" not in _codes(fs)


def test_an_unsettled_sheet_settles_with_the_lines_kept_where_they_are_drawn() -> None:
    fs = P.Flowsheet("unsettled")
    feed, product = fs.add(P.Feed("F")), fs.add(P.Product("P"))
    line = fs.connect(feed.outlet, product.inlet)
    fs.add_instrument("FT", 1, sensing=line)
    fs.route()
    fs.route_converged = False
    said = _said(fs, "route-not-settled")
    assert said.endswith("with line.via(line.route.waypoints), then call fs.route()")
    assert line.route is not None
    line.via(line.route.waypoints)
    fs.route()
    assert "route-not-settled" not in _codes(fs)


def test_a_crossing_names_both_lines_by_their_nozzles_signals_included() -> None:
    fs = P.Flowsheet("crossing")
    a, b = fs.add(P.Feed("A")).pin(x=60, y=200), fs.add(P.Product("B")).pin(x=500, y=200)
    fs.connect(a.outlet, b.inlet)
    pt = fs.add_instrument("PT", 1).pin(x=300, y=60)
    pic = fs.add_instrument("PIC", 1).pin(x=300, y=203)
    fs.connect(pt.sig_out, pic.sig_in)
    fs.route()
    fs.streams[1].via([(300, 140), (320, 140), (320, 203)])
    said = " ".join(i.message for i in fs.validate())
    assert "S1 (A.outlet to B.inlet)" in said
    assert "(PT-1.sig_out to PIC-1.sig_in)" in said


def test_a_line_crowding_itself_is_named_once() -> None:
    fs = P.Flowsheet("itself")
    a, b = fs.add(P.Feed("A")).pin(x=60, y=200), fs.add(P.Product("B")).pin(x=500, y=300)
    line = fs.connect(a.outlet, b.inlet)
    fs.route()
    line.via([(300, 240), (200, 240), (200, 244), (400, 244)])
    said = _said(fs, "lines-crowded")
    assert said.startswith("two runs of S1 (A.outlet to B.inlet) run parallel at y 240 and 244")
    assert said.endswith("Draw it with via() so that they run further apart")
