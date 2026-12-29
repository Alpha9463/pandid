"""What validate() reports after a render, and that following a finding's advice clears it."""

from collections.abc import Callable
from typing import Any

import pytest

import pandid as P
from pandid.cli import EXIT_OK, main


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
    assert "Keep each line where it is drawn with line.via(line.route.waypoints)" in said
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
