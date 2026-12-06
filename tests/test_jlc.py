"""JLCPCB BOM/CPL/netlist cross-checks on in-memory CSV text."""

from conftest import EXAMPLES
from kicad_partspec.jlc import jlc_check, polarity_category, size_code, split_designators
from kicad_partspec.netlist import parse_xml

BOM = (EXAMPLES / "jlc" / "bom.csv").read_text()
CPL = (EXAMPLES / "jlc" / "cpl.csv").read_text()


def _board():
    netlist, findings = parse_xml((EXAMPLES / "board.net").read_bytes())
    assert netlist is not None and not findings
    return netlist


def _ids(report):
    return {finding["id"] for finding in report["findings"]}


def test_helpers_understand_kicad_and_jlc_naming():
    assert size_code("Resistor_SMD:R_0603_1608Metric") == "0603"
    assert size_code("C_1608Metric") == "0603" and size_code("0402") == "0402"
    assert size_code("SOT-23-3") is None
    assert split_designators("R1, R2,R3 ") == ["R1", "R2", "R3"]
    assert polarity_category("D1", "LED_0805_2012Metric", "RED") == "led"
    assert polarity_category("R1", "R_0603_1608Metric", "1k") is None


def test_example_files_agree_with_the_board():
    report = jlc_check(BOM, CPL, _board())
    assert report["passed"] and report["status"] == "warn"
    assert _ids(report) == {"jlc.not_assembled"}  # only the hand-fitted UART header
    assert report["summary"]["placements"] == 8
    assert report["summary"]["dnp"] == ["C3"]
    assert report["summary"]["library_types"] == "unknown"
    assert {item["ref"] for item in report["polarity_review_items"]} >= {"D1", "U1", "J1"}
    assert report["coverage"] == {
        "bom_cpl": "checked",
        "netlist": "checked",
        "lcsc_stock_and_price": "not_run",
        "dfm_preview": "not_run",
    }
    alone = jlc_check(BOM, CPL)
    assert alone["coverage"]["netlist"] == "not_run" and alone["status"] == "pass"


def test_missing_columns_and_empty_files_fail_before_cross_checks():
    assert _ids(jlc_check("", CPL)) == {"jlc.bom_empty"}
    report = jlc_check("Designator,Value\nR1,1k\n", CPL)
    assert not report["passed"] and "jlc.bom_columns" in _ids(report)


def test_dnp_stale_and_mismatched_rows_are_caught():
    bom = BOM.replace("10uF,C2,C_0805_2012Metric,C15850", "10uF,C2,C_0603_1608Metric,C15850")
    bom = bom.replace("XC6206P332MR,U1,SOT-23-3,C5446", "XC6206P332MR,U1,SOT-23-3,C9999")
    bom += "100nF,C3,C_0603_1608Metric,C14663\n1k,R9,R_0603_1608Metric,C21190\n"
    cpl = CPL + "C3,100nF,C_0603_1608Metric,1,1,0,Top\nR9,1k,R_0603_1608Metric,2,2,0,Top\n"
    report = jlc_check(bom, cpl, _board())
    assert not report["passed"]
    assert {
        "jlc.size_mismatch",
        "jlc.lcsc_field_mismatch",
        "jlc.dnp_in_cpl",
        "jlc.dnp_in_bom",
        "jlc.not_in_netlist",
        "jlc.lcsc_split",
    } <= _ids(report)


def test_bom_cpl_drift_and_bad_values_fail():
    bom = BOM.replace(",C21190", ",").replace(",C25804", ",25804")
    cpl = CPL.replace("D1,RED,LED_0805_2012Metric,28.0,16.0,270,Top\n", "").replace(",90,Top", ",ninety,Inner")
    cpl += "R7,1k,R_0603_1608Metric,x,1,0,Top\n"
    ids = _ids(jlc_check(bom, cpl))
    assert {
        "jlc.lcsc_missing",
        "jlc.lcsc_invalid",
        "jlc.missing_in_cpl",
        "jlc.missing_in_bom",
        "jlc.cpl_rotation",
        "jlc.cpl_layer",
        "jlc.cpl_position",
    } <= ids


def test_part_number_hygiene_warns_on_unmerged_passives_and_fails_on_size_conflicts():
    bom = BOM + "10k,R7,R_0603_1608Metric,C98220\n1uF,C8,C_0805_2012Metric,C15849\n"
    cpl = CPL + "R7,10k,R_0603_1608Metric,1,1,0,Top\nC8,1uF,C_0805_2012Metric,2,2,0,Top\n"
    report = jlc_check(bom, cpl)
    assert {"jlc.unmerged_passives", "jlc.lcsc_size_conflict"} <= _ids(report)
    assert not report["passed"]


def test_library_column_is_summarised_when_present():
    bom = BOM.replace("LCSC Part #", "LCSC Part #,Library Type")
    bom = "\n".join(line + (",Basic" if index else "") for index, line in enumerate(bom.splitlines()) if line) + "\n"
    report = jlc_check(bom, CPL)
    assert report["summary"]["library_types"] == {"basic": 8}
