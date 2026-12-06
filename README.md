# kicad-partspec

**Pre-alpha.** A thin, deterministic tool layer between a coding agent (Claude Code, Codex, pi) and a KiCad design
that is made at JLCPCB with LCSC parts.

It does the things a model cannot make up, however capable it gets:

- **Before ordering:** check the JLCPCB BOM and CPL against the KiCad netlist (`jlc-check`).
- **Before the board arrives:** check that every rail and key signal can be probed, and expand a bring-up
  measurement sheet (`testability-check`).
- **Against the source:** prove that a quoted datasheet value is printed on the cited PDF page (`quote-check`), and
  check wiring by physical pin (`circuit-import`, `circuit-check`).
- **Across board revisions:** keep an append-only `engineering-log.jsonl` of decisions, orders and measurements on
  each physical board (`log`). Its line format is the same as in the sibling project
  [w23x0/cad](https://github.com/w23x0/cad).

It does not call a model API, scrape LCSC, place orders, route boards or write summaries. Every report says `pass`,
`fail`, `warn` or `not_run`; a check whose tool is missing (`kicad-cli`, `pdftotext`, `pdftoppm`) is `not_run`, never
`pass`.

## Install

Python 3.10 or later. From this checkout:

```bash
pip install -e ".[mcp,pdf]"
```

The CLI uses only the standard library. The `mcp` extra adds the MCP server, `pdf` adds Pillow for page images.
Optional external tools: Poppler (`pdftotext`, `pdftoppm`; `apt install poppler-utils`) for PDF commands and KiCad 8
or later (`kicad-cli`) for ERC, DRC and library loading.

## Commands

Every command prints one JSON report. Exit code 0 means no `fail` finding, 1 means a check failed or could not run,
2 means an input file could not be read. Try them on the files in `examples/`:

```bash
kicad-partspec jlc-check --bom examples/jlc/bom.csv --cpl examples/jlc/cpl.csv --netlist examples/board.net
kicad-partspec testability-check examples/testability.json --netlist examples/board.net --markdown-out sheet.md
kicad-partspec circuit-import examples/circuit-import.json
kicad-partspec log verify --log examples/engineering-log.jsonl --check-files
```

| Command | Input | What it checks or produces |
|---|---|---|
| `jlc-check` | JLCPCB BOM CSV, CPL CSV, optional KiCad XML netlist | LCSC numbers on every placed part; designators one-to-one across netlist, BOM and CPL (DNP parts not placed); passive size codes consistent between footprints; split or unmerged part numbers; unique LCSC count; `polarity_review_items` with CPL rotation and layer to compare with the JLCPCB DFM preview |
| `testability-check` | `partspec.testability/v1` declaration, netlist or imported circuit | Test points on ground, each rail and each key signal; a jumper or 0 Ω break point on rails marked `isolate`; a two-step bring-up sheet (unpowered resistance to ground, then rail voltages from the input rail down) as JSON and Markdown |
| `circuit-import` | XML netlist and per-reference bindings | Binds parts to minimal pin tables (`mpn`, `lcsc?`, `pins: [{number, name, electrical_type, source?}]`) or passive values, keeps DNP and no-connect markers, then runs `circuit-check` |
| `circuit-check` | `partspec.circuit/v1` | Unwired and no-connect pins, multiple outputs on a net, `same_net`, `separate_nets`, capacitance with tolerance and DNP taken into account, voltage ratings |
| `quote-check` | any JSON with `{page, quote}` objects, or a log, and the PDF | Each quote is printed on its PDF page (`pdftotext -layout`); optional SHA-256 pin to one file |
| `prepare`, `read-pages` | datasheet PDF | Text of every page, topic hints, bounded previews; selected pages as text and images, optionally cropped |
| `erc-drc` | `.kicad_sch`, `.kicad_pcb`, libraries | KiCad ERC, DRC (with optional schematic parity) and library loading through `kicad-cli` JSON reports |
| `log add-decision`, `add-order`, `add-obs`, `verify` | `engineering-log.jsonl` | Validated append of one event; verification of every line, line reference and (optionally) artifact hash |

`jlc-check` reads files only: LCSC stock, price and the DFM preview stay `not_run` in its coverage. The LCSC numbers
in `examples/` are illustrative; look parts up yourself before ordering.

## engineering-log.jsonl

One UTF-8 JSON object per line, appended and never rewritten, addressed by 1-based line number. Common fields: `ts`
(ISO-8601 with a time zone), `domain` (`pcb` or `cad`) and `kind`:

- `decision`: `commit`, `artifacts` (`[{path, sha256}]`), `fact`, `basis` (`spec`, `datasheet_quote`, `calculation`,
  `simulation`, `measurement`, `model_claim_only`), optional `origin` and `source_ref`.
- `order`: `vendor`, `process` (`pcb_smt`, `pcb_bare`, `3dp_fdm`, `3dp_sla`, `3dp_sls`, `cnc`), `decision_line`,
  `order_ref`, `units`, `params`.
- `observation`: `target_line`, `unit` (one of the order's units), `measured`, optional `rework` and `evidence`.

The log holds objective facts and pointers only. `log add-*` refuses unknown fields; `log verify` reports them as
warnings so lines written by other tools with extra keys still verify. A filled-in bring-up sheet becomes an
observation with `log add-obs --sheet sheet.json`.

## MCP server

`kicad-partspec-mcp` serves the same operations over stdio (`partspec_jlc_check`, `partspec_testability_check`,
`partspec_circuit_import`, `partspec_circuit_check`, `partspec_quote_check`, `partspec_prepare`,
`partspec_read_pages`, `partspec_erc_drc`, `partspec_log_append`, `partspec_log_verify`). Paths are confined to
`PARTSPEC_WORKSPACE` (default: the working directory); tools that write only create new files. The repository is also a
Claude Code plugin with the skill in `skills/partspec/SKILL.md`.

## Development

```bash
pip install -e ".[dev,pdf]"
pytest
ruff check src tests && ruff format --check src tests
mypy src
python -m build && twine check --strict dist/*
```

The datasheet-extraction direction before December 2026 is kept under the git tag
`archive/datasheet-partspec-2026-11`.

## License

MIT
