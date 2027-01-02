"""Check what route() keeps of the drawings it tries."""

from __future__ import annotations

import copy
import functools
import random
from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any

import pytest

from pandid import (
    Annotation,
    ControlValve,
    Feed,
    Flowsheet,
    Instrument,
    Product,
    Pump,
    Splitter,
    Valve,
    Vessel,
)
from pandid.geometry import Pin
from pandid.layout.control import _count_flaws, _shared, _shared_pairs, _taps_off
from pandid.routing import DefaultRouter

#: Switches of the sheet the kept counts are found by.
_COUNT_SWITCHES = ("_axial_taps", "_clear_taps", "_free_faces")
#: Switches only the kept routes are found by.
_ROUTER_SWITCHES = ("_clear_fallback", "_lanes", "_laying_out", "_priced", "_recheck")
#: Attributes of the sheet route() and layout() leave alone, and the store.
_FIXED = {"_drawn_as", "_drawn_table", "_station_assemblies", "_seen"}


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


def test_the_router_and_the_counts_read_no_other_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each reads only the switches its kept answers are found by."""
    fs = _sheet()
    fs.route()
    private = {name for name in vars(fs) if name.startswith("_")}
    read: set[str] = set()
    get = Flowsheet.__getattribute__

    def noted(self: Flowsheet, name: str) -> Any:
        read.add(name)
        return get(self, name)

    monkeypatch.setattr(Flowsheet, "__getattribute__", noted)
    fs._judged()
    _count_flaws(fs, True)
    counted = read & private
    read.clear()
    DefaultRouter().route(fs)
    routed = read & private
    monkeypatch.undo()
    counts = {*_COUNT_SWITCHES, "_spots"} | _FIXED
    assert counted <= counts
    assert routed <= counts | {*_ROUTER_SWITCHES}


@functools.cache
def _keyed_sheet() -> Flowsheet:
    """Return a routed sheet with a header, a via() line and a balloon off
    the level and the upright of its tap."""
    fs = Flowsheet("keyed")
    vessel = fs.add(Vessel("V-1"))
    header = fs.add(Splitter("S", n_outlets=2))
    line = fs.connect(fs.add(Feed("F")).outlet, vessel.inlet)
    fs.connect(vessel.outlet, header.inlet)
    fs.connect(header.out_1, fs.add(Product("Q")).inlet)
    fs.connect(header.out_2, fs.add(Product("R")).inlet)
    fs.add_instrument("PI", 1, sensing=line)
    fs.route()
    balloon, hand = _balloon(fs).frame, fs.streams[1]
    assert balloon is not None and hand.route is not None
    balloon.x += 40
    hand.via(list(hand.route.waypoints))
    return fs


def _balloon(fs: Flowsheet) -> Instrument:
    """Return the sheet's balloon."""
    return next(u for u in fs.units if isinstance(u, Instrument))


def _move_frame(fs: Flowsheet) -> None:
    frame = fs.units[0].frame
    assert frame is not None
    frame.x += 1


def _turn_face(fs: Flowsheet) -> None:
    frame = fs.units[0].frame
    assert frame is not None
    frame.port_faces["inlet"] = "N"


def _move_tap(fs: Flowsheet) -> None:
    balloon = _balloon(fs)
    assert balloon.tap is not None
    balloon.tap = (balloon.tap[0] + 1, balloon.tap[1])


def _set_header(name: str, value: object) -> Callable[[Flowsheet], None]:
    return lambda fs: setattr(next(u for u in fs.units if isinstance(u, Splitter)), name, value)


def _shift(index: int) -> Callable[[Flowsheet], None]:
    """Return a change that moves a line."""

    def change(fs: Flowsheet) -> None:
        route = fs.streams[index].route
        assert route is not None and route.manual == (index == 1)
        route.waypoints = [(x, y + 1) for x, y in route.waypoints]

    return change


def _upend_tapped_line(fs: Flowsheet) -> None:
    """Put the middle of the automatic line the balloon taps on an upright leg."""
    route = fs.streams[0].route
    assert route is not None and not route.manual
    x, y = route.waypoints[0]
    route.waypoints[1:1] = [(x, y + 900), (x, y)]


def _flip(name: str) -> Callable[[Flowsheet], None]:
    return lambda fs: setattr(fs, name, not getattr(fs, name))


#: Changes that the kept routes and the kept counts must both see.
_SEEN_BY_BOTH: dict[str, Callable[[Flowsheet], None]] = {
    "frame": _move_frame,
    "nozzle face": _turn_face,
    "tap": _move_tap,
    "pin": lambda fs: fs.units[0].__dict__.update(_pin=Pin(y=1.0)),
    "pinned nozzle": lambda fs: fs.units[0].__dict__.update(_pin_ports={"y": "inlet"}),
    "stock face": _set_header("_stock_face", True),
    "nozzle pitch": _set_header("_fit_pitch", 99.0),
    "recycle": lambda fs: setattr(fs.streams[0], "_is_recycle", True),
    "via() route": _shift(1),
    "moved taps": lambda fs: setattr(fs, "_spots", {1: ()}),
    "route_converged": _flip("route_converged"),
    "unplaced": lambda fs: fs.unplaced_instruments.append(_balloon(fs)),
    **{name: _flip(name) for name in _COUNT_SWITCHES},
}
_SEEN_BY_ROUTER = {
    **_SEEN_BY_BOTH,
    "tap line": _upend_tapped_line,
    **{name: _flip(name) for name in _ROUTER_SWITCHES},
}
_SEEN_BY_COUNTS = {**_SEEN_BY_BOTH, "automatic route": _shift(2)}


def _kept_routes(fs: Flowsheet) -> int:
    """Return how many router results the sheet keeps."""
    return sum(key[0] == "route" for key in fs._seen or ())


@pytest.mark.parametrize("change", _SEEN_BY_ROUTER.values(), ids=_SEEN_BY_ROUTER)
def test_kept_routes_are_not_used_after_a_change(change: Callable[[Flowsheet], None]) -> None:
    """Each thing the router reads is part of what its routes are found by."""
    fs = copy.deepcopy(_keyed_sheet())
    with fs._remembering():
        fs._run_router(DefaultRouter())
        fs._run_router(DefaultRouter())
        assert _kept_routes(fs) == 1
        change(fs)
        fs._run_router(DefaultRouter())
        assert _kept_routes(fs) == 2


@pytest.mark.parametrize("change", _SEEN_BY_COUNTS.values(), ids=_SEEN_BY_COUNTS)
def test_kept_counts_are_not_used_after_a_change(change: Callable[[Flowsheet], None]) -> None:
    """Each thing the counts read is part of what they are found by."""
    fs = copy.deepcopy(_keyed_sheet())
    counted: list[int] = []

    def count() -> Counter[str]:
        counted.append(1)
        return Counter()

    with fs._remembering():
        fs._once("flaws", count)["changed by the caller"] += 1
        assert not fs._once("flaws", count)
        assert len(counted) == 1
        change(fs)
        fs._once("flaws", count)
        assert len(counted) == 2


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("set_by_router", [False, True])
def test_kept_routes_come_back_whole(
    before: bool, set_by_router: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each time, the routes come back as drawn, with what the router set."""
    route = DefaultRouter.route

    def routed(self: DefaultRouter, fs: Flowsheet) -> None:
        route(self, fs)
        fs._undercharged = set_by_router
        fs._relaned = fs._relaned or set_by_router

    monkeypatch.setattr(DefaultRouter, "route", routed)
    fs = copy.deepcopy(_keyed_sheet())
    drawn = []
    with fs._remembering():
        for _ in range(3):
            fs._undercharged, fs._relaned = not set_by_router, before
            fs._run_router(DefaultRouter())
            assert fs._undercharged is set_by_router
            assert fs._relaned is (before or set_by_router)
            drawn.append(copy.deepcopy([s.route for s in fs.streams]))
            last = fs.streams[-1].route
            assert last is not None and not last.manual
            last.waypoints.reverse()
        assert _kept_routes(fs) == 1
    assert drawn[0] == drawn[1] == drawn[2]


def test_more_line_under_a_tag_alone_refuses_a_redraw() -> None:
    """A redraw that grows only the count under tags is put back."""
    fs = copy.deepcopy(_keyed_sheet())
    unit, router = fs.units[0], DefaultRouter()
    before, off = fs._judged(), _taps_off(fs)
    assert fs._keep_redrawn(router, [unit], before, off, fs._geometry(), False)
    before["tag-on-line"] -= 1
    assert not fs._keep_redrawn(router, [unit], before, off, fs._geometry(), False)
    assert fs._keep_redrawn(router, [unit], before, off, fs._geometry(), False, tags=False)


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
