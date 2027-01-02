"""Check what route() keeps of the drawings it tries."""

from __future__ import annotations

import random
from contextlib import nullcontext
from typing import Any

import pytest

from pandid import Annotation, ControlValve, Feed, Flowsheet, Product, Pump, Valve, Vessel
from pandid.layout.control import _count_flaws, _shared, _shared_pairs
from pandid.routing import DefaultRouter

#: Attributes of the sheet the kept answers are found by.
_KEYED = {
    "_axial_taps",
    "_clear_fallback",
    "_clear_taps",
    "_free_faces",
    "_lanes",
    "_laying_out",
    "_priced",
    "_recheck",
    "_spots",
}
#: Attributes of the sheet route() and layout() leave alone.
_FIXED = {"_drawn_as", "_drawn_table", "_station_assemblies"}


def _sheet(loops: int = 2) -> Flowsheet:
    """Return a sheet, whose routing with two loops tries one drawing twice."""
    fs = Flowsheet("two loops")
    pump = fs.add(Pump("P-1"))
    vessel = fs.add(Vessel("V-1"))
    line = fs.connect(fs.add(Feed("F")).outlet, pump.suction)
    fs.connect(pump.discharge, vessel.inlet)
    fs.connect(vessel.outlet, fs.add(Product("Q")).inlet)
    for variable, number in (("F", 100), ("L", 101))[:loops]:
        valve = fs.add(ControlValve(f"FV-{number}"), on=line)
        fs.add_control_loop(variable, number, measuring=line, acting_on=valve, controller_face="N")
    return fs


def _forget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have route() and layout() keep nothing."""
    monkeypatch.setattr(Flowsheet, "_remembering", lambda *_args, **_kwargs: nullcontext())


def _drawings() -> list[str]:
    """Draw a sheet, and draw it again after each of several edits."""
    fs = _sheet(1)
    drawn = [fs.to_svg(diagram="p&id", check=False)]
    pump = next(u for u in fs.units if isinstance(u, Pump))
    assert pump.frame is not None

    def again() -> None:
        drawn.append(fs.to_svg(diagram="p&id", check=False) + str(fs.validate()))

    # Each edit changes what the router, the counted findings or the
    # counted tags read.
    pump.pin(port=None, y=pump.frame.y + 40)
    again()
    pump.name = "P-LONG-TAG"
    fs.add_annotation(Annotation("NOTE", ["a"], position=(pump.frame.x, pump.frame.y)))
    again()
    line = next(s for s in fs.streams if s.source.owner is pump)
    assert line.route is not None
    line.via(list(line.route.waypoints))
    fs.add(Valve("HV-900"), on=next(s for s in fs.streams if s.dest.owner.kind == "product"))
    again()
    return drawn


def test_an_edit_between_two_drawings_is_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    """An edited sheet is drawn as one that keeps nothing between passes."""
    drawn = _drawings()
    assert len(set(drawn)) == len(drawn)
    _forget(monkeypatch)
    assert _drawings() == drawn


def test_a_drawing_tried_twice_is_routed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fewer router passes draw the same sheet, and none is kept after."""
    passes: list[int] = []
    route = DefaultRouter.route

    def counted(self: DefaultRouter, fs: Flowsheet) -> None:
        passes[-1] += 1
        route(self, fs)

    monkeypatch.setattr(DefaultRouter, "route", counted)
    sheets = []
    for forget in (False, True):
        if forget:
            _forget(monkeypatch)
        passes.append(0)
        fs = _sheet()
        fs.route()
        assert fs._seen is None
        sheets.append([(s.name, s.route) for s in fs.streams])
    assert passes[0] < passes[1]
    assert sheets[0] == sheets[1]


def test_nothing_is_kept_once_route_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A route() that raises leaves nothing behind."""

    def broken(_self: DefaultRouter, _fs: Flowsheet) -> None:
        raise RuntimeError("no path")

    monkeypatch.setattr(DefaultRouter, "route", broken)
    fs = _sheet()
    with pytest.raises(RuntimeError, match="no path"):
        fs.route()
    assert fs._seen is None


def test_an_edit_during_route_forgets_what_was_kept() -> None:
    """An edit that makes the layout stale clears what route() kept."""
    fs = _sheet()
    fs.route()
    with fs._remembering():
        fs._run_router(DefaultRouter())
        assert fs._seen
        next(u for u in fs.units if isinstance(u, Pump)).width = 60
        assert not fs._seen


def test_the_kept_answers_are_found_by_all_they_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The router and the counts read no other switch route() changes."""
    fs = _sheet()
    fs.route()
    private = {name for name in vars(fs) if name.startswith("_")}
    read: set[str] = set()
    get = Flowsheet.__getattribute__

    def noted(self: Flowsheet, name: str) -> Any:
        read.add(name)
        return get(self, name)

    monkeypatch.setattr(Flowsheet, "__getattribute__", noted)
    DefaultRouter().route(fs)
    _count_flaws(fs, True)
    counted = []
    monkeypatch.setattr(fs, "_once", lambda _what, count: counted.append(count()) or counted[-1])
    read.clear()
    DefaultRouter().route(fs)
    fs._judged()
    monkeypatch.undo()
    assert len(counted) >= 2
    assert read & private <= _KEYED | _FIXED | {"_once"}


def test_shared_runs_are_counted_as_each_pair_is_judged() -> None:
    """The sweep over the tracks finds what comparing every pair does."""
    rng = random.Random(0)
    ends = (0.0, 0.5, 1.0, 1.5, 2.0, 3.7)
    found = 0
    for _ in range(500):
        runs = []
        for _ in range(8):
            a = (rng.choice(ends), rng.choice(ends))
            b = (rng.choice(ends), rng.choice(ends))
            runs.append((rng.randrange(4), a, rng.choice([b, (b[0], a[1]), (a[0], b[1] + 0.3)])))
        pairs = sum(
            _shared(a, b, c, d)
            for i, (k, a, b) in enumerate(runs)
            for m, c, d in runs[i + 1 :]
            if m != k
        )
        assert _shared_pairs(runs) == pairs
        found += pairs
    assert found
