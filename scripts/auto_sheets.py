"""Flowsheets with no pins and no via(), for scripts/measure.py to draw."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

import pandid as P

if TYPE_CHECKING:
    from pandid.ports import Port
    from pandid.streams import Stream
    from pandid.units import Unit


def _flags(fs: P.Flowsheet, *names: str) -> list[Port]:
    """Add boundary flags to a sheet.

    Parameters
    ----------
    fs : pandid.Flowsheet
        Sheet to add to.
    *names : str
        Flag names, each after ``<`` for a feed or ``>`` for a product.

    Returns
    -------
    list[Port]
        Each flag's nozzle.
    """
    return [fs.add(P.Feed(n[1:])).outlet if n[0] == "<" else fs.add(P.Product(n[1:])).inlet
            for n in names]


def _loops(fs: P.Flowsheet, *loops: tuple[str, int, Stream | Unit, Stream]) -> None:
    """Add control loops, each on a new control valve.

    Parameters
    ----------
    fs : pandid.Flowsheet
        Sheet to add to.
    *loops : tuple[str, int, Stream or Unit, Stream]
        Each loop's variable, number, what it measures and the line its
        valve is on.
    """
    for variable, number, measured, line in loops:
        valve = fs.add(P.ControlValve(f"{variable}V-{number}"), on=line)
        fs.add_control_loop(variable, number, measuring=measured, acting_on=valve)


def simple_cooler() -> P.Flowsheet:
    """Build a pump and a cooler with a flow loop.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Product cooler")
    f, o, cs, cr = _flags(fs, "<Feed", ">Product", "<CWS", ">CWR")
    p, e = fs.add(P.Pump("P-101")), fs.add(P.ShellAndTubeExchanger("E-101"))
    v = fs.add(P.ControlValve("FV-101"))
    fs.connect(f, p.suction)
    line = fs.connect(p.discharge, e.tube_in)
    fs.connect(e.tube_out, v.inlet)
    fs.connect(v.outlet, o)
    fs.connect(cs, e.shell_in)
    fs.connect(e.shell_out, cr)
    fs.add_control_loop("F", 101, measuring=line, acting_on=v)
    fs.add_instrument("PI", 102, sensing=p, face="N")
    return fs


def heater() -> P.Flowsheet:
    """Build a steam heater with a loop on its outlet and an indicator.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Steam heater")
    f, o, st, c = _flags(fs, "<Feed", ">Product", "<Steam", ">Cond")
    e = fs.add(P.ShellAndTubeExchanger("E-111"))
    fs.connect(f, e.tube_in)
    out = fs.connect(e.tube_out, o)
    steam = fs.connect(st, e.shell_in)
    fs.connect(e.shell_out, c)
    _loops(fs, ("T", 111, out, steam))
    fs.add_instrument("TI", 112, sensing=e)
    return fs


def pump_spare() -> P.Flowsheet:
    """Build a tank with duty and standby pumps and a minimum-flow recycle.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Transfer pumps")
    f, o = _flags(fs, "<Feed", ">Product")
    tk = fs.add(P.Tank("TK-101", inputs=2))
    sp, mx = fs.add(P.Splitter("SP-1", n_outlets=2)), fs.add(P.Mixer("MX-1", n_inlets=2))
    fs.connect(f, tk.inlets[0])
    fs.connect(tk.outlet, sp.inlet)
    for i, tag in enumerate("AB"):
        p = fs.add(P.Pump(f"P-101{tag}"))
        s = fs.connect(sp.outlets[i], p.suction)
        d = fs.connect(p.discharge, mx.inlets[i])
        fs.add(P.Valve(f"HV-{i}1", variant="gate"), on=s)
        fs.add(P.CheckValve(f"NRV-{i}2"), on=d)
        fs.add(P.Valve(f"HV-{i}3", variant="gate"), on=d)
        fs.add_instrument("PI", 110 + i, sensing=d)
    tee = fs.add(P.Tee())
    fs.connect(mx.outlet, tee.inlet)
    out = fs.connect(tee.outlet, o)
    rec = fs.connect(tee.branch, tk.inlets[1], draw_as_recycle=True)
    _loops(fs, ("F", 101, out, out), ("F", 102, rec, rec))
    fs.add_instrument("LI", 103, sensing=tk)
    return fs


def column(controls: bool = True) -> P.Flowsheet:
    """Build a column with its condenser, drum, reflux pump and kettle.

    Parameters
    ----------
    controls : bool, default=True
        Draw the utilities, the vent and six control loops too.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Distillation column")
    f, d, b = _flags(fs, "<Feed", ">Distillate", ">Bottoms")
    c, e = fs.add(P.DistillationColumn("T-101")), fs.add(P.ShellAndTubeExchanger("E-101"))
    v = fs.add(P.Vessel("V-101", variant="horizontal"))
    k, p, t = fs.add(P.KettleReboiler("E-102")), fs.add(P.Pump("P-101")), fs.add(P.Tee())
    feed = fs.connect(f, c.feed)
    ovhd = fs.connect(c.overhead, e.shell_in)
    fs.connect(e.shell_out, v.inlet)
    fs.connect(v.outlet, p.suction)
    fs.connect(p.discharge, t.inlet)
    dist = fs.connect(t.outlet, d)
    refl = fs.connect(t.branch, c.reflux_in, draw_as_recycle=True)
    fs.connect(c.bottoms, k.shell_in)
    fs.connect(k.shell_out, c.boilup_in, draw_as_recycle=True)
    bot = fs.connect(k.bottoms, b)
    if not controls:
        return fs
    cs, cr, st, co, ve = _flags(fs, "<CWS", ">CWR", "<LP Steam", ">Condensate", ">Vent")
    vent = fs.connect(v.vent, ve)
    fs.connect(cs, e.tube_in)
    fs.connect(e.tube_out, cr)
    steam = fs.connect(st, k.tube_in)
    fs.connect(k.tube_out, co)
    _loops(fs, ("F", 101, feed, feed), ("P", 102, ovhd, vent), ("L", 103, v, dist),
           ("F", 104, refl, refl), ("T", 105, c, steam), ("L", 106, k, bot))
    return fs


def exchanger_train() -> P.Flowsheet:
    """Build three feed preheaters and a furnace.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Feed effluent train")
    f, o, hot, prod = _flags(fs, "<Crude", ">To Column", "<Hot Product", ">Cooled Product")
    es = [fs.add(P.ShellAndTubeExchanger(f"E-10{i}")) for i in (1, 2, 3)]
    p, h = fs.add(P.Pump("P-101")), fs.add(P.Furnace("H-101"))
    fs.connect(f, p.suction)
    fs.connect(p.discharge, es[0].tube_in)
    fs.connect(es[0].tube_out, es[1].tube_in)
    fs.connect(es[1].tube_out, es[2].tube_in)
    fs.connect(es[2].tube_out, h.inlet)
    out = fs.connect(h.outlet, o)
    fs.connect(hot, es[2].shell_in)
    fs.connect(es[2].shell_out, es[1].shell_in)
    fs.connect(es[1].shell_out, es[0].shell_in)
    last = fs.connect(es[0].shell_out, prod)
    fs.add(P.ControlValve("PV-104"), on=last)
    fs.add_instrument("TI", 101, sensing=out)
    for i, e in enumerate(es):
        fs.add_instrument("TI", 110 + i, sensing=e.tube_out.stream)
    return fs


def reactor_recycle() -> P.Flowsheet:
    """Build a reactor with a cooled effluent and a gas recycle.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Reactor with gas recycle")
    f, o, pu, cs, cr = _flags(fs, "<Syngas", ">Crude Product", ">Purge", "<CWS", ">CWR")
    m, h = fs.add(P.Tee(branch="inlet")), fs.add(P.Heater("E-201"))
    r = fs.add(P.Reactor("R-201", internals="packing"))
    c, s = fs.add(P.ShellAndTubeExchanger("E-202")), fs.add(P.KnockoutDrum("V-201"))
    t, k = fs.add(P.Tee()), fs.add(P.Compressor("K-201"))
    feed = fs.connect(f, m.inlet)
    fs.connect(m.outlet, h.inlet)
    fs.connect(h.outlet, r.feed)
    fs.connect(r.outlet, c.tube_in)
    fs.connect(c.tube_out, s.feed)
    liq = fs.connect(s.liquid, o)
    fs.connect(s.vapor, t.inlet)
    purge = fs.connect(t.outlet, pu)
    fs.connect(t.branch, k.suction)
    fs.connect(k.discharge, m.branch, draw_as_recycle=True)
    fs.connect(cs, c.shell_in)
    fs.connect(c.shell_out, cr)
    _loops(fs, ("F", 201, feed, feed), ("L", 202, s, liq), ("P", 203, s, purge))
    fs.add_instrument("TI", 204, sensing=r)
    return fs


def three_phase() -> P.Flowsheet:
    """Build a three-phase separator with four loops.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Three-phase separator")
    f, g, o, w = _flags(fs, "<Well Fluids", ">Gas", ">Oil", ">Produced Water")
    s = fs.add(P.ThreePhaseSeparator("V-301"))
    p = fs.add(P.Pump("P-301"))
    feed = fs.connect(f, s.feed)
    gas = fs.connect(s.vapor, g)
    fs.connect(s.liquid, p.suction)
    oil = fs.connect(p.discharge, o)
    wat = fs.connect(s.water, w)
    _loops(fs, ("P", 301, s, gas), ("L", 302, s, oil), ("L", 303, s, wat), ("F", 304, feed, feed))
    return fs


def tank_farm() -> P.Flowsheet:
    """Build three tanks filled and drained in parallel.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Tank farm")
    f, o = _flags(fs, "<Import", ">Export")
    sp, mx = fs.add(P.Splitter("SP-1", n_outlets=3)), fs.add(P.Mixer("MX-1", n_inlets=3))
    p = fs.add(P.Pump("P-401"))
    fs.connect(f, sp.inlet)
    for i in range(3):
        tk = fs.add(P.Tank(f"TK-40{i + 1}"))
        a, b = fs.connect(sp.outlets[i], tk.inlet), fs.connect(tk.outlet, mx.inlets[i])
        fs.add(P.Valve(f"XV-4{i}1", variant="ball", actuator="motor"), on=a)
        fs.add(P.Valve(f"HV-4{i}2", variant="gate"), on=b)
        fs.add_instrument("LI", 410 + i, sensing=tk)
    fs.connect(mx.outlet, p.suction)
    out = fs.connect(p.discharge, o)
    _loops(fs, ("F", 401, out, out))
    return fs


def filters() -> P.Flowsheet:
    """Build four membrane skids between a feed and two product headers.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Membrane skids")
    f, pe, co = _flags(fs, "<Feed", ">Permeate", ">Concentrate")
    p, sp = fs.add(P.Pump("P-501")), fs.add(P.Splitter("SP-1", n_outlets=4))
    mp, mc = fs.add(P.Mixer("MX-1", n_inlets=4)), fs.add(P.Mixer("MX-2", n_inlets=4))
    fs.connect(f, p.suction)
    fs.connect(p.discharge, sp.inlet)
    for i in range(4):
        m = fs.add(P.MembraneModule(f"M-50{i + 1}"))
        a = fs.connect(sp.outlets[i], m.feed)
        fs.add(P.Valve(f"HV-5{i}1", variant="gate"), on=a)
        fs.connect(m.permeate, mp.inlets[i])
        fs.connect(m.concentrate, mc.inlets[i])
    fs.connect(mp.outlet, pe)
    con = fs.connect(mc.outlet, co)
    _loops(fs, ("P", 501, con, con))
    return fs


def utility_headers() -> P.Flowsheet:
    """Build four coolers in series on cooling water headers.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Utility headers")
    f, o, cs, cr = _flags(fs, "<Feed", ">Product", "<CWS", ">CWR")
    prev, supply, returned = f, cs, None
    for i in range(4):
        e, v = fs.add(P.ShellAndTubeExchanger(f"E-60{i + 1}")), fs.add(P.Vessel(f"V-60{i + 1}"))
        fs.connect(prev, e.tube_in)
        fs.connect(e.tube_out, v.inlet)
        prev = v.outlet
        fs.add_instrument("TI", 610 + i, sensing=e.tube_out.stream)
        if i < 3:
            a = fs.add(P.Tee())
            fs.connect(supply, a.inlet)
            fs.connect(a.branch, e.shell_in)
            supply = a.outlet
        else:
            fs.connect(supply, e.shell_in)
        if returned is None:
            returned = e.shell_out
        else:
            b = fs.add(P.Tee(branch="inlet"))
            fs.connect(returned, b.inlet)
            fs.connect(e.shell_out, b.branch)
            returned = b.outlet
    fs.connect(prev, o)
    assert returned is not None
    fs.connect(returned, cr)
    return fs


def grinding() -> P.Flowsheet:
    """Build a mill closed by a hydrocyclone.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Grinding circuit")
    f, w, o = _flags(fs, "<Crushed Ore", "<Process Water", ">To Flotation")
    b, cv = fs.add(P.Silo("BN-701")), fs.add(P.Conveyor("CV-701"))
    m, su = fs.add(P.BallMill("ML-701")), fs.add(P.Tank("SU-701", inputs=2))
    p, c = fs.add(P.Pump("P-701")), fs.add(P.Cyclone("CY-701"))
    mx = fs.add(P.Mixer("MX-1", n_inlets=2))
    fs.connect(f, b.feed)
    fs.connect(b.discharge, cv.feed)
    fs.connect(cv.discharge, mx.inlets[0])
    fs.connect(mx.outlet, m.feed)
    fs.connect(m.discharge, su.inlets[0])
    wat = fs.connect(w, su.inlets[1])
    fs.connect(su.outlet, p.suction)
    d = fs.connect(p.discharge, c.feed)
    fs.connect(c.underflow, mx.inlets[1], draw_as_recycle=True)
    fs.connect(c.overflow, o)
    _loops(fs, ("L", 701, su, wat))
    fs.add_instrument("DI", 702, sensing=d)
    fs.add_instrument("PI", 703, sensing=d)
    return fs


def two_columns() -> P.Flowsheet:
    """Build two columns in series with a solvent recycle.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Extractive distillation")
    f, mk, d1, d2 = _flags(fs, "<Azeotrope", "<Solvent Make-up", ">Ethanol", ">Water")
    m, pr = fs.add(P.Mixer("M-303", n_inlets=2)), fs.add(P.Pump("P-301"))
    fs.connect(mk, m.inlets[0])
    prev = None
    for i, d in ((1, d1), (2, d2)):
        c = fs.add(P.DistillationColumn(f"T-30{i}", n_feeds=3 - i))
        e = fs.add(P.Condenser(f"E-3{i}1"))
        v = fs.add(P.Vessel(f"V-30{i}", variant="horizontal"))
        k = fs.add(P.KettleReboiler(f"E-3{i}2"))
        t = fs.add(P.Tee())
        if prev is None:
            fs.connect(m.outlet, c.feeds[0])
            fs.connect(f, c.feeds[1])
        else:
            fs.connect(prev.bottoms, c.feed)
        fs.connect(c.overhead, e.shell_in)
        fs.connect(e.shell_out, v.inlet)
        fs.connect(v.outlet, t.inlet)
        fs.connect(t.outlet, d)
        fs.connect(t.branch, c.reflux_in, draw_as_recycle=True)
        fs.connect(c.bottoms, k.shell_in)
        fs.connect(k.shell_out, c.boilup_in, draw_as_recycle=True)
        prev = k
    fs.connect(k.bottoms, pr.suction)
    fs.connect(pr.discharge, m.inlets[1], draw_as_recycle=True)
    return fs


def recycle_make_up() -> P.Flowsheet:
    """Build a reactor and column with bottoms recycled through a make-up mixer.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Unreacted recycle")
    f, mk, d, b = _flags(fs, "<Feed", "<Catalyst Make-up", ">Lights", ">Heavies")
    m, r = fs.add(P.Mixer("M-901", n_inlets=2)), fs.add(P.Reactor("R-901"))
    c, e = fs.add(P.DistillationColumn("T-901")), fs.add(P.Condenser("E-901"))
    v = fs.add(P.Vessel("V-901", variant="horizontal"))
    k, t, bl = fs.add(P.KettleReboiler("E-902")), fs.add(P.Tee()), fs.add(P.Tee())
    p, n = fs.add(P.Pump("P-901")), fs.add(P.Mixer("M-902", n_inlets=2))
    fs.connect(f, m.inlets[0])
    fs.connect(m.outlet, r.feed)
    fs.connect(r.outlet, c.feed)
    fs.connect(c.overhead, e.shell_in)
    fs.connect(e.shell_out, v.inlet)
    fs.connect(v.outlet, t.inlet)
    fs.connect(t.outlet, d)
    fs.connect(t.branch, c.reflux_in, draw_as_recycle=True)
    fs.connect(c.bottoms, k.shell_in)
    fs.connect(k.shell_out, c.boilup_in, draw_as_recycle=True)
    fs.connect(k.bottoms, bl.inlet)
    fs.connect(bl.outlet, b)
    fs.connect(bl.branch, p.suction)
    fs.connect(p.discharge, n.inlets[0], draw_as_recycle=True)
    fs.connect(mk, n.inlets[1])
    ret = fs.connect(n.outlet, m.inlets[1], draw_as_recycle=True)
    fs.add(P.ControlValve("FV-901"), on=ret)
    return fs


def relief_drum() -> P.Flowsheet:
    """Build a surge drum with a relief valve, a drain and a pump.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Surge drum")
    f, o, fl, dr = _flags(fs, "<Feed", ">Product", ">Flare", ">Drain")
    v, p = fs.add(P.Vessel("V-801")), fs.add(P.Pump("P-801"))
    psv = fs.add(P.ReliefValve("PSV-801"))
    fs.connect(f, v.inlet)
    fs.connect(v.relief, psv.inlet)
    fs.connect(psv.outlet, fl)
    d = fs.connect(v.drain, dr)
    fs.add(P.Valve("HV-801", variant="gate"), on=d)
    fs.connect(v.outlet, p.suction)
    out = fs.connect(p.discharge, o)
    _loops(fs, ("L", 801, v, out))
    fs.add_instrument("PI", 802, sensing=v)
    return fs


def foot_valve() -> P.Flowsheet:
    """Build an open tank with a foot valve ahead of its pump.

    Returns
    -------
    pandid.Flowsheet
        The sheet, not laid out.
    """
    fs = P.Flowsheet("Rainwater sump")
    f, o = _flags(fs, "<Rain", ">Out")
    tk, p = fs.add(P.Tank("TK-1", variant="open_top")), fs.add(P.CentrifugalPump("P-1"))
    v = fs.add(P.CheckValve("FV-1", variant="foot"))
    fs.connect(f, tk.inlet)
    fs.connect(tk.outlet, v.inlet)
    fs.connect(v.outlet, p.suction)
    fs.connect(p.discharge, o)
    return fs


#: Builder of each sheet by name.
SHEETS = {
    "simple_cooler": simple_cooler,
    "heater": heater,
    "relief_drum": relief_drum,
    "pump_spare": pump_spare,
    "column_plain": partial(column, controls=False),
    "column": column,
    "exchanger_train": exchanger_train,
    "reactor_recycle": reactor_recycle,
    "three_phase": three_phase,
    "tank_farm": tank_farm,
    "filters": filters,
    "utility_headers": utility_headers,
    "grinding": grinding,
    "two_columns": two_columns,
    "recycle_make_up": recycle_make_up,
    "foot_valve": foot_valve,
}
