---
name: partspec
description: Deterministic checks for a KiCad design made at JLCPCB - BOM/CPL/netlist consistency before ordering, test points and a bring-up measurement sheet, datasheet quote verification, physical-pin circuit checks, KiCad ERC/DRC, and the engineering-log.jsonl of decisions, orders and measurements. Use when preparing a JLCPCB order, planning board bring-up, recording what was ordered or measured, or proving a datasheet value.
---

# PartSpec: checks around a KiCad + JLCPCB board

These tools run deterministic code. They do not replace reading the datasheet or the person at the bench, and they
do not contact JLCPCB or LCSC. Every report has `status` in `pass | fail | warn | not_run`; a check whose tool is
missing is `not_run`. Never describe `not_run` as passed, and never turn off a check to make a report pass.

Each MCP tool has a CLI twin (`kicad-partspec <command>`); both print the same JSON.

## Before ordering

1. Export the JLCPCB BOM and CPL (for example with the Bouni `kicad-jlcpcb-tools` plugin) and the XML netlist
   (`kicad-cli sch export netlist --format kicadxml`).
2. Run `partspec_jlc_check` with all three. Fix every `fail`. Read each `warn`: a part listed as `not_assembled` is
   hand-soldered unless it gets an LCSC number.
3. Go through `polarity_review_items` with the person on the JLCPCB DFM preview: pin 1 and polarity of each item.
   That step is theirs; the tool only lists the rotation and layer.
4. If `kicad-cli` is installed, run `partspec_erc_drc` on the schematic and board.

## Planning bring-up

1. Write a `partspec.testability/v1` declaration: `ground`, `rails` (`net`, `min_v`, `max_v`, optional `from`,
   `nominal_v`, `isolate`, `min_resistance_ohm`), `signals`, and `access_points` for connector pins that can be
   probed.
2. Run `partspec_testability_check` with the netlist. Add test points or break points for the findings before
   ordering; it is cheaper than debugging a board without them.
3. Save the sheet (`sheet_out`, `markdown_out`) for the bench. The person fills in `measured`.

## Recording facts

Use `partspec_log_append` (or `kicad-partspec log add-decision | add-order | add-obs`) to append to
`engineering-log.jsonl` in the hardware project directory:

- a `decision` when a design choice is fixed, with the files it rests on as `artifacts` and an honest `basis`
  (`model_claim_only` when nothing but a model said so);
- an `order` when the person places it, with `units` naming each physical board;
- an `observation` for readings on one unit, or `kicad-partspec log add-obs --sheet` with a filled sheet.

Write objective facts only: no summaries, lessons or commentary. Line numbers are addresses; never edit earlier lines.
Run `partspec_log_verify` after editing anything by hand.

## Datasheet facts and wiring

- `partspec_prepare` indexes every PDF page; `partspec_read_pages` returns selected pages as text and images for
  pin diagrams and application circuits. Page numbers are PDF page indexes from 1.
- Give important values a `{page, quote}` with the quote copied from the page, then run `partspec_quote_check`. A
  matching quote proves the text is on the page, not that it belongs to the pin or condition you attached it to.
- For wiring, bind netlist parts to minimal pin tables (`{mpn, lcsc?, pins: [{number, name, electrical_type,
  source?}]}`) in a `partspec.circuit-import/v1` manifest and run `partspec_circuit_import`. Supply tolerances and
  voltage ratings; the tool does not guess them.
