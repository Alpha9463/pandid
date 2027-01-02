# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Most sheets without pins draw differently from 0.2.0.

### Added

- Drivers: `Motor`, `Generator`, `Gearbox` and `DieselEngine`, joined to a
  machine with `fs.connect(motor.shaft, pump.drive)`.
- New equipment:
  - vessels and storage: `Silo`, `Bunker`, `Stockpile`, `BootedDrum`,
    `ThreePhaseSeparator`, `Deaerator`, `JacketedReactor`, and flat-roofed and
    open-topped tanks;
  - solids and separation: ball, rod, SAG and AG mills, `FlotationCell`,
    `MixerSettler`, `ExtractionColumn`, `Crystallizer`, `MembraneModule`;
  - pumps, fans and compressors: progressive cavity, reciprocating, diaphragm,
    lobe and vertical turbine pumps, `CentrifugalFan`, `AxialFan`,
    `ScrewCompressor`;
  - heating and piping: `CombustionChamber`, `ElectricHeater`, floating-head and
    coil-tube exchangers, `PigLauncher`, `PigReceiver`.
- Valves take any actuator on any body with a stem, as in
  `Valve("XV-101", variant="ball", actuator="piston")`, and `lock="LO"`, `"LC"`,
  `"CSO"` or `"CSC"`. `CheckValve` draws swing, lift, ball and other types.
- End fittings: `fs.add(BlindFlange(), on=vessel.in_2)`, and `Cap`, `Plug`,
  `HoseConnection` and `SamplePoint`. `PaddleBlind` and `PaddleSpacer` go in a
  line.
- Lines take `tracing=`, `insulated=` and `jacketed=`, and `line.mark()` draws a
  battery limit, limit of supply, tie-in or spec break.
- Instruments take `function=` for a function block, `taps=` for two process
  taps and `element=` for a thermowell, radar or similar. `FlowElement`
  adds magnetic, clamp-on ultrasonic, thermal mass, orifice, flume and weir types, and
  signals can be hydraulic or wireless.
- `fs.package()` frames a package unit.
- `fs.line_list()`, `fs.equipment_list()` and `fs.instrument_index()` return the
  sheet's schedules as rows.
- `Document([fs1, fs2]).validate()` checks a set of sheets against each other.
- A saved spec keeps the drawing, so a sheet read back draws as it was.
- Vessels draw manholes and sockets, and tanks and vessels take `agitator=`.
- `validate()` finds more: lines and tap lines through or along equipment,
  anything drawn over a note, pins not kept, and line numbers or stream data
  not drawn.

### Changed

- `Blower()` draws a fan instead of a compressor.
- `Fitting(variant="orifice")` draws the ISO 10628-2 orifice plate.
- A signal line needs no `kind=`: it is pneumatic to a valve with a diaphragm or
  piston actuator, or none drawn, and electric otherwise, so a loop on a motor or
  solenoid valve now draws an electric signal.
- A `Vessel` with a `width` or `height` keeps its heads, supports and nozzles
  their own size instead of stretching them. A size too small for them is refused.
- An inlet or outlet whose face you have not named can move to one that draws
  fewer bends, on pinned sheets too: on a `Tank`, `Vessel` or `Block`, and the
  feeds of a `Reactor`, `Column` or `Separator`. Hold it with
  `tank.nozzle("outlet", "S")`.
- `validate()` includes what the last render found, and names lines by the
  nozzles they join.

### Deprecated

These are removed in 0.4.0.

- `Valve` variants that name an actuator: `"control"`, `"butterfly_pneumatic"`,
  `"motor"`, `"solenoid"`, `"hydraulic"` and `"manual"`. Use `actuator=`, with
  `variant=` for the body. The first two become `"diaphragm"` and `"manual"`
  becomes `"handwheel"`.
- `normal_position="closed"` on a butterfly valve with a diaphragm actuator. Drop
  it, or give `fail="closed"`.
- `pandid.document.equipment_list()` and `type: equipment_list` in a spec. Use
  `equipment_table`.
- `duty` on `Reactor(variant="jacketed")`. Use `JacketedReactor`.
- Setting `variant` on a built valve, vessel, tank, filter, exchanger, reactor or
  separator. Build a new one.

### Removed

- The spellings deprecated in 0.2.0:
  - `at=` for a balloon's side on a unit, and `controller_at=`: use `face=` and
    `controller_face=`. In a spec saved by 0.1.x, change `at: N` to `face: N`.
  - `default_input_face()` and `default_output_face()`: use `inputs=` and
    `outputs=`, and read `input_faces` and `output_faces`.
  - `PLACES` and `LAYOUT_CONFIDENCE`: use `nozzle()` or `pin()`.
  - `routing.Router`: pass `fs.route()` any object with a `route(fs)` method.
  - `recover_exits` on `DefaultRouter`: drop it.
  - `Stream.line_components()`: read the stream's fields.

### Fixed

- Pinning a unit leaves the units around it in place as far as it can, and
  `pin(row=)` is kept across columns.
- A loop is always cut at its `draw_as_recycle` line, and wide sheets fold into
  bands less often.
- Balloons tap the line or equipment they measure, and keep off pipes, motors and
  other units.
- Lines make fewer needless turns and crossings, and keep clear of equipment.
- Valves on neighbouring lines, and foot valves ahead of a pump, overlap less
  often.
- Tags, fail letters and notes cover one another and the lines beside them less
  often.
- Trip, logic and interlock balloons draw their letters as well as their number.
- Drawing a sheet again keeps the drawing, unless it finds a better one.
- `on=` works on a recycle line, and `line.color` and `line.dasharray` style the
  whole line, valves and stations included.
- Calls that were silently ignored, such as `pump.suction = feed.outlet`, are
  refused.
- draw.io draws balloon bars and shared-display squares.

## [0.2.0] - 2026-11-05

Every sheet without pins draws differently from 0.1.5.

### Added

- Put a valve, fitting or control-valve station into a line with `on=`:
  `fs.add(Valve("HV-101"), on=line)`.
- `help(pandid)` is a short guide to drawing with pandid.
- `validate()` reports lines that touch units, arrowheads or nozzles, material
  that crosses from one side of an exchanger to the other, and misspelt
  symbol variants.
- Support for Python 3.15.

### Changed

- Equipment is laid out in columns that follow the flow, and `route()` no
  longer moves units.
- An in-line valve or fitting turns to run along its pipe.
- `pin(row=)` orders units down their column instead of naming a grid row.
- A balloon's side on a unit is set with `face=`; `at=` is only a position
  along a line.
- Many unit classes, such as `Feed`, `Valve`, `Vessel` and `Block`, take
  `width`, `height` and other options by keyword only.
- Error messages and `validate()` findings name the call that fixes them.
- The examples are numbered from 01 and show only the tables and boxes they
  need. The alumina refinery is drawn on three linked sheets.

### Deprecated

These are removed in 0.3.0.

- `at=` for a balloon's side on a unit. Use `face=`, and `controller_face=`
  for `controller_at=`.
- `default_input_face()` and `default_output_face()` on `Tank` and `Vessel`.
  Set faces with `inputs=` and `outputs=`, and read them from `input_faces`
  and `output_faces`.
- `PLACES` and `LAYOUT_CONFIDENCE` on a unit class. Use `nozzle()` or
  `pin(orientation=..., mirrored=...)`.
- `routing.Router`. Pass `fs.route()` any object with a `route(fs)` method.
- `DefaultRouter(recover_exits=)`. Use `DefaultRouter()`.
- `Stream.line_components()`. Read the stream's `size`, `service` and other
  fields directly.

### Removed

- The spellings deprecated in 0.1.3 and 0.1.4:
  - `Vessel(variant="legs")` and `"skirted"`: use `supports="leg"` and
    `"skirt"`.
  - `Reactor(variant="plain")` and `"mixing"`: use `internals="packing"` and
    `agitator="disc"`.
  - `Separator(variant="gravity")`, `"electrostatic"` and `"electromagnetic"`:
    use `characteristic=`.
  - `reflux_in`, `boilup_in`, `reboiler_duty` and `condenser_duty` on a
    `Column`: use `DistillationColumn`. Use `overhead` for `distillate`.
  - `DEFAULT_INPUT_FACE` and `DEFAULT_OUTPUT_FACE`: use `input_faces` and
    `output_faces`.
- `ControlLoop.variable`, `.number`, `.name`, `.tag()`, `.element()` and
  `.check()`. Use them on `ControlLoop.loop`.
- `Port.state`, `Port.side`, `Unit.params` and
  `pandid.document.location_reference`. Stream conditions stay on
  `Stream.state`.
- The `layout-search-*` warnings and the internal layout modules behind them.
- The ammonia loop example, which another example already covers.

### Fixed

- Parallel banks of equipment draw without crossing lines.
- Lines keep clear of unit bodies, arrowheads and tags, and a route set with
  `via()` keeps its points.
- A unit pinned to a row between two stacked units is drawn between them.
- A valve or fitting pinned with a turn and a mirror sits on its pipe with
  its inlet upstream.
- Balloons are tidier: tap lines leave the unit square, a balloon keeps off
  the line it taps, a controller stands beyond the valve it drives, and alarm
  letters keep off flange marks.
- Line numbers fit their plates, and tags fit their halos.
- Normally closed valves, expanders and thin symbol lines are drawn at the
  right weight.
- draw.io output matches the SVG more closely, and reports text that does not
  fit and crossings it cannot mark.
- A refused call leaves the sheet as it was.
- Bad values are refused with a clear error instead of drawing wrongly or
  crashing.
- Spec files accept numpy numbers, keep YAML values such as `0101` and `1:30`
  as text, refuse a key written twice, and round-trip a few more settings.
- Numbered nozzles such as `Mixer("M", n_inlets=3).in_3` pass mypy and
  pyright.

## [0.1.5] - 2026-08-26

### Fixed

- Process lines are drawn at the weight of the equipment they enter again,
  not twice as heavy.
- Stream-number diamonds are square and filled white, and their outline is no
  longer notched by the number.

### Changed

- A stream number in a diamond or circle reads upright on a vertical line.

## [0.1.4] - 2026-08-25

### Added

- `crossing_style` marks a crossing with a break (the default), a bridge or
  nothing.
- Stream numbers can sit in a diamond, circle or box.
- The stream table can be sized, or drawn on its own sheet with
  `show_stream_table="sheet"`.
- `diagram="bfd"` marks a sheet as a block flow diagram.
- `Evaporator`, `Thickener`, `Kiln` and `SteamTrap`.
- `Flowsheet.show()` takes the same options as `render()` and opens a window.
- `Port`, `Stream`, `TitleBlock` and the other documented types import from
  `pandid`.

### Changed

- `pin(port=...)` survives turning, mirroring or resizing the unit.
- `Column` is the general tower and `DistillationColumn` the distillation one.
- Valves, fittings and balloons are drawn lighter than equipment, and main
  process lines heavier.

### Fixed

- The steam trap drew the wrong symbol.
- Text is measured at its real width, so long tags are no longer cut short.
- A title-block value too long for its cell is reported instead of cut off.
- Options that were silently ignored now take effect or are refused.
- A refused `connect()` or render leaves the flowsheet unchanged.
- `validate()` checks the sheet last rendered.
- Fewer avoidable crossings.

## [0.1.3] - 2026-08-19

### Added

- Equipment shows what is inside it: agitators, internals, trays, supports and
  separation type.
- Plug-flow, packed-bed and fluidised-bed reactors.
- New equipment: `Crusher`, `Mill`, `Centrifuge`, `CrushingMachine`,
  `CoolingTower`, `VenturiScrubber`, `Elevator`, `Boiler`, `Stack`, `Flare`,
  screw conveyors and gas holders, and more dryer and cooling-tower drawings.
- Cake-forming filters draw their cake and wash nozzles.
- `pinned_x()` and `pinned_y()` give where a pinned unit or nozzle sits.
- `validate()` reports stretched symbols, missing boundary flows and diagonal
  routes.
- Five new examples.

### Changed

- `pin(x=, y=)` on a `Feed` or `Product` places its nozzle, not its corner.
  Pass `port=None` for the old behaviour.
- The default reactor is a stirred tank, and a `Column` is drawn bare until
  you say what is inside it.
- The stream table shows only the columns that carry something.
- Large sheets route and lay out much faster.

### Deprecated

- `Reactor(variant="mixing")` and `"plain"`, `Vessel(variant="legs")` and
  `"skirted"`, and `Separator(variant="gravity")`, `"electrostatic"` and
  `"electromagnetic"`. Use `agitator=`, `internals=`, `supports=` and
  `characteristic=`.

### Removed

- The spellings deprecated in 0.1.2:
  - `add_instrument(on=)`: use `sensing=`, `acting_on=` or `near=`.
  - `Instrument(variant="panel")` and `"aux"`: use `display="central"` and
    `"subsidiary"`.
  - `Valve(variant="pneumatic")`: use `variant="control"`.
  - `vapor` and `liquid` on dust separators: use `overflow` and `underflow`.

### Fixed

- Pins anywhere on the sheet are honoured, and `layout()` draws the same sheet
  every time.
- An edit made after a render shows in the next one.
- Composed units and balloons round-trip through a spec.
- Filter screens, packed-bed reactors and stirred vessels draw correctly.
- Zone borders letter their rows and number their columns.
- draw.io reports what it cannot draw.
- `pandid validate` takes `--diagram`.

### Security

- Text from a spec file is escaped, so it cannot put script into a drawing.

## [0.1.2] - 2026-08-05

### Added

- Export to editable draw.io with a `.drawio` path, which also opens the way
  to Visio.
- `render(connections="flanged")` marks flanged joints.
- `instrument.annotate(high=..., low=...)` writes alarm letters beside a
  controller.
- `fs.add_balloon(element)` gives a primary element and its balloon one tag.
- Control loops and stream numbers number themselves, from
  `loop_number_start=` and `stream_number_start=`.
- An instrument can take several signal lines.
- `Vessel` and `Tank` have `relief`, `drain` and `vent` nozzles.
- `validate()` reports nozzles that were asked for but left unconnected.
- Deprecated spellings warn, and `validate()` reports them.
- Every unit class imports from `pandid`.
- Rendered files record the pandid version that drew them.
- Two new examples: mineral dewatering and a tank farm.

### Changed

- `add_instrument()` takes `sensing=`, `acting_on=` or `near=` to say how a
  balloon relates to what it is placed against.
- `display=` sets where an instrument is read, separately from `variant=`.
- A control valve draws its actuator, and `Valve(actuator=)` sets it
  separately from the body.
- A tank fills through its shell by default.
- Dust separators name their nozzles `overflow` and `underflow`.

### Deprecated

- `add_instrument(on=)`, `Instrument(variant="panel")` and `"aux"`,
  `Valve(variant="pneumatic")`, and `vapor` and `liquid` on dust separators.

### Fixed

- Symbol bodies are opaque, so a shell no longer draws through its nozzles.
- A resized symbol keeps its line weight.
- Labels no longer cover the lines, marks and outlines beside them.
- A shared-display balloon draws its bar.
- draw.io files state their page, so draw.io no longer crops them, and their
  tables no longer clip their text.

## [0.1.1] - 2026-08-01

Sheets drawn on this version differ from 0.1.0, so compare a drawing before
reissuing it.

### Added

- `Block` draws block flow diagrams.
- `pandid.devices` adds 42 named equipment classes, such as `Cyclone` and
  `KettleReboiler`.
- Type checkers see every nozzle, and numbered nozzles come as tuples such as
  `Mixer.inlets`.
- `debug=True` draws the coordinate grid, pins and ports on the sheet.
- More `Vessel`, `Tank`, `Separator` and `Filter` drawings.
- `validate()` reports crowded nozzles and runs that are nearly level.
- Support for Python 3.14.

### Changed

- `pip install 'pandid[pdf]'` works with no system libraries. PDF and PNG
  lettering is Helvetica.
- The default separator is a plain vessel; the knock-out drum is
  `variant="knockout"`.

### Fixed

- PDF and PNG lettering is the right size and centred.
- Resized symbols keep their line weight, curved heads draw the right shape,
  and relief valves are full size.
- A line number away from its line gets a leader, and labels no longer hide
  symbols or lines.
- Instrument lines run at right angles and are drawn in the right style.
- A flipped condenser keeps its arrow direction.
- Column feeds land on the trayed section.

## [0.1.0] - 2026-07-28

First public release.

- Build a flowsheet from units with named nozzles and connect them; pandid
  lays out the equipment and routes the lines.
- Draw PFDs and P&IDs as SVG with no dependencies, or as PDF and PNG with an
  optional extra.
- 139 equipment symbols, instrument balloons, control loops, and line and
  stream numbers.
- Title blocks, zone borders, equipment lists, notes and legends.
- `validate()` reports problems on a sheet.
- Read and write flowsheets as JSON or YAML, and draw or check them with the
  `pandid` command.
- Licensed under the PolyForm Small Business License 1.0.0; the vendored
  symbols are Apache-2.0.

[Unreleased]: https://github.com/Alpha9463/pandid/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/Alpha9463/pandid/compare/v0.1.5...v0.2.0
[0.1.5]: https://github.com/Alpha9463/pandid/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/Alpha9463/pandid/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/Alpha9463/pandid/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/Alpha9463/pandid/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/Alpha9463/pandid/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/Alpha9463/pandid/releases/tag/v0.1.0
