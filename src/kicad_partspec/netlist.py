"""Read an exported KiCad XML netlist without invoking KiCad or guessing pins."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any
from xml.etree import ElementTree

from kicad_partspec.findings import FAIL, WARN, Finding, failed

MAX_NETLIST_BYTES = 16 * 1024 * 1024
_SCALE = {
    "": 1.0,
    "R": 1.0,
    "r": 1.0,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "m": 1e-3,
    "u": 1e-6,
    "U": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}
_FALSE = ("false", "no", "0")


def passive_value(text: str, kind: str) -> float:
    """Read complete EDA value labels, preserving the difference between m and M."""
    if not isinstance(text, str) or kind not in ("resistor", "capacitor"):
        raise ValueError("pass a resistor or capacitor value label")
    label = re.sub(r"\s+", "", text).replace("µ", "u").replace("μ", "u")
    if kind == "resistor":
        label = re.sub(r"(?:ohms?|Ω)$", "", label, flags=re.IGNORECASE)
        prefixes = "RrkKMmG"
    else:
        explicit_farads = label.endswith("F")
        if explicit_farads:
            label = label[:-1]
        prefixes = "muUnpf"
        if not explicit_farads and not any(prefix in label for prefix in prefixes):
            raise ValueError("a capacitor label needs a scale or F unit; supply capacitance_f when ambiguous")
    embedded = re.fullmatch(rf"(\d+)([{prefixes}])(\d+)", label)
    if embedded:
        value = float(f"{embedded[1]}.{embedded[3]}") * _SCALE[embedded[2]]
    else:
        match = re.fullmatch(rf"((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)([{prefixes}]?)", label)
        if not match:
            raise ValueError(
                f"cannot interpret the complete {kind} label {text!r}; supply its numeric SI value explicitly"
            )
        value = float(match[1]) * _SCALE[match[2]]
    if not math.isfinite(value) or value < 0 or (kind == "capacitor" and value == 0):
        raise ValueError(f"invalid {kind} value {text!r}")
    return value


@dataclass(frozen=True)
class Component:
    ref: str
    value: str
    footprint: str
    dnp: bool
    exclude_from_bom: bool = False
    exclude_from_board: bool = False
    fields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Node:
    ref: str
    pin: str
    pintype: str = ""


@dataclass(frozen=True)
class Net:
    name: str
    nodes: tuple[Node, ...]


@dataclass(frozen=True)
class Netlist:
    components: tuple[Component, ...]
    nets: tuple[Net, ...]
    sha256: str

    def component(self, ref: str) -> Component | None:
        return next((item for item in self.components if item.ref == ref), None)

    def net(self, name: str) -> Net | None:
        return next((item for item in self.nets if item.name == name), None)


def _flag(node: ElementTree.Element, name: str) -> bool:
    if node.find(name) is not None:
        return True
    return any(
        (prop.get("name") or "").lower() == name and (prop.get("value") or "").lower() not in _FALSE
        for prop in node.findall("property")
    )


def parse_xml(xml: bytes) -> tuple[Netlist | None, list[Finding]]:
    """Structural read of an exported KiCad XML netlist: components, flags, fields and nets by physical pin."""
    findings: list[Finding] = []

    def error(code: str, message: str, path: str = "") -> None:
        findings.append(Finding(f"netlist.{code}", FAIL, message, path=path))

    if not isinstance(xml, bytes) or len(xml) > MAX_NETLIST_BYTES:
        error("input", "supply a KiCad XML netlist of at most 16 MiB")
        return None, findings
    try:
        # Exported KiCad XML needs no custom entities or external definitions.
        if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
            raise ValueError("DTD/entity declarations are not supported; use KiCad's XML export")
        root = ElementTree.fromstring(xml)
        if root.tag != "export" or root.find("components") is None or root.find("nets") is None:
            raise ValueError("expected a KiCad XML <export> with components and nets")
    except (ElementTree.ParseError, ValueError) as exc:
        error("xml", str(exc))
        return None, findings
    components: list[Component] = []
    refs: set[str] = set()
    for node in root.findall("./components/comp"):
        ref = node.get("ref", "")
        if not ref.strip() or "." in ref or ref in refs:
            error("reference", "each exported component needs a unique non-empty reference without dots", ref)
            continue
        refs.add(ref)
        fields = {
            (item.get("name") or "").strip(): (item.text or "").strip() for item in node.findall("./fields/field")
        }
        for prop in node.findall("property"):
            name = (prop.get("name") or "").strip()
            if name and name not in fields and prop.get("value") is not None:
                fields[name] = (prop.get("value") or "").strip()
        components.append(
            Component(
                ref=ref,
                value=(node.findtext("value") or "").strip(),
                footprint=(node.findtext("footprint") or "").strip(),
                dnp=_flag(node, "dnp"),
                exclude_from_bom=_flag(node, "exclude_from_bom"),
                exclude_from_board=_flag(node, "exclude_from_board"),
                fields={k: v for k, v in fields.items() if k},
            )
        )
    nets: list[Net] = []
    names: set[str] = set()
    for node in root.findall("./nets/net"):
        name = node.get("name", "")
        terminals = node.findall("node")
        if not name.strip() or not terminals:
            error("net", "each net needs its exported name and at least one node")
            continue
        if name in names:
            error("net", f"net name {name!r} appears twice; export the netlist again", name)
            continue
        names.add(name)
        nodes = []
        for terminal in terminals:
            ref, pin = terminal.get("ref", ""), terminal.get("pin", "")
            if not ref or not pin:
                error("terminal", f"net {name!r} has a node without ref or physical pin", name)
                continue
            if ref not in refs:
                error("terminal", f"net {name!r} names {ref}, which is not an exported component", name)
                continue
            nodes.append(Node(ref, pin, terminal.get("pintype") or ""))
        nets.append(Net(name, tuple(nodes)))
    if not refs:
        error("components", "the netlist contains no components")
    if failed(findings):
        return None, findings
    return Netlist(tuple(components), tuple(nets), hashlib.sha256(xml).hexdigest()), findings


def import_xml(
    xml: bytes,
    bindings: Any,
    tables: dict[str, Any],
    *,
    requirements: Any = None,
    unconnected: Any = None,
) -> tuple[dict[str, Any] | None, list[Finding]]:
    """Bind each reference explicitly; ``tables`` already holds the pin tables named by ``pins_path`` bindings."""
    findings: list[Finding] = []

    def error(code: str, message: str, path: str = "") -> None:
        findings.append(Finding(f"netlist.{code}", FAIL, message, path=path))

    if not isinstance(bindings, dict) or not bindings:
        error("bindings", "bindings must map every netlist reference to a pin table or an explicit passive kind")
        return None, findings
    netlist, findings = parse_xml(xml)
    if netlist is None:
        return None, findings
    circuit: dict[str, Any] = {
        "schema": "partspec.circuit/v1",
        "parts": {},
        "components": [],
        "nets": [],
        "requirements": requirements if requirements is not None else [],
        "unconnected": dict(unconnected) if isinstance(unconnected, dict) else {},
        "imported_from": {"format": "kicad-xml", "sha256": netlist.sha256},
    }
    if unconnected is not None and not isinstance(unconnected, dict):
        error("unconnected", "unconnected must map ref.pin to a reason")
    refs = {component.ref for component in netlist.components}
    for item in netlist.components:
        ref = item.ref
        binding = bindings.get(ref)
        if not isinstance(binding, dict):
            error("binding_missing", f"bind {ref} explicitly; components are never silently dropped", ref)
            continue
        populated = binding.get("populated", not item.dnp)
        if not isinstance(populated, bool):
            error("population", "populated must be a boolean", ref)
            continue
        component: dict[str, Any] = {
            "ref": ref,
            "netlist_value": item.value,
            "netlist_footprint": item.footprint,
            "populated": populated,
            "netlist_populated": not item.dnp,
        }
        if populated != (not item.dnp):
            findings.append(
                Finding(
                    "netlist.population_override",
                    WARN,
                    f"{ref} population explicitly overridden from {not item.dnp} to {populated}; "
                    "confirm the intended assembly variant",
                    path=ref,
                )
            )
        if "expected_footprint" in binding:
            expected = binding["expected_footprint"]
            if not isinstance(expected, str) or not expected or item.footprint != expected:
                error(
                    "footprint_mismatch", f"{ref} footprint {item.footprint!r} differs from expected {expected!r}", ref
                )
        if "pins_path" in binding:
            if "kind" in binding:
                error("binding", "bind either pins_path or a passive kind, not both", ref)
                continue
            table = tables.get(ref)
            if not isinstance(table, dict):
                error("pins_missing", f"the bound pin table for {ref} could not be loaded", ref)
                continue
            circuit["parts"][ref] = table
            component.update(kind="part", part=ref)
            if item.value != table.get("mpn"):
                findings.append(
                    Finding(
                        "netlist.value_mismatch",
                        WARN,
                        f"{ref} value {item.value!r} differs from pin table mpn {table.get('mpn')!r}; "
                        "review the explicit binding",
                        path=ref,
                    )
                )
        elif binding.get("kind") in ("resistor", "capacitor"):
            kind = binding["kind"]
            quantity = "resistance_ohm" if kind == "resistor" else "capacitance_f"
            try:
                number = binding[quantity] if quantity in binding else passive_value(item.value, kind)
            except ValueError as exc:
                error("value", f"{ref}: {exc}", ref)
                continue
            component.update(kind=kind, **{quantity: number})
            component["value_origin"] = "binding" if quantity in binding else "netlist_label"
        else:
            error(
                "binding",
                "provide pins_path or kind resistor/capacitor; names and reference prefixes are not pin definitions",
                ref,
            )
            continue
        for key in ("tolerance", "rated_voltage_v"):
            if key in binding:
                component[key] = binding[key]
        circuit["components"].append(component)
    for ref in bindings.keys() - refs:
        error("unused_binding", f"binding {ref!r} has no component in the netlist; check the selected export", str(ref))
    for net in netlist.nets:
        pins = [f"{node.ref}.{node.pin}" for node in net.nodes]
        marked_unused = [f"{node.ref}.{node.pin}" for node in net.nodes if "no_connect" in node.pintype.split("+")]
        if marked_unused:
            if len(pins) != 1:
                error("no_connect", f"net {net.name!r} connects a no-connect marker to other terminals")
            else:
                circuit["unconnected"].setdefault(pins[0], "Explicit no-connect marker in the imported KiCad XML.")
            continue
        if len(pins) == 1 and pins[0] in circuit["unconnected"]:
            continue
        if len(pins) == 1:
            findings.append(
                Finding(
                    "netlist.isolated_pin",
                    WARN,
                    f"{pins[0]} is alone on net {net.name!r}; check for missing wiring or "
                    "document an external connection",
                    path=pins[0],
                )
            )
        circuit["nets"].append({"name": net.name, "pins": pins})
    return (None if failed(findings) else circuit), findings
