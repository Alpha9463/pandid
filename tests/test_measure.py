"""Check what scripts/measure.py counts, and how it compares two runs."""

import copy
import json
from typing import Any

import pytest

from pandid import Feed, Flowsheet, Product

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
        ({"one": {"error": "ValueError('no')"}}, 1, "WORSE", "raises ValueError('no')"),
        ({"one": None}, 0, "MISSING", "only in the first run"),
        ({"three": _row()}, 0, "ADDED", "only in this run"),
        ({"three": {"error": "ValueError('no')"}}, 1, "WORSE", "raises ValueError('no')"),
    ],
    ids="worse traded new-flaw better moved longer raised missing added added-raised".split(),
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
