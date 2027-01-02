"""Test the guide in pandid's module docstring, and "How layout works" in ``docs/api.md``."""

import itertools
import pathlib
import re
import textwrap

import pytest

import pandid
from pandid import Feed, Flowsheet, Mixer, Product, Pump, Splitter, Stream, Vessel
from pandid.cli import EXIT_OK, main

GUIDE = 'python -c "import pandid; print(pandid.__doc__)"'
API = pathlib.Path(__file__).resolve().parents[1] / "docs" / "api.md"


def _example(n: int = 1) -> str:
    """Return the code block that follows the guide's ``n``-th ``::`` marker."""
    parts = (pandid.__doc__ or "").split("::\n")
    assert len(parts) > n, f"the guide has no example block {n}"
    after = parts[n].splitlines()
    block = itertools.takewhile(lambda line: not line or line.startswith("    "), after)
    return textwrap.dedent("\n".join(block))


def _snippets() -> str:
    """Return the Python blocks of "How layout works" as one script."""
    section = API.read_text(encoding="utf-8").split("## How layout works\n")[1]
    return "\n".join(re.findall(r"```python\n(.*?)```", section.split("\n## ")[0], re.S))


def _run(code: str, namespace: dict[str, object]) -> Flowsheet:
    """Run a snippet and return its sheet."""
    exec(code, namespace)
    fs = namespace["fs"]
    assert isinstance(fs, Flowsheet)
    return fs


def _at(fs: Flowsheet) -> dict[str, tuple[float, float]]:
    """Return each unit's corner as drawn."""
    return {u.name: (u.frame.x, u.frame.y) for u in fs.units if u.frame}


def _moved(before: dict[str, tuple[float, float]], fs: Flowsheet) -> dict[str, tuple[float, float]]:
    """Return how far each unit that moved has moved."""
    now = _at(fs)
    steps = {n: (round(now[n][0] - x, 1), round(now[n][1] - y, 1)) for n, (x, y) in before.items()}
    return {n: step for n, step in steps.items() if step != (0, 0)}


def _pumps() -> tuple[Flowsheet, Pump, Pump, Stream]:
    """Build a duty and a spare pump, and return them with the feed's line."""
    fs = Flowsheet("Pumps")
    feed, split, join = fs.add(Feed("Feed")), fs.add(Splitter("SP")), fs.add(Mixer("MX"))
    line = fs.connect(feed.outlet, split.inlet)
    duty, spare = fs.add(Pump("P-1A")), fs.add(Pump("P-1B"))
    fs.connect(split.out_1, duty.suction)
    fs.connect(split.out_2, spare.suction)
    fs.connect(duty.discharge, join.in_1)
    fs.connect(spare.discharge, join.in_2)
    fs.connect(join.outlet, fs.add(Product("Product")).inlet)
    return fs, duty, spare, line


def test_the_guide_example_draws_a_clean_sheet(tmp_path, monkeypatch):
    """Check the guide's example is clean, and its hold moves the pump with its balloon."""
    monkeypatch.chdir(tmp_path)
    namespace: dict[str, object] = {}
    fs = _run(_example(), namespace)
    assert (tmp_path / "cooler.svg").is_file()
    assert fs.validate() == []
    before = _at(fs)
    equipment = {u.name for u in fs.units if u.frame and u.frame.col is not None}
    _run(_example(2), namespace)
    fs.render("moved.svg", diagram="p&id")
    moved = _moved(before, fs)
    assert moved["P-101"] == moved["PI-102"] == (40, 0)
    assert moved.keys() <= {"P-101", "PI-102", "FT-101", "FIC-101"}
    assert fs.validate() == []
    pump = next(u for u in fs.units if u.name == "P-101")
    pump.pin(port=None, y=before["P-101"][1] + 60)
    fs.route()
    assert {n for n in _moved(before, fs) if n in equipment} == {"P-101"}


def test_the_layout_snippet_moves_only_the_unit_it_names(tmp_path, monkeypatch):
    """Check the API reference's hold moves the spare pump and its valve, and is clean."""
    monkeypatch.chdir(tmp_path)
    code = _snippets()
    build, _ = code.split("for unit in fs.units:")
    before = _at(_run(build, {}))
    fs = _run(code, {})
    moved = _moved(before, fs)
    assert moved["P-101B"] == (0, 40)
    assert moved["HV-101"][1] == 40
    assert moved.keys() == {"P-101B", "HV-101"}
    assert fs.validate() == []


def test_units_stand_in_columns_and_follow_the_nozzles_they_join():
    """Check parallel pumps share a column after the splitter, ``out_1`` above."""
    fs, duty, spare, _ = _pumps()
    fs.route()
    cols = {u.name: u.frame.col for u in fs.units if u.frame}
    assert cols == {"Feed": 0, "SP": 1, "P-1A": 2, "P-1B": 2, "MX": 3, "Product": 4}
    assert duty.frame and spare.frame and duty.frame.y < spare.frame.y


@pytest.mark.parametrize("axis, by, slides", [("y", 0, False), ("x", 0, False), ("x", 40, True)])
def test_what_a_lone_coordinate_pin_moves(axis, by, slides):
    """Check a pin where a unit is drawn moves nothing, and an ``x`` slides the sheet."""
    drawn, unit, _, _ = _pumps()
    drawn.route()
    before = _at(drawn)
    assert unit.frame
    at = {axis: getattr(unit.frame, axis) + by}
    fs, duty, _, _ = _pumps()
    duty.pin(**at)
    fs.route()
    assert _moved(before, fs) == (dict.fromkeys(before, (40, 0)) if slides else {})


def test_a_second_x_pin_ends_the_slide():
    """Check a unit pinned by ``x`` stays where another unit's ``x`` pin moves that unit."""
    fs, duty, _, line = _pumps()
    fs.route()
    feed = line.source.owner
    assert feed.frame and duty.frame
    at = feed.frame.x
    feed.pin(port=None, x=at)
    duty.pin(x=duty.frame.x + 40)
    fs.route()
    assert feed.frame.x == at


def test_rows_order_the_units_pinned_by_row():
    """Check two pumps pinned by column and row swap places."""
    fs, duty, spare, _ = _pumps()
    spare.pin(col=2, row=0)
    duty.pin(col=2, row=1)
    fs.route()
    assert duty.frame and spare.frame and spare.frame.y < duty.frame.y


def test_rows_with_no_column_order_the_whole_sheet():
    """Check ``row=`` alone puts the mixer above a pump in another column."""
    fs, duty, _, _ = _pumps()
    next(u for u in fs.units if u.name == "MX").pin(row=0)
    duty.pin(row=1)
    fs.route()
    assert _at(fs)["MX"][1] < _at(fs)["P-1A"][1]


def _hold(fs: Flowsheet) -> dict[str, tuple[float, float]]:
    """Draw a sheet, pin its equipment where it is drawn, and return the corners."""
    fs.route()
    for unit in fs.units:
        assert unit.frame
        if unit.frame.col is not None:
            unit.pin(port=None, x=unit.frame.x, y=unit.frame.y)
    return _at(fs)


def test_a_held_sheet_keeps_its_units_when_one_is_added():
    """Check a vessel, its line and a balloon added to a held sheet move nothing."""
    fs, duty, _, _ = _pumps()
    before = _hold(fs)
    vessel = fs.add(Vessel("V-1"))
    fs.connect(fs.add(Feed("Make-up")).outlet, vessel.inlet)
    fs.add_instrument("PI", 101, sensing=duty)
    fs.route()
    assert _moved(before, fs) == {}


def test_a_balloon_moves_by_face_on_a_held_sheet():
    """Check ``attach()`` moves a balloon after the hold, and ``row=`` moves nothing."""
    fs, duty, spare, _ = _pumps()
    gauge = fs.add_instrument("PI", 101, sensing=duty, face="N")
    before = _hold(fs)
    spare.pin(row=0)
    duty.pin(row=1)
    fs.route()
    assert _moved(before, fs) == {}
    gauge.attach(duty, face="S")
    fs.route()
    assert _moved(before, fs).keys() == {"PI-101"}
    assert _at(fs)["PI-101"][1] > _at(fs)["P-1A"][1]


def test_the_attach_advice_keeps_what_a_balloon_is():
    """Check a balloon moved by the guide's ``attach()`` call keeps its relation and offset."""
    fs, duty, _, _ = _pumps()
    note = fs.add_instrument("PI", 101, near=duty, face="N", offset=70)
    _hold(fs)
    above = _at(fs)["PI-101"][1]
    note.attach(duty, face="S", offset=70, relation="near")
    fs.route()
    assert (note.relation, note.offset) == ("near", 70)
    assert _at(fs)["PI-101"][1] > above
    note.attach(duty, face="S")
    assert (note.relation, note.offset) == ("sensing", 45)


def test_via_points_stay_when_the_unit_moves():
    """Check ``via()`` on a held sheet moves no unit, and keeps its points when one moves."""
    fs, _, _, line = _pumps()
    before = _hold(fs)
    assert line.route
    points = list(line.route.waypoints)
    line.via(points)
    fs.route()
    assert _moved(before, fs) == {}
    split = line.dest.owner
    split.pin(y=before["SP"][1] + 40)
    fs.route()
    assert _moved(before, fs) == {"SP": (0, 40)}
    assert line.route.waypoints == points


@pytest.mark.parametrize("marked, first", [(None, "MX"), ("recycle", "MX"), ("forward", "V-2")])
def test_a_marked_recycle_sets_where_the_sheet_starts(marked, first):
    """Check the marked line of a loop is the one drawn running back."""
    fs = Flowsheet("Recycle")
    mixer, one, two = fs.add(Mixer("MX")), fs.add(Vessel("V-1")), fs.add(Splitter("V-2"))
    fs.connect(fs.add(Feed("Feed")).outlet, mixer.in_1)
    fs.connect(mixer.outlet, one.inlet)
    fs.connect(one.outlet, two.inlet, draw_as_recycle=marked == "forward")
    fs.connect(two.out_1, fs.add(Product("Product")).inlet)
    fs.connect(two.out_2, mixer.in_2, draw_as_recycle=marked == "recycle")
    fs.layout()
    drawn = _at(fs)
    assert min(("MX", "V-1", "V-2"), key=lambda name: drawn[name][0]) == first


def test_a_wide_sheet_folds_into_bands():
    """Check a long train of vessels is drawn in two bands."""
    fs = Flowsheet("Train")
    end = fs.add(Feed("Feed")).outlet
    for n in range(22):
        vessel = fs.add(Vessel(f"V-{n}"))
        fs.connect(end, vessel.inlet)
        end = vessel.outlet
    fs.layout()
    assert len({y for name, (_, y) in _at(fs).items() if name.startswith("V-")}) == 2


def test_cli_help_names_the_guide(capsys):
    """Check that ``pandid --help`` names the command that prints the guide."""
    assert main(["--help"]) == EXIT_OK
    assert GUIDE in " ".join(capsys.readouterr().out.split())
