"""The MCP server, exercised over a real stdio connection to a subprocess."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from kicad_partspec import __version__


def _run(workspace: Path, calls):
    """Start the server in ``workspace`` and run ``calls(session)``; return its result."""

    async def main():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "kicad_partspec.mcp_server"],
            env={**os.environ, "PARTSPEC_WORKSPACE": str(workspace)},
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            return await calls(session)

    return asyncio.run(main())


def _payload(result):
    return result.structured_content if result.structured_content is not None else json.loads(result.content[0].text)


def test_server_lists_the_slim_tool_set_with_honest_annotations(project):
    async def calls(session):
        return session.initialize_result.server_info, (await session.list_tools()).tools

    info, listed = _run(project, calls)
    assert info.name == "PartSpec" and info.version == __version__
    tools = {tool.name: tool for tool in listed}
    assert set(tools) == {
        "partspec_jlc_check",
        "partspec_testability_check",
        "partspec_circuit_import",
        "partspec_circuit_check",
        "partspec_quote_check",
        "partspec_prepare",
        "partspec_read_pages",
        "partspec_erc_drc",
        "partspec_log_append",
        "partspec_log_verify",
    }
    for name in (
        "partspec_jlc_check",
        "partspec_circuit_check",
        "partspec_quote_check",
        "partspec_erc_drc",
        "partspec_log_verify",
    ):
        assert tools[name].annotations.read_only_hint is True
    for name in (
        "partspec_testability_check",
        "partspec_circuit_import",
        "partspec_prepare",
        "partspec_read_pages",
        "partspec_log_append",
    ):
        assert tools[name].annotations.read_only_hint is False
        assert tools[name].annotations.destructive_hint is False


def test_order_checks_and_log_round_trip(project):
    async def calls(session):
        jlc = await session.call_tool(
            "partspec_jlc_check", {"bom_path": "jlc/bom.csv", "cpl_path": "jlc/cpl.csv", "netlist_path": "board.net"}
        )
        test = await session.call_tool(
            "partspec_testability_check",
            {"config_path": "testability.json", "netlist_path": "board.net", "sheet_out": "sheet.json"},
        )
        appended = await session.call_tool(
            "partspec_log_append",
            {
                "kind": "observation",
                "log_path": "engineering-log.jsonl",
                "fields": {"target_line": 2, "unit": "revA-#2", "measured": {"rail_3v3_v": 3.3}},
            },
        )
        verified = await session.call_tool("partspec_log_verify", {"log_path": "engineering-log.jsonl"})
        erc = await session.call_tool("partspec_erc_drc", {"pcb_path": "board.net"})
        return [_payload(item) for item in (jlc, test, appended, verified, erc)]

    jlc, test, appended, verified, erc = _run(project, calls)
    assert jlc["passed"] and jlc["summary"]["placements"] == 8
    assert test["passed"] and (project / "sheet.json").is_file()
    assert appended["appended"] and appended["line"] == 4
    assert verified["status"] == "pass" and verified["lines"] == 4
    assert erc["status"] in ("not_run", "fail")  # never pass on a non-board file


def test_paths_outside_the_workspace_and_bad_arguments_are_rejected(project):
    async def calls(session):
        outside = await session.call_tool("partspec_log_verify", {"log_path": "/etc/passwd"})
        neither = await session.call_tool("partspec_circuit_check", {})
        missing = await session.call_tool("partspec_jlc_check", {"bom_path": "nope.csv", "cpl_path": "jlc/cpl.csv"})
        return [(item.is_error, item.content[0].text) for item in (outside, neither, missing)]

    (e1, outside), (e2, neither), (e3, missing) = _run(project, calls)
    assert e1 and e2 and e3
    assert "outside the workspace" in outside
    assert "exactly one of circuit_path" in neither
    assert "does not exist" in missing
