"""Testability check and bring-up measurement sheet (``testability-check``).

Given a KiCad XML netlist (or an imported ``partspec.circuit/v1`` circuit) and a
short declaration of ground, power rails and key signals, this checks that each
declared net can be reached with a probe and expands a deterministic two-step
bring-up sheet: unpowered resistance to ground, then rail voltages from the
input rail downstream.  No model is involved; the sheet is a template filled by
the person at the bench, and its readings can go straight into
``engineering-log.jsonl``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, TypeGuard

from kicad_partspec.findings import FAIL, WARN, Finding, counts, overall_status
from kicad_partspec.netlist import Netlist, passive_value

SCHEMA = "partspec.testability/v1"
_TEST_POINT_FOOTPRINT = re.compile(r"(^TestPoint:)|(^|:)TestPoint|SolderWirePad", re.IGNORECASE)
_BREAK_PREFIXES = ("JP", "SJ")


@dataclass
class Board:
    """The parts of a design this check needs: footprints, values and nets by physical pin."""

    footprints: dict[str, str] = field(default_factory=dict)
    values: dict[str, str] = field(default_factory=dict)
    zero_ohm: set[str] = field(default_factory=set)
    nets: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def from_netlist(cls, netlist: Netlist) -> Board:
        board = cls()
        for item in netlist.components:
            board.footprints[item.ref] = item.footprint
            board.values[item.ref] = item.value
            if _ref_prefix(item.ref) == "R" and _is_zero(item.value):
                board.zero_ohm.add(item.ref)
        for net in netlist.nets:
            board.nets[net.name] = [f"{node.ref}.{node.pin}" for node in net.nodes]
        return board

    @classmethod
    def from_circuit(cls, circuit: Any) -> tuple[Board | None, list[Finding]]:
        board = cls()
        if not isinstance(circuit, dict) or circuit.get("schema") != "partspec.circuit/v1":
            return None, [Finding("testability.circuit", FAIL, "pass a partspec.circuit/v1 document")]
        for component in circuit.get("components") or []:
            if not isinstance(component, dict) or not isinstance(component.get("ref"), str):
                return None, [Finding("testability.circuit", FAIL, "each circuit component needs a ref")]
            ref = component["ref"]
            board.footprints[ref] = str(component.get("netlist_footprint", ""))
            board.values[ref] = str(component.get("netlist_value", ""))
            resistance = component.get("resistance_ohm")
            if component.get("kind") == "resistor" and isinstance(resistance, (int, float)) and resistance == 0:
                board.zero_ohm.add(ref)
        for net in circuit.get("nets") or []:
            if (
                not isinstance(net, dict)
                or not isinstance(net.get("name"), str)
                or not isinstance(net.get("pins"), list)
            ):
                return None, [Finding("testability.circuit", FAIL, "each circuit net needs a name and pins")]
            board.nets[net["name"]] = [str(pin) for pin in net["pins"]]
        return board, []

    def pins_of(self, ref: str) -> dict[str, str]:
        """Pin of ``ref`` to the net it sits on."""
        return {pin: name for name, pins in self.nets.items() for pin in pins if pin.split(".", 1)[0] == ref}


def _ref_prefix(ref: str) -> str:
    match = re.match(r"[A-Za-z_]+", ref)
    return match.group(0).upper() if match else ""


def _is_zero(value: str) -> bool:
    try:
        return passive_value(value, "resistor") == 0
    except ValueError:
        return False


def slug(net: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", net.lower()).strip("_") or "net"


def _number(value: Any) -> TypeGuard[float]:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def testability_check(config: Any, board: Board) -> dict[str, Any]:
    findings: list[Finding] = []

    def add(code: str, status: str, message: str, path: str = "", **values: Any) -> None:
        findings.append(Finding(f"testability.{code}", status, message, path=path, **values))

    if not isinstance(config, dict) or config.get("schema") != SCHEMA:
        add("schema", FAIL, f"use a JSON object with schema {SCHEMA}, ground, rails and optional signals")
        return _report(findings, {}, None)
    prefixes = config.get("test_point_prefixes", ["TP"])
    access = config.get("access_points", [])
    ground = config.get("ground")
    rails = config.get("rails")
    signals = config.get("signals", [])
    if not isinstance(prefixes, list) or not all(isinstance(item, str) and item for item in prefixes):
        add(
            "schema",
            FAIL,
            'test_point_prefixes must be a list of reference prefixes such as ["TP"]',
            "test_point_prefixes",
        )
        prefixes = ["TP"]
    if not isinstance(access, list) or not all(isinstance(item, str) for item in access):
        add(
            "schema",
            FAIL,
            'access_points must be a list of reachable ref.pin terminals such as "J1.3"',
            "access_points",
        )
        access = []
    if not isinstance(ground, str) or not ground.strip():
        add("schema", FAIL, 'ground must name the ground net, such as "GND"', "ground")
        return _report(findings, {}, None)
    if not isinstance(rails, list) or not rails:
        add("schema", FAIL, "rails must list each power rail as {net, min_v, max_v, from?, isolate?}", "rails")
        return _report(findings, {}, None)
    if not isinstance(signals, list) or not all(isinstance(item, str) and item for item in signals):
        add("schema", FAIL, "signals must be a list of net names", "signals")
        signals = []

    known = {pin for pins in board.nets.values() for pin in pins}
    for point in access:
        if point not in known:
            add(
                "access_point",
                FAIL,
                f"access point {point} is not a connected terminal in the netlist; use ref.pin "
                "with the physical pin number.",
                "access_points",
                actual=point,
            )
    upper_prefixes = {item.upper() for item in prefixes}

    def probes(net: str) -> list[str]:
        found = []
        for pin in board.nets.get(net, []):
            ref = pin.split(".", 1)[0]
            if (
                _ref_prefix(ref) in upper_prefixes
                or _TEST_POINT_FOOTPRINT.search(board.footprints.get(ref, ""))
                or pin in access
            ):
                found.append(pin)
        return sorted(found, key=lambda pin: (_ref_prefix(pin) not in upper_prefixes, pin))

    nets_report: dict[str, Any] = {}

    def reach(net: str, role: str, missing_status: str) -> str | None:
        if net not in board.nets:
            add(
                "net_missing",
                FAIL,
                f"{role} net {net!r} is not in the netlist; check the name (it is case "
                "sensitive) or export the netlist again.",
                net,
            )
            nets_report[net] = {"role": role, "present": False, "probes": []}
            return None
        found = probes(net)
        nets_report[net] = {"role": role, "present": True, "probes": found}
        if not found:
            add(
                "no_test_point",
                missing_status,
                f"{role} net {net} has no test point; add a TP pad or register a "
                "reachable connector pin in access_points so it can be probed on the bench.",
                net,
            )
            return None
        return found[0]

    ground_probe = reach(ground, "ground", FAIL)
    declared: dict[str, dict[str, Any]] = {}
    for index, rail in enumerate(rails):
        path = f"rails[{index}]"
        if not isinstance(rail, dict) or not isinstance(rail.get("net"), str) or not rail["net"].strip():
            add("schema", FAIL, "each rail needs a net name", path)
            continue
        net = rail["net"]
        if net in declared or net == ground:
            add("schema", FAIL, f"rail {net} is declared twice or is the ground net", path)
            continue
        low, high = rail.get("min_v"), rail.get("max_v")
        if not _number(low) or not _number(high) or low > high:
            add(
                "rail_limits",
                FAIL,
                f"rail {net} needs numeric min_v <= max_v for the voltage step",
                path,
                actual={"min_v": low, "max_v": high},
            )
        if "min_resistance_ohm" in rail and (not _number(rail["min_resistance_ohm"]) or rail["min_resistance_ohm"] < 0):
            add("schema", FAIL, f"rail {net} min_resistance_ohm must be a non-negative number", path)
        if "isolate" in rail and not isinstance(rail["isolate"], bool):
            add("schema", FAIL, f"rail {net} isolate must be true or false", path)
        declared[net] = rail
    for net, rail in declared.items():
        upstream = rail.get("from")
        if upstream is not None and upstream not in declared:
            add(
                "rail_from",
                FAIL,
                f"rail {net} comes from {upstream!r}, which is not a declared rail; declare it or remove from.",
                net,
                actual=upstream,
            )
    probe_of = {net: reach(net, "rail", FAIL) for net in declared}
    for net in signals:
        if net in declared or net == ground:
            add("schema", FAIL, f"{net} is declared as both a signal and a rail or ground", "signals")
            continue
        reach(net, "signal", WARN)

    breaks: dict[str, str | None] = {}
    for net, rail in declared.items():
        if rail.get("isolate") is not True or net not in board.nets:
            continue
        found = None
        for pin in board.nets[net]:
            ref = pin.split(".", 1)[0]
            if not (_ref_prefix(ref) in _BREAK_PREFIXES or ref in board.zero_ohm):
                continue
            others = {name for name in board.pins_of(ref).values() if name != net}
            if len(board.pins_of(ref)) == 2 and others and ground not in others:
                found = ref
                break
        breaks[net] = found
        if found is None:
            add(
                "no_break_point",
                FAIL,
                f"rail {net} is declared isolate but no jumper (JP/SJ) or 0 ohm resistor "
                "sits in series with it; add one to measure its current or cut it off while debugging.",
                net,
            )

    order = _power_order(declared, findings)
    sheet = None
    if order is not None:
        sheet = _sheet(ground, ground_probe, declared, order, probe_of, breaks)
    return _report(findings, nets_report, sheet)


def _power_order(declared: dict[str, dict[str, Any]], findings: list[Finding]) -> list[str] | None:
    """Rails from input to load, keeping declaration order among peers; None on a cycle."""
    order: list[str] = []
    remaining = list(declared)
    while remaining:
        ready = [
            net
            for net in remaining
            if declared[net].get("from") is None
            or declared[net].get("from") in order
            or declared[net].get("from") not in declared
        ]
        if not ready:
            findings.append(
                Finding(
                    "testability.rail_cycle",
                    FAIL,
                    f"rails {', '.join(remaining)} feed each other through from; the power tree must "
                    "start at an input rail.",
                    actual=remaining,
                )
            )
            return None
        order.extend(ready)
        remaining = [net for net in remaining if net not in ready]
    return order


def _sheet(
    ground: str,
    ground_probe: str | None,
    declared: dict[str, dict[str, Any]],
    order: list[str],
    probe_of: dict[str, str | None],
    breaks: dict[str, str | None],
) -> dict[str, Any]:
    resistance = []
    voltage = []
    for index, net in enumerate(order, start=1):
        rail = declared[net]
        expect: dict[str, Any] = {"short_to_ground": False}
        if "min_resistance_ohm" in rail:
            expect["min_ohm"] = rail["min_resistance_ohm"]
        resistance.append(
            {
                "id": f"1.{index}",
                "net": net,
                "probe_pos": probe_of.get(net),
                "probe_neg": ground_probe,
                "expect": expect,
                "log_key": f"resistance_{slug(net)}_{slug(ground)}_ohm",
                "measured": None,
            }
        )
        item: dict[str, Any] = {
            "id": f"2.{index}",
            "net": net,
            "from": rail.get("from"),
            "probe_pos": probe_of.get(net),
            "probe_neg": ground_probe,
            "expect": {"min_v": rail.get("min_v"), "max_v": rail.get("max_v")},
            "log_key": f"rail_{slug(net)}_v",
            "measured": None,
        }
        if "nominal_v" in rail:
            item["expect"]["nominal_v"] = rail["nominal_v"]
        if net in breaks:
            item["break_point"] = breaks[net]
        voltage.append(item)
    return {
        "schema": "partspec.bringup-sheet/v1",
        "ground": {"net": ground, "probe": ground_probe},
        "steps": [
            {
                "step": 1,
                "mode": "resistance",
                "power": "off",
                "title": "Unpowered: resistance or continuity from each rail to ground",
                "items": resistance,
            },
            {
                "step": 2,
                "mode": "dc_voltage",
                "power": "on",
                "title": "Powered in stages: rail voltage, input rail first",
                "items": voltage,
            },
        ],
    }


def _report(findings: list[Finding], nets: dict[str, Any], sheet: dict[str, Any] | None) -> dict[str, Any]:
    status = overall_status(findings)
    return {
        "schema": "partspec.testability-check/v1",
        "status": status,
        "passed": status in ("pass", "warn"),
        "counts": counts(findings),
        "findings": [item.to_dict() for item in findings],
        "nets": nets,
        "sheet": sheet,
        "coverage": {
            "netlist_test_points": "checked" if nets else "not_run",
            "pcb_probe_access": "not_run",
            "physical_measurement": "not_run",
        },
    }


def sheet_markdown(sheet: dict[str, Any]) -> str:
    """The bring-up sheet as a Markdown table to print or fill in at the bench."""
    lines = [
        "# Bring-up measurement sheet",
        "",
        f"Ground: {sheet['ground']['net']} at {sheet['ground']['probe'] or '(no test point)'}",
        "",
    ]
    for step in sheet["steps"]:
        lines += [
            f"## Step {step['step']}: {step['title']}",
            "",
            f"Power: {step['power']}",
            "",
            "| # | Net | + probe | - probe | Expected | Measured |",
            "|---|---|---|---|---|---|",
        ]
        for item in step["items"]:
            expect = item["expect"]
            if step["mode"] == "resistance":
                wanted = "not shorted" + (f", >= {expect['min_ohm']:g} ohm" if "min_ohm" in expect else "")
            else:
                wanted = f"{expect['min_v']} to {expect['max_v']} V"
                if item.get("break_point"):
                    wanted += f" (break point {item['break_point']})"
            measured = "" if item["measured"] is None else str(item["measured"])
            lines.append(
                f"| {item['id']} | {item['net']} | {item['probe_pos'] or '(none)'} | "
                f"{item['probe_neg'] or '(none)'} | {wanted} | {measured} |"
            )
        lines.append("")
    return "\n".join(lines)


def sheet_readings(sheet: Any) -> dict[str, Any]:
    """Readings filled into a bring-up sheet, keyed by ``log_key``; unfilled items are left out."""
    if not isinstance(sheet, dict) or sheet.get("schema") != "partspec.bringup-sheet/v1":
        raise ValueError("pass a partspec.bringup-sheet/v1 document produced by testability-check")
    readings: dict[str, Any] = {}
    for step in sheet.get("steps") or []:
        for item in step.get("items") or []:
            if isinstance(item, dict) and item.get("measured") is not None:
                readings[str(item["log_key"])] = item["measured"]
    if not readings:
        raise ValueError("the sheet has no measured values; fill in measured before logging it")
    return readings
