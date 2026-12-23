"""Check which streams cycle breaking marks, and that it does not recurse per unit."""

from __future__ import annotations

import inspect
import random
import sys
from collections.abc import Iterable

import pytest

from pandid import Flowsheet, units as U
from pandid.layout.stages import process_streams, process_units
from pandid.layout.cycles import break_cycles
from pandid.streams import Stream
from pandid.units import Unit


def _build_chain(n: int) -> Flowsheet:
    fs = Flowsheet("chain")
    prev_port = fs.add(U.Feed("F")).outlet
    for i in range(n):
        u = fs.add(U.Pump(f"P-{i}"))
        fs.connect(prev_port, u.suction)
        prev_port = u.discharge
    fs.connect(prev_port, fs.add(U.Product("OUT")).inlet)
    return fs


#: Units in each long chain; more than ``HEADROOM``, so a walk that recurses
#: once per unit overflows.
CHAIN = 200

#: Stack frames ``layout()`` is given beyond its caller's; it needs 15.
HEADROOM = 50


def _layout_with_little_stack(fs: Flowsheet) -> None:
    """Lay a sheet out with the recursion limit ``HEADROOM`` above the caller's depth."""
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(inspect.stack(0)) + HEADROOM)
    try:
        fs.layout()
    finally:
        sys.setrecursionlimit(limit)


def test_long_chain_lays_out_without_recursion_error():
    """Lay out a chain longer than the stack allows without recursing per unit."""
    fs = _build_chain(CHAIN)
    _layout_with_little_stack(fs)
    recycles = [s for s in fs.streams if s.is_recycle]
    assert recycles == []  # a plain chain closes no loop


def test_long_chain_with_a_recycle_still_marks_it():
    """Check that the walk marks the one back edge on a long chain."""
    fs2 = Flowsheet("chain-with-recycle")
    feed = fs2.add(U.Feed("F"))
    head = fs2.add(U.Mixer("M", n_inlets=2))
    fs2.connect(feed.outlet, head.in_1)
    prev_port = head.outlet
    tap = None
    for i in range(CHAIN):
        if i == CHAIN // 2:
            u = fs2.add(U.Splitter(f"SP-{i}", n_outlets=2))
            fs2.connect(prev_port, u.inlet)
            tap = u.out_2
            prev_port = u.out_1
        else:
            u = fs2.add(U.Pump(f"P-{i}"))
            fs2.connect(prev_port, u.suction)
            prev_port = u.discharge
    fs2.connect(prev_port, fs2.add(U.Product("OUT")).inlet)
    assert tap is not None
    fs2.connect(tap, head.in_2)  # recycle, back to the mixer's second inlet

    _layout_with_little_stack(fs2)
    recycles = [s for s in fs2.streams if s.is_recycle]
    assert len(recycles) == 1
    assert recycles[0].dest.owner is head


# Property test: the iterative walk marks the same edges the original
# recursive one did, over many generated topologies.


def _reference_recursive_marks(fs: Flowsheet) -> set[int]:
    """Return the ids of the streams a recursive depth-first walk marks as back edges."""
    units = process_units(fs)
    marks: set[int] = set()

    adj: dict[Unit, list[Stream]] = {u: [] for u in units}
    in_degree: dict[Unit, int] = {u: 0 for u in units}
    for s in process_streams(fs):
        assert s.source.owner is not None
        assert s.dest.owner is not None
        adj[s.source.owner].append(s)
        in_degree[s.dest.owner] += 1

    for u in units:
        adj[u].sort(key=lambda s: s.draw_as_recycle)

    visited: set[Unit] = set()
    stack: set[Unit] = set()

    def dfs(u: Unit) -> None:
        visited.add(u)
        stack.add(u)
        for s in adj[u]:
            v = s.dest.owner
            assert v is not None
            if v in stack:
                marks.add(id(s))
            elif v not in visited:
                dfs(v)
        stack.remove(u)

    feeds = [u for u in units if in_degree[u] == 0]
    if not feeds:
        highest = max(units, key=lambda x: len(adj[x]))
        feeds = [highest]
    for f in feeds:
        if f not in visited:
            dfs(f)
    for u in units:
        if u not in visited:
            dfs(u)
    return marks


def _random_flowsheet(rng: random.Random, n_nodes: int, declared: float) -> Flowsheet:
    """Return a random flowsheet, with a share of its streams declared recycles."""
    fs = Flowsheet("prop")
    out_slots = []
    in_slots = []
    for i in range(n_nodes):
        roll = rng.random()
        if roll < 0.12:
            u = fs.add(U.Feed(f"F{i}"))
            out_slots.append(u.outlet)
        elif roll < 0.24:
            u = fs.add(U.Product(f"D{i}"))
            in_slots.append(u.inlet)
        elif roll < 0.55:
            u = fs.add(U.Pump(f"P{i}"))
            in_slots.append(u.suction)
            out_slots.append(u.discharge)
        elif roll < 0.77:
            k = rng.randint(2, 4)
            u = fs.add(U.Mixer(f"M{i}", n_inlets=k))
            in_slots.extend(u.inlets)
            out_slots.append(u.outlet)
        else:
            k = rng.randint(2, 4)
            u = fs.add(U.Splitter(f"S{i}", n_outlets=k))
            in_slots.append(u.inlet)
            out_slots.extend(u.outlets)

    rng.shuffle(out_slots)
    rng.shuffle(in_slots)
    for src, dst in zip(out_slots, in_slots):
        fs.connect(src, dst, draw_as_recycle=rng.random() < declared)
    return fs


def test_iterative_marking_matches_recursive_reference_over_random_topologies():
    seeds = range(50)
    for seed in seeds:
        rng = random.Random(seed)
        n_nodes = rng.randint(3, 40)
        fs_old = _random_flowsheet(random.Random(seed), n_nodes, 0)
        fs_new = _random_flowsheet(random.Random(seed), n_nodes, 0)
        # Same seed, same construction order -> the two flowsheets have
        # the same units and streams in the same order.
        assert len(fs_old.streams) == len(fs_new.streams)

        old_marks = _reference_recursive_marks(fs_old)
        old_by_index = {j for j, s in enumerate(fs_old.streams) if id(s) in old_marks}

        break_cycles(fs_new)
        new_by_index = {j for j, s in enumerate(fs_new.streams) if s.is_recycle}

        assert old_by_index == new_by_index, (
            f"seed={seed} n_nodes={n_nodes}: recycle marking differs "
            f"between the recursive reference and the iterative walk"
        )


def _on_a_loop(stream: Stream, streams: Iterable[Stream]) -> bool:
    """Return whether streams lead from the end of a stream back to its start."""
    onward = list(streams)
    reached = {stream.dest.owner}
    while more := {s.dest.owner for s in onward if s.source.owner in reached} - reached:
        reached |= more
    return stream.source.owner in reached


def _cuts(fs: Flowsheet) -> set[tuple[str, str]]:
    """Return the unit and nozzle each stream that cycle breaking marks leaves."""
    break_cycles(fs)
    return {(s.source.owner.name, s.source.name) for s in fs.streams if s.is_recycle}


def _reordered(fs: Flowsheet, seed: int) -> Flowsheet:
    """Return the same sheet with its units and streams given in another order."""
    spec = fs.to_dict()
    random.Random(seed).shuffle(spec["units"])
    random.Random(seed).shuffle(spec["streams"])
    return Flowsheet.from_dict(spec)


def test_a_declared_recycle_is_cut_on_random_sheets():
    """Check the cut of loops with and without a declared stream, over random topologies."""
    moved = nested = 0
    for seed in range(150):
        rng = random.Random(seed)
        fs = _random_flowsheet(rng, rng.randint(3, 40), 0.2)
        walked = _reference_recursive_marks(fs)
        plain = [s for s in fs.streams if not s.draw_as_recycle]
        break_cycles(fs)
        kept = [s for s in fs.streams if not s.is_recycle]
        assert not any(_on_a_loop(s, kept) for s in kept), seed
        for s in fs.streams:
            if s.draw_as_recycle:
                assert s.is_recycle or not _on_a_loop(s, [*plain, s]), seed
                assert not s.is_recycle or _on_a_loop(s, fs.streams), seed
            else:
                assert s.is_recycle == (id(s) in walked and _on_a_loop(s, plain)), seed
                moved += id(s) in walked and not s.is_recycle
                nested += s.is_recycle
    assert moved and nested


def _loop(tags: str, declared: str, feed: str = "") -> Flowsheet:
    """Return blocks joined in a loop, with the stream out of each declared block a recycle."""
    fs = Flowsheet("loop")
    blocks = {t: fs.add(U.Block(t, inputs=["W", "W"], outputs=["E"])) for t in tags}
    for a, b in zip(tags, tags[1:] + tags[0]):
        fs.connect(blocks[a].out_1, blocks[b].in_1, draw_as_recycle=a in declared)
    if feed:
        fs.connect(fs.add(U.Feed("F")).outlet, blocks[feed].in_2)
    return fs


@pytest.mark.parametrize(
    ("tags", "declared", "feed", "cut"),
    [
        ("MRSK", "K", "M", "K"),
        ("MRSK", "K", "S", "K"),
        ("MRSK", "K", "", "K"),
        ("MRSV", "SV", "M", "V"),
        ("MRSV", "SV", "", "V"),
        ("ZYXA", "XA", "", "A"),
        ("MRSK", "RK", "M", "K"),
        ("MRSK", "MRSK", "M", "K"),
        ("MRSKCD", "SKCD", "M", "D"),
    ],
)
def test_a_loop_is_cut_at_its_last_declared_stream_in_any_order(
    tags: str, declared: str, feed: str, cut: str
) -> None:
    """Check that one declared stream is cut, whatever order the sheet is written in."""
    fs = _loop(tags, declared, feed)
    for seed in range(12):
        assert _cuts(_reordered(fs, seed)) == {(cut, "out_1")}, seed


def _two_towers(tags: str) -> Flowsheet:
    """Return a two-tower circuit with a feed to each tower and both lines between declared."""
    fs = Flowsheet("circuit")
    a, b = (fs.add(U.Block(t, inputs=["W", "W"], outputs=["E"])) for t in tags[:2])
    pump, machine = fs.add(U.Pump(tags[2])), fs.add(U.Compressor(tags[3]))
    for tower in (a, b):
        fs.connect(fs.add(U.Feed(f"to {tower.name}")).outlet, tower.in_2)
    fs.connect(a.out_1, pump.suction)
    fs.connect(pump.discharge, b.in_1, draw_as_recycle=True)
    fs.connect(b.out_1, machine.suction)
    fs.connect(machine.discharge, a.in_1, draw_as_recycle=True)
    return fs


@pytest.mark.parametrize("on_return", [(0, 1, 2), (1, 2), (0, 2), (2,)])
def test_a_recycle_with_make_up_is_cut_where_it_re_enters_the_process(
    on_return: tuple[int, ...],
) -> None:
    """Check that a make-up feed into the return line does not move the cut to it."""
    fs = Flowsheet("make-up")
    m, r, s, n = (fs.add(U.Block(t, inputs=["W", "W"], outputs=["E", "E"])) for t in "MRSN")
    pump = fs.add(U.Pump("P"))
    for name, inlet in (("Make-up", n.in_2), ("Feed", m.in_2)):
        fs.connect(fs.add(U.Feed(name)).outlet, inlet)
    fs.connect(m.out_1, r.in_1)
    fs.connect(r.out_1, s.in_1)
    fs.connect(s.out_2, fs.add(U.Product("Product")).inlet)
    returns = ((s.out_1, pump.suction), (pump.discharge, n.in_1), (n.out_1, m.in_1))
    for i, (a, b) in enumerate(returns):
        fs.connect(a, b, draw_as_recycle=i in on_return)
    for seed in range(12):
        assert _cuts(_reordered(fs, seed)) == {("N", "out_1")}, seed


def test_valves_and_products_on_the_return_line_do_not_draw_the_cut_to_them() -> None:
    """Check that a purge and a row of valves count for less than the equipment of the process."""
    fs = Flowsheet("valves")
    m, r, s = (fs.add(U.Block(t, inputs=["W", "W"], outputs=["E", "E"])) for t in "MRS")
    fs.connect(fs.add(U.Feed("Feed")).outlet, m.in_2)
    fs.connect(m.out_1, r.in_1)
    fs.connect(r.out_1, s.in_1)
    tee = fs.add(U.Tee())
    fs.connect(s.out_1, tee.inlet, draw_as_recycle=True)
    fs.connect(tee.branch, fs.add(U.Product("Purge")).inlet)
    end = tee.outlet
    for i in range(4):
        valve = fs.add(U.Valve(f"HV-{i}"))
        fs.connect(end, valve.inlet)
        end = valve.outlet
    fs.connect(end, m.in_1, draw_as_recycle=True)
    for seed in range(12):
        assert _cuts(_reordered(fs, seed)) == {("HV-3", "outlet")}, seed


def test_renaming_units_does_not_move_the_cut_between_two_declared_streams() -> None:
    """Check that streams equally far from the feeds are told apart without their names."""
    for tags in ("ABCD", "BADC", "DCBA", "CDAB"):
        fs = _two_towers(tags)
        for seed in range(4):
            assert _cuts(_reordered(fs, seed)) == {(tags[2], "discharge")}, (tags, seed)


@pytest.mark.parametrize("declared", [False, True])
def test_a_stream_back_to_its_own_unit_is_a_recycle(declared: bool) -> None:
    """Check that a self-loop is cut, alone and on a unit of a larger loop."""
    fs = Flowsheet("self-loop")
    a, b = (fs.add(U.Block(t, inputs=["W"] * 3, outputs=["E"] * 2)) for t in "AB")
    fs.connect(fs.add(U.Feed("F")).outlet, a.in_1)
    fs.connect(a.out_1, b.in_1)
    fs.connect(a.out_2, a.in_2, draw_as_recycle=declared)
    assert _cuts(fs) == {("A", "out_2")}
    fs.connect(b.out_1, a.in_3, draw_as_recycle=True)
    assert _cuts(fs) == {("A", "out_2"), ("B", "out_1")}
    fs.layout()
    assert a.frame is not None and b.frame is not None
    assert a.frame.x < b.frame.x


def test_overlapping_loops_are_each_cut_at_their_declared_stream() -> None:
    """Check a loop inside another and two loops that share a unit."""
    fs = Flowsheet("nested")
    m, r, s = (fs.add(U.Block(t, inputs=["W"] * 3, outputs=["E"] * 3)) for t in "MRS")
    fs.connect(fs.add(U.Feed("F")).outlet, m.in_1)
    fs.connect(m.out_1, r.in_1)
    fs.connect(r.out_1, s.in_1)
    for a, b in ((r.out_2, m.in_2), (s.out_2, m.in_3), (s.out_3, r.in_2)):
        fs.connect(a, b, draw_as_recycle=True)
    for seed in range(12):
        assert _cuts(_reordered(fs, seed)) == {("R", "out_2"), ("S", "out_2"), ("S", "out_3")}


def test_a_declared_stream_on_no_loop_is_not_a_recycle() -> None:
    """Check that a declared stream that closes nothing is laid out as any other."""
    fs = Flowsheet("open")
    a, b = fs.add(U.Pump("A")), fs.add(U.Pump("B"))
    fs.connect(a.discharge, b.suction, draw_as_recycle=True)
    assert _cuts(fs) == set()


def test_a_declared_recycle_keeps_the_feed_end_first_whatever_the_add_order() -> None:
    """Check that the return line runs right to left with the loop's units added in reverse."""
    fs = Flowsheet("reactor loop")
    k, s, r, m = (fs.add(U.Block(t, inputs=["W", "W"], outputs=["E", "E"])) for t in "KSRM")
    fs.connect(k.out_1, m.in_2, draw_as_recycle=True)
    fs.connect(fs.add(U.Feed("Purge gas")).outlet, s.in_2)
    fs.connect(fs.add(U.Feed("F")).outlet, m.in_1)
    fs.connect(m.out_1, r.in_1)
    fs.connect(r.out_1, s.in_1)
    fs.connect(s.out_1, k.in_1)
    fs.connect(s.out_2, fs.add(U.Product("P")).inlet)
    fs.layout()
    columns = [u.frame.col for u in (m, r, s, k) if u.frame is not None]
    assert columns == sorted(columns, key=lambda c: -1 if c is None else c)
    assert len(set(columns)) == 4
