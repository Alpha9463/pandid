"""Mark the process streams that close a cycle as recycle streams."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pandid.flowsheet import Flowsheet
    from pandid.units import Unit
    from pandid.streams import Stream


def break_cycles(fs: "Flowsheet") -> None:
    """Mark the streams that cut every loop as recycle streams.

    A loop with a ``draw_as_recycle`` stream is cut there, and any other
    loop at the back edge of a depth-first walk. The walk starts from
    units with no incoming process stream, then from any unit not yet
    reached.

    Parameters
    ----------
    fs : Flowsheet
        Sheet whose streams to mark.
    """
    from pandid.layout.stages import process_streams, process_units

    for s in fs.streams:
        s._is_recycle = False

    units = process_units(fs)
    if not units:
        return

    adj: dict["Unit", list["Stream"]] = {u: [] for u in units}
    in_degree: dict["Unit", int] = {u: 0 for u in units}

    for s in process_streams(fs):
        adj[s.source.owner].append(s)
        in_degree[s.dest.owner] += 1
            
    # Walk draw_as_recycle streams last from each unit.
    for u in units:
        adj[u].sort(key=lambda s: s.draw_as_recycle)
        
    visited: set["Unit"] = set()
    stack: set["Unit"] = set()

    feeds = [u for u in units if in_degree[u] == 0]

    # With no feed, start from the highest out-degree.
    if not feeds:
        highest = max(units, key=lambda x: len(adj[x]))
        feeds = [highest]

    # Walk depth first from each feed, then from each unit not yet reached.
    for start in [*feeds, *units]:
        if start in visited:
            continue
        visited.add(start)
        stack.add(start)
        frames: list[tuple["Unit", int]] = [(start, 0)]
        while frames:
            u, i = frames[-1]
            if i < len(adj[u]):
                frames[-1] = (u, i + 1)
                s = adj[u][i]
                v = s.dest.owner
                if v in stack:
                    s._is_recycle = True
                elif v not in visited:
                    visited.add(v)
                    stack.add(v)
                    frames.append((v, 0))
            else:
                stack.remove(u)
                frames.pop()

    _cut_declared([s for u in units for s in adj[u]])


def _cut_declared(streams: list["Stream"]) -> None:
    """Move the cut of each loop with a declared stream to that stream.

    Of several declared streams on one loop, cut the one furthest from
    the feeds, unless another closes a loop of its own. Order streams
    equally far by what their units are and connect to, then by name.

    Parameters
    ----------
    streams : list[Stream]
        Process streams, their back edges marked.
    """
    declared = [s for s in streams if s.draw_as_recycle]
    if not declared:
        return
    plain = [s for s in streams if not s.draw_as_recycle]

    # Measure a loop no feed reaches from the units its declared streams return to.
    returns = _steps(_sources(plain), streams)
    steps = {**returns, **_steps(_sources(streams), streams)}
    classes = _classes(streams)
    declared.sort(key=lambda s: (steps.get(s.source.owner, 0), classes[s.source.owner],
                                 s.source.name, s.source.owner.name))

    for s in plain:
        s._is_recycle = s._is_recycle and s.source.owner in _steps([s.dest.owner], plain)
    kept = plain
    for s in declared:
        s._is_recycle = s.source.owner in _steps([s.dest.owner], kept)
        if not s._is_recycle:
            kept.append(s)


def _classes(streams: list["Stream"]) -> dict["Unit", int]:
    """Number units by kind and connections, giving like units one number.

    Two units are alike when their kinds match and the same nozzles join
    them to units that are alike. Names and sheet order play no part.

    Parameters
    ----------
    streams : list[Stream]
        Streams that join the units.

    Returns
    -------
    dict[Unit, int]
        Class number of each unit joined.
    """
    units = {u for s in streams for u in (s.source.owner, s.dest.owner)}
    kinds = sorted({u.kind for u in units})
    classes = {u: kinds.index(u.kind) for u in units}
    count = 0
    while len(set(classes.values())) > count:
        count = len(set(classes.values()))
        joins: dict["Unit", list[tuple]] = {u: [] for u in units}
        for s in streams:
            a, b, nozzles = s.source.owner, s.dest.owner, (s.source.name, s.dest.name)
            joins[a].append((0, *nozzles, s.draw_as_recycle, classes[b]))
            joins[b].append((1, *nozzles, s.draw_as_recycle, classes[a]))
        seen = {u: (classes[u], *sorted(joins[u])) for u in units}
        number = {key: i for i, key in enumerate(sorted(set(seen.values())))}
        classes = {u: number[seen[u]] for u in units}
    return classes


def _sources(streams: list["Stream"]) -> list["Unit"]:
    """List the units that streams leave and none enters.

    Parameters
    ----------
    streams : list[Stream]
        Streams to read.

    Returns
    -------
    list[Unit]
        Units with an outgoing stream and no incoming one.
    """
    entered = {s.dest.owner for s in streams}
    return [s.source.owner for s in streams if s.source.owner not in entered]


def _steps(starts: list["Unit"], streams: list["Stream"]) -> dict["Unit", int]:
    """Count the streams from the nearest start to each unit reached.

    Parameters
    ----------
    starts : list[Unit]
        Units to start from.
    streams : list[Stream]
        Streams to follow downstream.

    Returns
    -------
    dict[Unit, int]
        Fewest streams from a start, by unit reached.
    """
    after: dict["Unit", list["Unit"]] = {}
    for s in streams:
        after.setdefault(s.source.owner, []).append(s.dest.owner)
    steps = dict.fromkeys(starts, 0)
    queue = list(steps)
    for u in queue:
        for v in after.get(u, []):
            if v not in steps:
                steps[v] = steps[u] + 1
                queue.append(v)
    return steps
