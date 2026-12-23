"""Check what scripts/measure.py counts, and how it compares two runs."""

import copy
import json
from typing import Any

import pytest

from pandid import Feed, Flowsheet, Product, Vessel
from pandid.geometry import Route
from pandid.render.svg import tap_lines, tap_route
from pandid.units import Instrument

from _render_cases import _script

measure = _script("measure")


def _row(drawing: str = "a", **flaws: int) -> dict[str, Any]:
    """Return one sheet's measures."""
    sizes = {"excess_bends": 0, "length": 900, "width": 400, "height": 300, "seconds": 0.1}
    return {"flaws": flaws, **sizes, "drawing": drawing}


BASE = {"one": _row(crossings=2, bends=5), "two": _row(bends=3)}


@pytest.mark.parametrize(
    ("change", "code", "heading", "told"),
    [
        ({"one": _row("b", crossings=3, bends=5)}, 1, "WORSE", "crossings 2 -> 3"),
        ({"one": _row("b", crossings=1, bends=6)}, 1, "WORSE", "bends 5 -> 6, crossings 2 -> 1"),
        ({"two": _row("b", bends=3, jogs=1)}, 1, "WORSE", "jogs 0 -> 1"),
        ({"one": _row("b", crossings=2)}, 0, "BETTER", "bends 5 -> 0"),
        ({"one": _row("b", crossings=2, bends=5)}, 0, "MOVED", "same measures"),
        (
            {"one": _row("b", crossings=2, bends=5) | {"length": 950}},
            0,
            "MOVED",
            "length 900 -> 950",
        ),
        (
            {"one": _row("b", crossings=2, bends=5) | {"length": 990, "width": 440, "height": 330}},
            0,
            "MOVED",
            "height 300 -> 330",
        ),
        *(
            (
                {"one": _row("b", crossings=1, bends=5) | {size: big}},
                1,
                "WORSE",
                f"crossings 2 -> 1; {size} {_row()[size]} -> {big}; grew over 10%: {size}\n",
            )
            for size, big in (("length", 991), ("width", 441), ("height", 331))
        ),
        ({"one": {"error": "ValueError('no')"}}, 1, "WORSE", "raises ValueError('no')"),
        ({"one": None}, 1, "WORSE", "missing from this run"),
        ({"three": _row(jogs=2)}, 0, "ADDED", "jogs 0 -> 2"),
        ({"three": {"error": "ValueError('no')"}}, 1, "WORSE", "raises ValueError('no')"),
    ],
    ids="worse traded new-flaw better moved longer at-10% longer-11% wider-11% taller-11% raised missing added added-raised".split(),
)
def test_a_changed_sheet_is_listed_and_only_a_worse_one_fails(
    tmp_path, monkeypatch, capsys, change, code, heading, told
):
    """List the changed sheet under its one heading and exit 1 only if it is worse."""
    rows = {k: v for k, v in (copy.deepcopy(BASE) | change).items() if v is not None}
    out = _compared(BASE, rows, tmp_path, monkeypatch, capsys, code)

    (name,) = change
    listed = out.split("TOTALS")[0]
    assert f"{heading} (1)\n  {name}: {told}" in listed
    assert listed.count("(1)") == 1
    assert "No change" not in out


def test_a_sheet_that_stops_raising_is_better(tmp_path, monkeypatch, capsys):
    """List a sheet only the first run could not draw as better, and leave it out of the totals."""
    raised = BASE | {"one": {"error": "ValueError('no')"}}
    out = _compared(raised, BASE, tmp_path, monkeypatch, capsys, 0)
    assert "BETTER (1)\n  one: no longer raises ValueError('no')" in out
    assert "over the 1 sheets" in out and "bends: 3\n" in out


def test_a_sheet_that_raises_the_same_error_in_both_runs_does_not_fail(
    tmp_path, monkeypatch, capsys
):
    """List it apart from the worse sheets, unless the error is a new one."""
    old = BASE | {"one": {"error": "ValueError('no')"}}
    out = _compared(old, old, tmp_path, monkeypatch, capsys, 0)
    assert "STILL RAISES (1)\n  one: raises ValueError('no')" in out
    assert "No change" in out and "WORSE" not in out

    new = BASE | {"one": {"error": "KeyError('x')"}}
    assert "WORSE (1)\n  one: raises KeyError" in _compared(
        old, new, tmp_path, monkeypatch, capsys, 1
    )


@pytest.mark.parametrize("text", [None, "{", "[]", "{}", '{"sheets": {}}', "row"])
def test_a_base_that_holds_no_run_is_refused(tmp_path, monkeypatch, capsys, text):
    """Exit 2 with a plain message, and draw nothing."""
    path = tmp_path / "base.json"
    if text is not None:
        path.write_text(json.dumps(_run({"one": {"flaws": {}}})) if text == "row" else text)
    _refused(["--against", str(path)], f"cannot compare with {path}", monkeypatch, capsys)


def test_another_checkouts_package_is_refused(tmp_path, monkeypatch, capsys):
    """Exit 2 where the imported pandid is not in the script's own checkout."""
    monkeypatch.setattr(measure.gallery, "ROOT", tmp_path)
    _refused(["-o", str(tmp_path / "x.json")], "not this checkout", monkeypatch, capsys)


def _refused(argv: list[str], message: str, monkeypatch, capsys) -> None:
    """Check that the command exits 2 with ``message`` before it draws a sheet."""
    monkeypatch.setattr(measure, "run", lambda folder: pytest.fail("drew the sheets"))
    with pytest.raises(SystemExit) as stopped:
        measure.main(argv)
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err


def test_two_runs_that_differ_only_in_time_say_nothing_changed(tmp_path, monkeypatch, capsys):
    """Say plainly that no sheet changed, and total the counts."""
    slower = {name: row | {"seconds": 9.0} for name, row in BASE.items()}
    out = _compared(BASE, slower, tmp_path, monkeypatch, capsys, 0)
    assert "No change on any of 2 sheets." in out
    assert "bends: 8\n" in out and "seconds: 0 -> 18" in out


def _run(rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Return a whole run holding ``rows``."""
    return {"commit": "abc", "pandid": "there", "sheets": rows}


def _compared(old, new, tmp_path, monkeypatch, capsys, code: int) -> str:
    """Save ``old``, run the comparison with ``new``, and return what it prints."""
    path = tmp_path / "base.json"
    path.write_text(json.dumps(_run(old)))
    monkeypatch.setattr(measure, "run", lambda folder: _run(new))
    assert measure.main(["--against", str(path)]) == code
    return capsys.readouterr().out


def _crossed() -> Flowsheet:
    """Return a 410 line with a 10 jog, crossing a 740 line with two bends."""
    fs = Flowsheet("crossed")
    a = fs.add(Feed("A")).pin(port="outlet", x=200, y=200)
    b = fs.add(Product("B")).pin(port="inlet", x=600, y=210)
    c = fs.add(Feed("C")).pin(port="outlet", x=200, y=60)
    d = fs.add(Product("D")).pin(port="inlet", x=600, y=400)
    fs.connect(a.outlet, b.inlet).via([(300, 200), (300, 210)])
    fs.connect(c.outlet, d.inlet).via([(450, 60), (450, 400)])
    return fs


def test_a_drawn_sheet_is_counted():
    """Count the crossing, bends and jog of lines drawn through stated points."""
    fs = _crossed()
    row, svg = measure.measure(fs, {"diagram": "p&id"})
    assert row["flaws"] == {
        "bends": 4,
        "crossings": 1,
        "jogs": 1,
        "run-off-elevation": 1,
    }
    assert row["length"] == 410 + 740
    assert "<svg" in svg


def _tapped() -> Flowsheet:
    """Return the crossed lines with a balloon on the lower, its tap across the upper."""
    fs = _crossed()
    fs.add_instrument("PI", 1, sensing=fs.streams[0], at=0.1, offset=170)
    return fs


def _balloon(fs: Flowsheet) -> Instrument:
    """Return the sheet's balloon."""
    (balloon,) = (u for u in fs.units if isinstance(u, Instrument))
    return balloon


def _off_line(fs: Flowsheet) -> None:
    """Move the balloon's tap off its line."""
    balloon = _balloon(fs)
    assert balloon.tap is not None
    balloon.tap = (balloon.tap[0], balloon.tap[1] + 5)


def _along_signal(fs: Flowsheet) -> None:
    """Draw a signal over the balloon's tap line."""
    ((balloon, tap, centre),) = tap_lines(fs)
    route = tap_route(balloon, tap, centre)
    fs.streams[-1].kind = "electric"
    fs.streams[-1].route = Route([route[0], route[-1]])


def _detached(fs: Flowsheet) -> None:
    """Start an automatic route away from its nozzle."""
    fs.streams[0].route = Route([(230, 230), (600, 210)])


def _off_sheet(fs: Flowsheet) -> None:
    """Draw the balloon past the sheet's left edge."""
    frame = _balloon(fs).frame
    assert frame is not None
    frame.x = -30


@pytest.mark.parametrize(
    ("damage", "flaw"),
    [
        (_off_line, "tap-off-line"),
        (_along_signal, "tap-along-signal"),
        (_detached, "detached-endpoint"),
        (_off_sheet, "unit-off-sheet"),
    ],
)
def test_a_damaged_drawing_counts_its_flaw(monkeypatch, damage, flaw):
    """Count one more of the flaw a drawing is given after it is routed."""
    before = measure.measure(_tapped(), {"diagram": "p&id"})[0]["flaws"]
    fs = _tapped()
    route = fs.route
    monkeypatch.setattr(fs, "route", lambda: (route(), damage(fs)))
    after = measure.measure(fs, {"diagram": "p&id"})[0]["flaws"]
    assert flaw not in before
    assert after[flaw] == 1


def test_a_tap_line_across_a_pipe_is_counted():
    """Count the tap apart from the crossing of the two pipes."""
    flaws = measure.measure(_tapped(), {"diagram": "p&id"})[0]["flaws"]
    assert flaws["tap-crossings"] == 1
    assert flaws["crossings"] == 1


def test_a_line_under_a_tag_is_counted_without_the_tag_halos(monkeypatch):
    """Count the drawn line a tag covers even where the engine's halos are gone."""
    monkeypatch.setattr("pandid.layout.control._halos", lambda fs: [])
    fs = _crossed()
    fs.add(Vessel("V-101", label_pos="top")).pin(x=410, y=260)
    flaws = measure.measure(fs, {"diagram": "p&id"})[0]["flaws"]
    assert flaws["tag-on-line"] == 1
    assert "line-through-tag" not in flaws


def test_a_line_number_over_a_line_is_counted():
    """Count a finding only a render makes: a circled number wider than its run."""
    fs = Flowsheet("lettered")
    fs.stream_labels.enclosure = "circle"
    a = fs.add(Feed("A")).pin(port="outlet", x=200, y=200)
    b = fs.add(Product("B")).pin(port="inlet", x=260, y=200)
    c = fs.add(Feed("C")).pin(port="outlet", x=100, y=140)
    d = fs.add(Product("D")).pin(port="inlet", x=400, y=300)
    fs.connect(a.outlet, b.inlet, name="LONG-NUMBER")
    fs.connect(c.outlet, d.inlet).via([(230, 140), (230, 300)])
    assert measure.measure(fs, {})[0]["flaws"]["label-over-line"] == 1


def test_a_stripped_sheet_keeps_only_the_turn_of_a_pin():
    """Drop every position and stated point, keep a unit's mirroring, and say if any went."""
    fs = _crossed()
    fs.units[0].pin(mirrored="x")
    assert measure.strip(fs)
    assert [(u["pin"]) for u in fs.to_dict()["units"]] == [{"mirrored": "x"}, {}, {}, {}]
    assert [s.route for s in fs.streams] == [None, None]
    assert not measure.strip(fs)


def test_a_sheet_that_raises_is_recorded(tmp_path, monkeypatch):
    """Record the error of a sheet that cannot be built or drawn, beside the rest of its group."""

    def built() -> dict[str, tuple[Flowsheet, dict[str, Any]]]:
        """Return a sheet with an unknown render option beside a good one."""
        return {"bad/x": (_crossed(), {"diagram": "no"}), "good/x": (_crossed(), {})}

    def broken():
        """Raise as an example that draws nothing does."""
        raise SystemExit("drew no sheet")

    monkeypatch.setattr(measure, "groups", lambda: {"built": built, "broken": broken})
    rows = measure.measure_group(tmp_path, "built")
    assert "ValueError" in rows["bad/x"]["error"] and "flaws" in rows["good/x"]
    assert [path.name for path in tmp_path.iterdir()] == ["good-x.svg"]
    assert "drew no sheet" in measure.measure_group(tmp_path, "broken")["broken"]["error"]
