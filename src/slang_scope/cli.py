"""Command line entry point."""

from __future__ import annotations

import argparse
import sys

from . import __version__, db, explain, query
from .core import Index, QueryError

EPILOG = """\
names:  a full hierarchical path (top.u_core.u_fifo.wr_ptr), a module-relative name
        (fifo.wr_ptr), a package member (pkg::NAME) or a bare name; * and ? are wildcards.
        Trace commands accept a bit select: top.u.bus[7:0].
build:  everything after `build` goes to slang unchanged, e.g.
        slang-scope build -f files.f --top soc_top
        slang-scope build rtl/*.sv +incdir+rtl/include -DSYNTHESIS
output: one result per line as file:line: text. --json gives records instead.
"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="slang-scope", description="Indexed RTL exploration (SystemVerilog, via slang).",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", help="index file (default: nearest .slang-scope/index.db)")
    common.add_argument("--json", action="store_true", help="print JSON records")
    common.add_argument("--limit", type=int, default=60,
                        help="maximum result rows, 0 = no limit (default 60)")
    common.add_argument("--rebuild-if-stale", action="store_true",
                        help="first rebuild the index, with the arguments it was built "
                             "with, if a source file changed since")
    sub = p.add_subparsers(dest="cmd", metavar="command")
    sub.add_parser("batch", help="run many queries in one call, one per line from a file or "
                                 "stdin (batch --help)", add_help=False)
    sub.add_parser("mcp", help="serve the commands as MCP tools on stdio, for agents "
                               "(mcp --help)", add_help=False)
    sub.add_parser("completion", help="print a shell completion script: completion bash, "
                                      "completion zsh", add_help=False)

    def add(name: str, help_: str, *args: tuple) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_, parents=[common], description=help_)
        for flags, kw in args:
            sp.add_argument(*flags, **kw)
        return sp

    b = sub.add_parser("build", help="elaborate the design with slang and write the index",
                       add_help=False)
    b.add_argument("slang_args", nargs=argparse.REMAINDER)

    name = (("name",), {})
    clocks = (("--clocks",), dict(action="store_true", help="also follow clock / event uses"))
    no_binds = (("--no-binds",), dict(action="store_true",
                                      help="leave out instances created by bind directives"))
    wave_opts = [
        (("--wave",), dict(metavar="FILE", help="the waveform (default: the one `wave FILE` "
                                                "attached, or $SLANG_SCOPE_WAVE)")),
        (("--scope",), dict(action="append", metavar="TOP=SCOPE",
                            help="the dump's scope of a top, e.g. soc_top=tb.dut (found by "
                                 "itself otherwise)")),
    ]
    gate = [
        (("--baseline",), dict(metavar="FILE", help="leave out the findings listed in FILE "
                                                    "(keys as --write-baseline writes them)")),
        (("--write-baseline",), dict(metavar="FILE", help="write every finding's key to FILE, "
                                                          "to accept them as they are")),
        (("--fail",), dict(action="store_true", help="exit with status 3 when anything is "
                                                     "found (after the baseline), for CI")),
    ]
    add("rebuild", "build the index again with the arguments it was built with",
        (("--if-stale",), dict(action="store_true",
                               help="only if a source or command file changed since")))
    add("status", "what the index holds and whether it is stale")
    add("files", "source files and what they define",
        (("pattern",), dict(nargs="?")))
    add("diags", "slang diagnostics recorded at build time",
        (("pattern",), dict(nargs="?")),
        (("--errors",), dict(action="store_true", help="errors only")))
    add("def", "where a module, signal, parameter, type, function or macro is defined", name)
    add("refs", "every use of a symbol, module or macro", name,
        (("--role",), dict(choices=["r", "w", "c", "k", "p", "t", "x"],
                           help="only reads, writes (for a parameter: overrides), control "
                                "uses, clock uses, port connections, uses as a type or "
                                "other uses")))
    add("insts", "where a module is instantiated, with resolved parameters", name)
    add("tree", "instance hierarchy",
        (("path",), dict(nargs="?")),
        (("--depth",), dict(type=int, default=3, help="levels to show (default 3)")),
        (("--format",), dict(choices=["text", "dot", "mermaid"], default="text",
                             help="dot (Graphviz) or mermaid: a diagram of the same rows")))
    add("binds", "bind directives and the instances they created",
        (("pattern",), dict(nargs="?", help="module bound, bind target, name of the bound "
                                            "instance, or a full instance path (what is "
                                            "bound in it and below)")))
    add("show", "summary of an instance (parameters, port connections) or a signal", name)
    add("outline", "ports, parameters, signals, processes and children of a module, "
                   "the contents of a package, or the definitions in a file", name)
    add("drivers", "what assigns a signal: one step back, across the hierarchy", name, clocks,
        no_binds)
    add("loads", "what reads a signal: one step forward, across the hierarchy", name, clocks,
        no_binds)
    cone = [
        name, clocks, no_binds,
        (("--depth",), dict(type=int, default=6, help="levels to expand (default 6)")),
        (("--through-regs",), dict(action="store_true", help="do not stop at registers")),
        (("--data-only",), dict(action="store_true", help="ignore control dependencies")),
    ]
    add("fanin", "cone of logic that drives a signal, up to registers", *cone)
    add("fanout", "cone of logic that a signal drives, up to registers", *cone)
    add("path", "shortest data-flow path between two signals",
        (("src",), {}), (("dst",), {}), clocks, no_binds,
        (("--avoid",), dict(action="append", metavar="SIGNAL",
                            help="do not pass through this signal (repeatable)")),
        (("--data-only",), dict(action="store_true",
                                help="follow values only, not conditions and indexes")))
    add("asserts", "assertions, assumptions and covers below an instance, and what they read",
        (("root",), dict(nargs="?", help="instance path or module (default: whole design)")))
    add("regs", "flops and latches below an instance, with clock and asynchronous reset",
        (("root",), dict(nargs="?", help="instance path or module (default: whole design)")),
        (("--roots",), dict(action="store_true",
                            help="follow each clock / reset back through ports and plain "
                                 "assigns to where it is generated")), no_binds)
    add("cdc", "registers fed from another clock domain, and how the crossing is made",
        (("root",), dict(nargs="?", help="instance path or module (default: whole design)")),
        (("--resets",), dict(action="store_true",
                             help="reset domains instead: registers fed from a register "
                                  "whose asynchronous reset they do not share")),
        (("--unsynced",), dict(action="store_true",
                               help="leave out crossings that look like a synchronizer")),
        no_binds, *gate)
    add("check", "structural findings: combinational loops, multiple drivers, undriven and "
                 "unread signals, floating inputs, flops without a reset value",
        (("root",), dict(nargs="?", help="instance path or module (default: whole design)")),
        (("--only",), dict(action="append", metavar="CATEGORY",
                           choices=["loop", "multidriven", "undriven", "floating", "noreset",
                                    "unread"],
                           help="loop, multidriven, undriven, floating, noreset or unread "
                                "(repeatable)")),
        no_binds, *gate)
    add("fsm", "state machines below an instance: states, reset state and transitions",
        (("root",), dict(nargs="?", help="instance path or module (default: whole design)")),
        (("--format",), dict(choices=["text", "dot", "mermaid"], default="text",
                             help="dot (Graphviz) or mermaid: a state diagram per machine")),
        (("--cover",), dict(action="store_true",
                            help="with a waveform: the states and transitions the run went "
                                 "through, and those it never did")),
        *wave_opts)
    add("wave", "attach a waveform (VCD; FST and GHW with pywellen) and show how its scopes "
                "map onto the design",
        (("file",), dict(nargs="?", help="the dump; without it, show the attached one")),
        wave_opts[1])
    add("value", "a signal's value at a time from the waveform, or all its changes",
        name,
        (("--at",), dict(metavar="TIME", help="one time (40, or 40ns with a timescale)")),
        (("--from",), dict(dest="start", metavar="TIME", help="changes from this time")),
        (("--to",), dict(dest="stop", metavar="TIME", help="changes up to this time")),
        (("--eq",), dict(metavar="VALUE", help="only when it equals VALUE (a state or enum "
                                               "name, 12, 0x1f, 8'h1f): the intervals")),
        *wave_opts)
    add("why", "why a signal has its value at a time: the assignment that ran, the "
               "conditions it ran under and the values of its inputs, back through the logic",
        name,
        (("--at",), dict(metavar="TIME", help="the time (default: the end of the dump)")),
        (("--depth",), dict(type=int, default=2, help="levels of inputs to explain "
                                                      "(default 2)")),
        (("--all",), dict(action="store_true", dest="show_all",
                          help="also the assignments that did not run, and why not")),
        *wave_opts)
    add("at", "what the elaborated design has at a source line: module and instances, "
              "process, signals written and read, conditions, declarations",
        (("location",), dict(help="FILE:LINE, e.g. rtl/fifo.sv:26")))
    add("whynot", "why something is not in the elaborated design: a generate branch that "
                  "is off, a skipped `ifdef region, a module outside the tops",
        (("name",), dict(help="an instance, generate block or module name, a path, or "
                              "file:line")))
    add("names", "what an instance or signal is called after synthesis (SDC, flattened "
                 "netlist, Yosys), or the RTL object behind such a name", name)
    add("diff", "what changed since an older index of the design: instances, parameters, "
                "ports, signals, drivers, connections",
        (("old",), dict(nargs="?", help="the older index file (build it with `build --db "
                                        "FILE`); not with --against")),
        (("root",), dict(nargs="?", help="only this instance and what is below it")),
        (("--against",), dict(metavar="REF", help="compare with the design at this git "
                                                  "revision (a branch, tag or commit): the "
                                                  "same build is run in a temporary worktree "
                                                  "and kept for the next time")))
    add("graph", "signal-flow edges of an instance subtree, for graph tools (networkx)",
        (("root",), dict(nargs="?", help="instance path (default: whole design)")),
        (("--format",), dict(choices=["edges", "json"], default="edges",
                             help="edges: src<TAB>dst<TAB>role<TAB>kind<TAB>file:line; "
                                  "json: networkx node-link data")),
        (("--bits",), dict(action="store_true", help="keep bit ranges as separate nodes")),
        clocks, no_binds)
    add("macros", "definition and uses of a macro", name)
    add("includes", "who includes a file, or what a file includes", name)
    add("sql", "run a read-only SQL query on the index", (("statement",), {}))
    add("schema", "print the index schema, for use with sql")
    return p


def report_build(stats: dict, db_path: str, check: bool) -> None:
    tops = stats["tops"].split()
    shown = " ".join(tops[:6]) + (f" (+{len(tops) - 6} more)" if len(tops) > 6 else "")
    print(f"indexed {stats['instances']} instances ({stats['bodies']} elaborations) of "
          f"top {shown or '(none)'} into {db_path} in "
          f"{float(stats['elab_seconds']) + float(stats['index_seconds']):.1f}s; "
          f"slang reported {stats['errors']} errors, {stats['warnings']} warnings")
    n_missing = len(stats["load_problems"].splitlines())
    if n_missing:
        first = stats["load_problems"].splitlines()[0].removeprefix("error: ")
        print(f"warning: {n_missing} inputs could not be loaded; the index covers the rest "
              f"(first: {first}; all of them in `slang-scope status`)")
    if check:
        print("self-check: " + stats["selfcheck"])
        for line in stats["selfcheck_examples"].splitlines()[:12]:
            print("  " + line)
    if not int(stats["instances"]):
        print("warning: nothing was elaborated, so there is no hierarchy and no signal "
              "flow to query (is --top right? see `slang-scope diags`)")
    elif int(stats["errors"]):
        print("the index is usable despite the errors; see `slang-scope diags --errors`")


def rebuild(db_arg: str | None, if_stale: bool, quiet: bool = False) -> int:
    """Run the build an index came from again, in the directory it was run in."""
    import os

    from . import index

    path = os.path.abspath(db.find_db(db_arg))
    args, cwd, check = db.build_recipe(path)
    if if_stale and not db.is_stale(path):
        if not quiet:
            print(f"{db.find_db(db_arg)} is up to date")
        return 0
    here = os.getcwd()
    try:
        os.chdir(cwd)
        stats = index.build(args, path, quiet=quiet, check=check)
    except OSError as ex:
        print(f"slang-scope: cannot rebuild in {cwd}: {ex}", file=sys.stderr)
        return 1
    except index.BuildError as ex:
        print(f"slang-scope: build failed: {ex}", file=sys.stderr)
        return 1
    finally:
        os.chdir(here)
    if quiet:
        print(f"slang-scope: rebuilt {db.find_db(db_arg)} (sources had changed)",
              file=sys.stderr)
    else:
        report_build(stats, db.find_db(db_arg), check)
    return 0


BATCH_HELP = """\
usage: slang-scope batch [--db FILE] [--json] [--limit N] [FILE]

Run many queries in one call: one command per line from FILE (default: standard input),
written as on the command line without `slang-scope`, e.g.
    drivers soc_top.sum_q
    fanin soc_top.result_b_o --depth 3
Blank lines and lines starting with # are skipped. --db, --json and --limit apply to every
command that does not give its own. Each result is printed under a `## command` line; an
error is printed there too, and the batch goes on. With --json the output is one JSON list
of {"command", "exit", "result"} (or "error"). The exit status is the highest of all.
"""


def batch(argv: list[str]) -> int:
    """Run several commands from a file or stdin; see BATCH_HELP."""
    import contextlib
    import io
    import json
    import shlex

    common: list[str] = []
    source = None
    as_json = False
    args = list(argv)
    while args:
        a = args.pop(0)
        if a in ("-h", "--help"):
            print(BATCH_HELP, end="")
            return 0
        if a in ("--db", "--limit") and args:
            common += [a, args.pop(0)]
        elif a == "--json":
            as_json = True
        elif a == "--rebuild-if-stale":
            common.append(a)
        elif source is None:
            source = a
        else:
            print("slang-scope batch: give at most one file of commands", file=sys.stderr)
            return 2
    try:
        if source in (None, "-"):
            text = sys.stdin.read()
        else:
            with open(source, encoding="utf-8") as f:
                text = f.read()
    except OSError as ex:
        print(f"slang-scope batch: cannot read {source}: {ex.strerror}", file=sys.stderr)
        return 2
    worst, docs, first = 0, [], True
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            words = shlex.split(line)
        except ValueError as ex:
            words, error = [], f"cannot read the line: {ex}"
        else:
            error = None
        if words and words[0] == "slang-scope":
            words = words[1:]
        if words and words[0] in ("build", "batch", "completion"):
            error = f"`{words[0]}` cannot run inside a batch"
        code = 2
        out, err = io.StringIO(), io.StringIO()
        if words and not error:
            mine = [w for w in common if w != "--rebuild-if-stale"]
            given = {w for w in words if w.startswith("--")}
            extra = []
            for n in range(0, len(mine), 2):
                if mine[n] not in given:
                    extra += mine[n:n + 2]
            if "--rebuild-if-stale" in common and first:
                extra.append("--rebuild-if-stale")
            if as_json and "--json" not in given:
                extra.append("--json")
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = run(words + extra)
                except SystemExit as ex:  # argparse
                    code = ex.code if isinstance(ex.code, int) else 2
            first = False
        elif not error:
            error = "empty command"
        worst = max(worst, code)
        if as_json:
            doc: dict = {"command": line, "exit": code}
            try:
                doc["result"] = json.loads(out.getvalue())
            except ValueError:
                if out.getvalue().strip():
                    doc["output"] = out.getvalue()
            msg = error or err.getvalue().strip()
            if msg and code and "result" not in doc:
                doc["error"] = msg.removeprefix("slang-scope: ")
            docs.append(doc)
            continue
        print(f"## {line}")
        if out.getvalue():
            print(out.getvalue(), end="" if out.getvalue().endswith("\n") else "\n")
        if error:
            print(f"slang-scope: {error}")
        elif err.getvalue().strip():
            print(err.getvalue().strip())
    if as_json:
        print(json.dumps(docs, indent=1))
    return worst


def run(argv: list[str]) -> int:
    p = parser()
    if not argv:
        p.print_help()
        return 2
    if argv[0] == "batch":
        return batch(argv[1:])
    if argv[0] == "mcp":
        from . import mcp

        return mcp.serve(argv[1:])
    if argv[0] == "completion":
        from . import complete

        return complete.script(argv[1:])
    if argv[0] == "__complete":
        from . import complete

        return complete.candidates(argv[1:])
    if argv[0] == "build":
        from . import index

        args = argv[1:]
        db_path = db.DEFAULT_DB
        check = False
        while args[:1] in (["--db"], ["--self-check"]):
            if args[0] == "--self-check":
                check, args = True, args[1:]
            elif len(args) > 1:
                db_path, args = args[1], args[2:]
            else:
                break
        if not args or args in (["-h"], ["--help"]):
            print("usage: slang-scope build [--db FILE] [--self-check] <slang arguments>\n"
                  "       e.g. slang-scope build -f files.f --top soc_top\n"
                  "       --self-check compares the indexed drivers of every signal with "
                  "slang's own analysis", file=sys.stderr)
            return 2
        try:
            stats = index.build(args, db_path, check=check)
        except index.BuildError as ex:
            print(f"slang-scope: build failed: {ex}", file=sys.stderr)
            return 1
        report_build(stats, db_path, check)
        return 0

    a = p.parse_args(argv)
    out = query.Output(a.limit, a.json)
    if getattr(a, "format", None) in ("dot", "mermaid") and a.limit == 60:
        out.limit = 0  # a diagram with rows cut out is misleading: all unless --limit is given
    try:
        c = a.cmd
        if c == "rebuild" or a.rebuild_if_stale:
            code = rebuild(a.db, c != "rebuild" or a.if_stale, quiet=c != "rebuild")
            if code or c == "rebuild":
                return code
        ix = Index(a.db)
        if c == "status":
            query.status(ix, out)
        elif c == "files":
            query.files(ix, out, a.pattern)
        elif c == "diags":
            query.diags(ix, out, a.errors, a.pattern)
        elif c == "def":
            query.define(ix, out, a.name)
        elif c == "refs":
            query.refs(ix, out, a.name, a.role)
        elif c == "insts":
            query.insts(ix, out, a.name)
        elif c == "tree":
            query.tree(ix, out, a.path, a.depth, a.format)
        elif c == "binds":
            query.binds(ix, out, a.pattern)
        elif c == "show" and not explain.split_location(a.name):
            query.show(ix, out, a.name)
        elif c == "outline":
            query.outline(ix, out, a.name)
        elif c in ("drivers", "loads"):
            query.trace_step(ix, out, a.name, c == "loads", a.clocks, a.no_binds)
        elif c in ("fanin", "fanout"):
            query.trace_cone(ix, out, a.name, c == "fanout", a.depth, a.through_regs,
                             a.data_only, a.clocks, a.no_binds)
        elif c == "path":
            query.trace_path(ix, out, a.src, a.dst, a.clocks, a.avoid, a.no_binds,
                             a.data_only)
        elif c == "asserts":
            query.asserts(ix, out, a.root)
        elif c == "regs":
            query.regs(ix, out, a.root, a.roots, a.no_binds)
        elif c == "cdc":
            query.cdc(ix, out, a.root, a.resets, a.unsynced, a.no_binds, a.baseline,
                      a.write_baseline)
        elif c == "check":
            query.check(ix, out, a.root, a.only, a.no_binds, a.baseline, a.write_baseline)
        elif c == "fsm":
            if a.cover:
                from . import why

                why.fsm_coverage(ix, out, a.root, a.wave, a.scope)
            else:
                query.fsm(ix, out, a.root, a.format)
        elif c in ("wave", "value", "why"):
            from . import why

            if c == "wave":
                why.wave_cmd(ix, out, a.file, a.scope)
            elif c == "value":
                why.value_cmd(ix, out, a.name, a.at, a.start, a.stop, a.wave, a.scope, a.eq)
            else:
                why.why_cmd(ix, out, a.name, a.at, a.depth, a.show_all, a.wave, a.scope)
        elif c == "at":
            explain.at(ix, out, a.location)
        elif c == "show" and explain.split_location(a.name):
            explain.at(ix, out, a.name)
        elif c == "whynot":
            explain.whynot(ix, out, a.name)
        elif c == "names":
            explain.names(ix, out, a.name)
        elif c == "diff":
            from . import diff

            if a.against:
                if a.root:
                    raise QueryError("give the older index or --against, not both")
                old, root = diff.base_index(db.find_db(a.db), a.against), a.old
            elif not a.old:
                raise QueryError("diff needs the older index file or --against REF")
            else:
                old, root = a.old, a.root
            diff.diff(ix, out, old, root)
        elif c == "graph":
            if a.limit == 60:
                out.limit = 0  # a cut graph is of no use: all edges unless --limit is given
            query.graph(ix, out, a.root, a.format, a.clocks, a.no_binds, a.bits)
        elif c == "macros":
            query.macros(ix, out, a.name)
        elif c == "includes":
            query.includes(ix, out, a.name)
        elif c == "sql":
            query.sql(ix, out, a.statement)
        elif c == "schema":
            query.schema(ix, out)
        if c not in ("status", "schema"):
            stale = db.stale_files(ix.con, 1)
            if stale and a.json:
                out.extra["stale"] = stale
            elif stale:
                print(f"slang-scope: warning: index is stale ({stale[0]} changed); rebuild",
                      file=sys.stderr)
    except (QueryError, db.IndexError_) as ex:
        if a.json:
            import json

            doc = {"error": str(ex)}
            for key in ("candidates", "suggestions"):
                if getattr(ex, key, None):
                    doc[key] = getattr(ex, key)
            print(json.dumps(doc, indent=1))
        print(f"slang-scope: {ex}", file=sys.stderr)
        return 1
    text = out.render()
    if text:
        print(text)
    if getattr(a, "fail", False) and out.findings:
        return 3
    return 0


def main() -> None:
    try:
        sys.exit(run(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)


if __name__ == "__main__":
    main()
