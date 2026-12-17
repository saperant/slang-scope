"""`slang-scope mcp`: the commands as MCP tools on stdio."""

from __future__ import annotations

import json
import subprocess
import sys

from conftest import FIXTURES


def talk(messages: list[dict], *args: str) -> dict:
    lines = "".join(json.dumps(m) + "\n" for m in messages)
    done = subprocess.run([sys.executable, "-m", "slang_scope.cli", "mcp", *args],
                          input=lines, capture_output=True, text=True, timeout=120,
                          cwd=FIXTURES / "soc")
    assert done.returncode == 0, done.stderr
    return {d["id"]: d for d in map(json.loads, done.stdout.splitlines())}


def call(n: int, name: str, **arguments) -> dict:
    return {"jsonrpc": "2.0", "id": n, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}}


def test_mcp_session(tmp_path):
    db = str(tmp_path / "index.db")
    got = talk([
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        call(3, "slang_scope", command="build -f files.f --top soc_top"),
        call(4, "slang_scope", command="show soc_top.u_brige"),
        call(5, "slang_scope_batch", commands=["fsm channel", "check --fail"]),
        call(6, "slang_scope", command="drivers --json soc_top.sum_q"),
        call(7, "nope"),
        {"jsonrpc": "2.0", "id": 8, "method": "resources/list"},
        {"jsonrpc": "2.0", "id": 9, "method": "ping"},
    ], "--db", db)
    init = got[1]["result"]
    assert init["protocolVersion"] == "2025-03-26" and "tools" in init["capabilities"]
    assert [t["name"] for t in got[2]["result"]["tools"]] == ["slang_scope",
                                                              "slang_scope_batch"]
    assert "indexed 17 instances" in got[3]["result"]["content"][0]["text"]
    r4 = got[4]["result"]
    assert r4["isError"] and "did you mean: soc_top.u_bridge" in r4["content"][0]["text"]
    text5 = got[5]["result"]["content"][0]["text"]
    assert "## fsm channel" in text5 and "(x4 instances)" in text5 and "## check --fail" in text5
    assert json.loads(got[6]["result"]["content"][0]["text"])["results"]
    assert got[7]["error"]["code"] == -32602
    assert got[8]["error"]["code"] == -32601
    assert got[9]["result"] == {}
