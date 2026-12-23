#!/usr/bin/env python3
"""Measure every test drawing, and list the ones a change makes worse.

On main, then on the branch::

    python scripts/measure.py -o base.json
    python scripts/measure.py --against base.json

``-o`` also writes each drawing as an SVG to a folder named after the
file (``base/``). ``--against`` exits 1 if any sheet got worse, and 2 if
the runs cannot be compared. Both may be given together.

Each gallery example is drawn as written and, where it has any, again
without its pins and ``via()`` points (``/stripped``), beside the sheets
of ``auto_sheets.py`` (``auto/``) and the pump banks of the tests
(``bank/``). ``seconds`` is the processor time of ``route()``.
"""

import argparse
import contextlib
import hashlib
import io
import json
import pathlib
import re
import subprocess
import sys
import time
import warnings
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import partial

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "tests")]

import gallery  # noqa: E402  (puts this checkout's pandid first on the path)
from auto_sheets import SHEETS  # noqa: E402

import pandid  # noqa: E402
from pandid.layout.control import _shared  # noqa: E402
from pandid.render.svg import (  # noqa: E402
    PROVENANCE_CLOSE,
    PROVENANCE_OPEN,
    tap_lines,
    tap_route,
)
from pandid.route_geometry import stream_polyline  # noqa: E402
from pandid.routing.lanes import _score  # noqa: E402
from pandid.routing.metrics import crossing_count, path_length, waypoint_segments  # noqa: E402
from pandid.streams import SIGNAL_KINDS  # noqa: E402

#: Longest step between two parallel runs counted as a jog.
JOG = 12.0

#: Pumps and first valve number of each bank.
BANKS = [(2, 10), (2, 999), (3, 10), (3, 999)]

#: Conflicts of a line with its own ends that no ``validate()`` finding names.
CONFLICTS = ("blocked-exit", "detached-endpoint", "inward-exit", "missing-route")

#: Measures judged by :data:`GROWTH`.
SIZES = ("length", "width", "height")

#: Largest growth of a size that is not worse.
GROWTH = 1.1

#: Measures reported beside the flaws; only the :data:`SIZES` are judged.
REPORTED = ("excess_bends", *SIZES, "seconds")

_PROVENANCE = re.compile(f"{re.escape(PROVENANCE_OPEN)}.*?{re.escape(PROVENANCE_CLOSE)}", re.S)


def strip(fs: pandid.Flowsheet) -> bool:
    """Remove a sheet's pinned positions and ``via()`` points.

    Parameters
    ----------
    fs : pandid.Flowsheet
        Sheet to change, not laid out. Its pins keep their turn and
        mirroring.

    Returns
    -------
    bool
        True if there was any to remove.
    """
    before = [unit._pin for unit in fs.units]
    for unit in fs.units:
        if unit._pin is not None:
            unit._pin = replace(unit._pin, x=None, y=None, col=None, row=None)
            unit._pin_ports = {}
    drawn = [s for s in fs.streams if s.route is not None and s.route.manual]
    for stream in drawn:
        stream.route = None
    return bool(drawn) or before != [unit._pin for unit in fs.units]


def example(stem: str) -> dict:
    """Build one example's sheets, and a copy of each with pins stripped.

    Parameters
    ----------
    stem : str
        Example filename stem.

    Returns
    -------
    dict[str, tuple[pandid.Flowsheet, dict]]
        Flowsheet and render options by sheet name.
    """
    with contextlib.redirect_stdout(io.StringIO()):
        sheets, copies = gallery._sheets(stem), gallery._sheets(stem)
    return sheets | {f"{name}/stripped": (fs, kwargs) for name, (fs, kwargs) in copies.items()
                     if strip(fs)}


def bank(pumps: int, tag: int) -> pandid.Flowsheet:
    """Build pumps in parallel with a flow loop on each suction line.

    Parameters
    ----------
    pumps : int
        Number of pumps.
    tag : int
        First valve number.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    from test_instrument_banks import _valved_bank

    return _valved_bank(tag, pumps=pumps, route=False)[0]


def one(name: str, build: "Callable[[], pandid.Flowsheet]") -> dict:
    """Build a single sheet, drawn as a P&ID.

    Parameters
    ----------
    name : str
        Sheet name.
    build : Callable[[], pandid.Flowsheet]
        Builder of the sheet.

    Returns
    -------
    dict[str, tuple[pandid.Flowsheet, dict]]
        Flowsheet and render options by sheet name.
    """
    return {name: (build(), {"diagram": "p&id"})}


def groups() -> "dict[str, Callable[[], dict]]":
    """Return the builders of the sheets to measure.

    Returns
    -------
    dict[str, Callable[[], dict[str, tuple[pandid.Flowsheet, dict]]]]
        By group name, a function that returns each sheet's flowsheet and
        SVG render options by sheet name.
    """
    singles = {f"auto/{name}": build for name, build in SHEETS.items()}
    singles |= {f"bank/{pumps}_pumps_FV-{tag}": partial(bank, pumps, tag) for pumps, tag in BANKS}
    return ({path.stem: partial(example, path.stem)
             for path in sorted(gallery.EXAMPLES.glob("[0-9]*.py"))}
            | {name: partial(one, name, build) for name, build in singles.items()})


def jogs(points: list) -> int:
    """Count a line's steps of at most :data:`JOG` between parallel runs.

    Parameters
    ----------
    points : list[tuple[float, float]]
        Drawn line.

    Returns
    -------
    int
        Number of jogs.
    """
    runs = waypoint_segments(points)
    return sum(a[2] == c[2] != b[2] and path_length(b[:2]) <= JOG
               for a, b, c in zip(runs, runs[1:], runs[2:]))


def measure(fs: pandid.Flowsheet, kwargs: dict) -> "tuple[dict, str]":
    """Draw a sheet and measure it.

    Parameters
    ----------
    fs : pandid.Flowsheet
        Sheet to draw.
    kwargs : dict
        Options of :meth:`pandid.Flowsheet.to_svg`.

    Returns
    -------
    tuple[dict, str]
        The measures, and the SVG without its provenance. ``flaws``
        holds the nonzero counts a rise in which is worse: what the
        engine judges its own drawings by, every ``validate()`` and
        render finding by code, crossings of a tap line, taps drawn along
        a signal, pieces of line under a tag, taps off their line, jogs
        and :data:`CONFLICTS`.
    """
    from _quality import measure_final

    start = time.process_time()
    fs.route()
    seconds = time.process_time() - start
    svg = _PROVENANCE.sub("", fs.to_svg(**kwargs, check=False))
    rendered = Counter(issue.code for issue in fs.warnings)
    judged, taps_off = _score(fs)
    flaws = judged | rendered | Counter(issue.code for issue in fs.validate())
    lines = [stream_polyline(s) for s in fs.streams
             if s.source.owner.frame and s.dest.owner.frame]
    taps = [tap_route(*tap) for tap in tap_lines(fs)]
    flaws["tap-crossings"] = crossing_count(lines + taps) - crossing_count(lines)
    signals = [stream_polyline(s) for s in fs.streams if s.kind in SIGNAL_KINDS
               and s.source.owner.frame and s.dest.owner.frame]
    flaws["tap-along-signal"] = sum(
        _shared(*run, *other) for tap in taps for run in zip(tap, tap[1:])
        for line in signals for other in zip(line, line[1:]))
    flaws["tag-on-line"] = fs._judged()["tag-on-line"]
    flaws["tap-off-line"] = len(taps_off)
    flaws["jogs"] = sum(map(jogs, lines))
    quality = measure_final(fs)
    flaws.update(c.kind for c in quality.hard_conflicts if c.kind in CONFLICTS)
    frames = [unit.frame for unit in fs.units if unit.frame is not None]
    return {
        "flaws": dict(sorted((+flaws).items())),
        "excess_bends": quality.excess_bends,
        "length": round(quality.length),
        "width": round(max(f.x_max for f in frames) - min(f.x for f in frames)),
        "height": round(max(f.y_max for f in frames) - min(f.y for f in frames)),
        "seconds": round(seconds, 2),
        "drawing": hashlib.sha256(svg.encode()).hexdigest()[:16],
    }, svg


def measure_group(folder: "pathlib.Path | None", group: str) -> dict:
    """Measure the sheets of one group.

    Parameters
    ----------
    folder : pathlib.Path or None
        Folder to write each sheet's SVG to.
    group : str
        Name in :func:`groups`.

    Returns
    -------
    dict[str, dict]
        Measures by sheet name, or ``{"error": message}`` for a sheet
        that raises. A group that raises while built is one such row.
    """
    warnings.simplefilter("ignore")
    try:
        sheets = groups()[group]()
    except (Exception, SystemExit) as error:
        return {group: {"error": repr(error)}}
    rows = {}
    for name, (fs, kwargs) in sheets.items():
        try:
            rows[name], svg = measure(fs, kwargs)
        except Exception as error:
            rows[name] = {"error": repr(error)}
            continue
        if folder is not None:
            (folder / f"{name.replace('/', '-')}.svg").write_text(svg, encoding="utf-8")
    return rows


def run(folder: "pathlib.Path | None" = None) -> dict:
    """Measure every sheet, four groups at a time.

    Parameters
    ----------
    folder : pathlib.Path or None, optional
        Folder to write each sheet's SVG to.

    Returns
    -------
    dict
        ``commit`` checked out, the ``pandid`` package's path, and
        ``sheets``, the rows of :func:`measure_group` for every group.
    """
    commit = subprocess.run(["git", "describe", "--always", "--dirty", "--exclude=*"],
                            cwd=HERE, capture_output=True, text=True).stdout.strip()
    with ProcessPoolExecutor(max_workers=4) as pool:
        sheets = {name: row for rows in pool.map(partial(measure_group, folder), groups())
                  for name, row in rows.items()}
    return {"commit": commit, "pandid": pandid.__file__, "sheets": sheets}


def changes(old: Counter, new: Counter) -> str:
    """Describe the counts that differ.

    Parameters
    ----------
    old, new : collections.Counter
        Counts before and after.

    Returns
    -------
    str
        Each differing count as ``name before -> after``, rises first.
    """
    names = sorted((n for n in old | new if old[n] != new[n]), key=lambda n: (new[n] < old[n], n))
    return ", ".join(f"{n} {old[n]} -> {new[n]}" for n in names)


def compare(old: dict, new: dict) -> "dict[str, dict[str, str]]":
    """Sort the sheets of two runs by what changed.

    Parameters
    ----------
    old, new : dict[str, dict]
        Rows of :func:`measure_group` before and after.

    Returns
    -------
    dict[str, dict[str, str]]
        What changed on each sheet, under ``worse`` where a flaw count
        rose, one of :data:`SIZES` grew past :data:`GROWTH`, or the
        sheet is missing or raises an error it did not raise before;
        ``better`` where it stopped raising or counts only fell;
        ``moved`` where only the drawing differs; ``added`` where the
        first run lacks it; and ``still raises`` where both runs raise
        the same error.
    """
    found: dict[str, dict[str, str]] = {
        heading: {} for heading in ("worse", "better", "moved", "added", "still raises")}
    for name in sorted(old | new):
        a, b = old.get(name), new.get(name)
        if b is None:
            found["worse"][name] = "missing from this run"
        elif "error" in b:
            found["still raises" if a == b else "worse"][name] = f"raises {b['error']}"
        elif a is None:
            found["added"][name] = changes(Counter(), Counter(b["flaws"])) or "no flaws"
        elif "error" in a:
            found["better"][name] = f"no longer raises {a['error']}"
        else:
            before, after = Counter(a["flaws"]), Counter(b["flaws"])
            sized = changes(*(Counter({k: r[k] for k in REPORTED if k != "seconds"})
                              for r in (a, b)))
            grown = [k for k in SIZES if b[k] > a[k] * GROWTH]
            told = "; ".join(filter(None, (
                changes(before, after), sized,
                grown and f"grew over {GROWTH - 1:.0%}: {', '.join(grown)}")))
            if after - before or grown:
                found["worse"][name] = told
            elif before - after:
                found["better"][name] = told
            elif a["drawing"] != b["drawing"]:
                found["moved"][name] = told or "same measures, different drawing"
    return found


def totals(rows: dict, names: "set[str]") -> Counter:
    """Add up the measures of some sheets.

    Parameters
    ----------
    rows : dict[str, dict]
        Rows of :func:`measure_group`.
    names : set[str]
        Sheets to add up.

    Returns
    -------
    collections.Counter
        Total of each flaw and each reported measure but the size.
    """
    total: Counter = Counter()
    for name in names:
        total.update(rows[name]["flaws"])
        total.update({k: rows[name][k] for k in ("excess_bends", "length", "seconds")})
    total["seconds"] = round(total["seconds"])
    return total


def load(path: pathlib.Path) -> dict:
    """Read a saved run.

    Parameters
    ----------
    path : pathlib.Path
        File ``-o`` wrote.

    Returns
    -------
    dict
        The run, as :func:`run` returns it.

    Raises
    ------
    OSError
        If the file cannot be read.
    ValueError
        If it does not hold a run.
    """
    saved = json.loads(path.read_text(encoding="utf-8"))
    try:
        whole = {"commit", "pandid"} <= saved.keys() and all(
            "error" in row or {"flaws", "drawing", *REPORTED} <= row.keys()
            for row in saved["sheets"].values())
    except (AttributeError, KeyError, TypeError):
        whole = False
    if not whole:
        raise ValueError("not a run saved with -o")
    return saved


def main(argv: "list[str] | None" = None) -> int:
    """Run the command line.

    Parameters
    ----------
    argv : list[str] or None, optional
        Arguments; ``None`` reads the command line.

    Returns
    -------
    int
        1 if a sheet got worse than in the ``--against`` run, else 0.

    Raises
    ------
    SystemExit
        With code 2 if the arguments, the saved run or the imported
        package cannot be used.
    """
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-o", metavar="FILE", type=pathlib.Path, help="save this run")
    parser.add_argument("--against", metavar="FILE", type=pathlib.Path,
                        help="compare this run with a saved one")
    args = parser.parse_args(argv)
    if not (args.o or args.against):
        parser.error("give -o to save a run, --against to compare with one, or both")
    try:
        gallery._pandid_is_this_checkout()
    except SystemExit as error:
        parser.error(str(error))
    try:
        base = load(args.against) if args.against else None
    except (OSError, ValueError) as error:
        parser.error(f"cannot compare with {args.against}: {error}")
    folder = args.o.with_suffix("") if args.o else None
    if folder is not None:
        folder.mkdir(parents=True, exist_ok=True)

    this = run(folder)
    sheets = this["sheets"]
    if args.o:
        args.o.write_text(json.dumps(this, indent=1), encoding="utf-8")
        print(f"{len(sheets)} sheets at {this['commit']} saved to {args.o}, drawings in {folder}")
    if base is None:
        for name, row in sheets.items():
            if "error" in row:
                print(f"  {name}: raises {row['error']}")
        return 0

    print(f"{base['commit']} ({base['pandid']})\n  -> {this['commit']} ({this['pandid']})")
    found = compare(base["sheets"], sheets)
    for heading, rows in found.items():
        if rows:
            print(f"\n{heading.upper()} ({len(rows)})")
            for name, told in rows.items():
                print(f"  {name}: {told}")
    if not any(rows for heading, rows in found.items() if heading != "still raises"):
        print(f"\nNo change on any of {len(sheets)} sheets.")
    both = {n for n in sheets.keys() & base["sheets"].keys()
            if "error" not in sheets[n] and "error" not in base["sheets"][n]}
    old, new = totals(base["sheets"], both), totals(sheets, both)
    print(f"\nTOTALS over the {len(both)} sheets measured in both runs")
    for name in sorted(old | new):
        moved = "" if old[name] == new[name] else f" -> {new[name]}"
        print(f"  {name}: {old[name]}{moved}")
    return 1 if found["worse"] else 0


if __name__ == "__main__":
    sys.exit(main())
