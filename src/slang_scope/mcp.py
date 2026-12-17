"""`slang-scope mcp`: the commands as tools of a Model Context Protocol server on stdio, so
that an agent calls them directly, in a process that stays warm between calls.

No dependency: the protocol is JSON-RPC 2.0, one message per line. Two tools: `slang_scope`
runs one command line, `slang_scope_batch` several. Their output is what the command line
prints (or its JSON with --json); an error comes back as the tool's error text.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import sys

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

GUIDE = """\
Explore an elaborated SystemVerilog / Verilog design (slang-scope). Give the command line \
without `slang-scope`, e.g. `fanin top.u_core.result_o --depth 3`.
Start a session with `status` (or `build -f files.f --top TOP` when there is no index).
Which command:
- hierarchy and parameters: tree [PATH] --depth N, show PATH, insts MODULE, outline MODULE
- definitions and uses: def NAME, refs NAME (--role w), at FILE:LINE (what a source line is)
- data flow: drivers PATH, loads PATH, fanin PATH, fanout PATH, path A B (--data-only)
- clocks, resets, checks: regs [INST] --roots, cdc [INST], check [INST], fsm [INST]
- not in the design: whynot NAME | FILE:LINE; after synthesis: names NAME
- assertions and binds: asserts [INST], binds [PATTERN]
- changes: diff --against main (or diff OLD.db)
- simulation dump: wave FILE.vcd once, then value SIG --at T, why SIG --at T, fsm --cover
- anything else: sql "SELECT ...", schema
Names: full paths (top.u_core.sig), module.sig, pkg::NAME, wildcards, bit selects \
(sig[7:0], s.field). An ambiguous name lists its candidates; a typo gets close names.
Options: --limit N (default 60, 0 = all), --json for records."""


def tools() -> list[dict]:
    return [
        {"name": "slang_scope",
         "description": GUIDE,
         "inputSchema": {"type": "object", "required": ["command"], "properties": {
             "command": {"type": "string",
                         "description": "one command line without `slang-scope`, e.g. "
                                        "`drivers top.u_fifo.wr_ptr_q`"}}}},
        {"name": "slang_scope_batch",
         "description": "Run several slang-scope command lines in one call; each answer "
                        "comes under a `## command` line. Same commands as slang_scope.",
         "inputSchema": {"type": "object", "required": ["commands"], "properties": {
             "commands": {"type": "array", "items": {"type": "string"},
                          "description": "command lines without `slang-scope`"}}}},
    ]


def run_line(line: str, db: str | None) -> tuple[int, str]:
    from . import cli

    try:
        words = shlex.split(line)
    except ValueError as ex:
        return 2, f"cannot read the command line: {ex}"
    if words and words[0] == "slang-scope":
        words = words[1:]
    if not words:
        return 2, "empty command: try `status`"
    if words[0] in ("mcp", "completion"):
        return 2, f"`{words[0]}` is not available here"
    if db and "--db" not in words:
        words = words[:1] + ["--db", db] + words[1:] if words[0] != "build" else \
            ["build", "--db", db] + words[1:]
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.run(words)
        except SystemExit as ex:  # argparse: a usage error or --help
            code = ex.code if isinstance(ex.code, int) else 2
        except Exception as ex:  # keep serving: report the crash as the answer
            code = 1
            err.write(f"slang-scope: internal error: {ex!r}\n")
    text = out.getvalue()
    if err.getvalue().strip():
        text = (text + ("\n" if text and not text.endswith("\n") else "")
                + err.getvalue().strip())
    return code, text.rstrip("\n") or "(no output)"


def call(name: str, args: dict, db: str | None) -> dict:
    if name == "slang_scope":
        code, text = run_line(str(args.get("command", "")), db)
        return {"content": [{"type": "text", "text": text}], "isError": code not in (0, 3)}
    if name == "slang_scope_batch":
        parts, worst = [], 0
        for line in args.get("commands") or []:
            code, text = run_line(str(line), db)
            worst = max(worst, code if code != 3 else 0)
            parts.append(f"## {line}\n{text}")
        return {"content": [{"type": "text", "text": "\n".join(parts) or "(no commands)"}],
                "isError": False}
    raise KeyError(name)


def serve(argv: list[str]) -> int:
    db = None
    args = list(argv)
    while args:
        a = args.pop(0)
        if a == "--db" and args:
            db = os.path.abspath(args.pop(0))
        elif a == "--cwd" and args:
            os.chdir(args.pop(0))
        elif a in ("-h", "--help"):
            print("usage: slang-scope mcp [--db FILE] [--cwd DIR]\n"
                  "Serve the commands as MCP tools on stdin / stdout. Register it with an "
                  "agent, e.g.\n  claude mcp add slang-scope -- slang-scope mcp --cwd "
                  "/path/to/design", file=sys.stderr)
            return 0
        else:
            print(f"slang-scope mcp: unknown argument {a}", file=sys.stderr)
            return 2
    from . import __version__

    stdout = sys.stdout
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            _send(stdout, {"jsonrpc": "2.0", "id": None,
                           "error": {"code": -32700, "message": "parse error"}})
            continue
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            continue  # a notification: initialized, cancelled, ...
        try:
            if method == "initialize":
                asked = (msg.get("params") or {}).get("protocolVersion")
                result = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "slang-scope", "version": __version__},
                          "instructions": GUIDE}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": tools()}
            elif method == "tools/call":
                p = msg.get("params") or {}
                try:
                    result = call(p.get("name", ""), p.get("arguments") or {}, db)
                except KeyError:
                    _send(stdout, {"jsonrpc": "2.0", "id": mid, "error": {
                        "code": -32602, "message": f"unknown tool {p.get('name')}"}})
                    continue
            else:
                _send(stdout, {"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32601, "message": f"method not found: {method}"}})
                continue
        except Exception as ex:  # pragma: no cover - a bug: answer instead of dying
            _send(stdout, {"jsonrpc": "2.0", "id": mid,
                           "error": {"code": -32603, "message": repr(ex)}})
            continue
        _send(stdout, {"jsonrpc": "2.0", "id": mid, "result": result})
    return 0


def _send(stream, doc: dict) -> None:
    stream.write(json.dumps(doc) + "\n")
    stream.flush()
