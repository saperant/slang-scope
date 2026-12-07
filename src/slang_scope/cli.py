"""Command line entry point."""

from __future__ import annotations

import argparse
import sys

from . import __version__, db, query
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
    sub = p.add_subparsers(dest="cmd", metavar="command")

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
    add("status", "what the index holds and whether it is stale")
    add("files", "source files and what they define",
        (("pattern",), dict(nargs="?")))
    add("diags", "slang diagnostics recorded at build time",
        (("pattern",), dict(nargs="?")),
        (("--errors",), dict(action="store_true", help="errors only")))
    add("def", "where a module, signal, parameter, type, function or macro is defined", name)
    add("refs", "every use of a symbol, module or macro", name,
        (("--role",), dict(choices=["r", "w", "c", "k", "p", "x"],
                           help="only reads, writes, control uses, clock uses, port "
                                "connections or other uses")))
    add("insts", "where a module is instantiated, with resolved parameters", name)
    add("tree", "instance hierarchy",
        (("path",), dict(nargs="?")),
        (("--depth",), dict(type=int, default=3)))
    add("show", "summary of an instance (parameters, port connections) or a signal", name)
    add("outline", "ports, parameters, signals, processes and children of a module, "
                   "the contents of a package, or the definitions in a file", name)
    add("drivers", "what assigns a signal: one step back, across the hierarchy", name, clocks)
    add("loads", "what reads a signal: one step forward, across the hierarchy", name, clocks)
    cone = [
        name, clocks,
        (("--depth",), dict(type=int, default=6)),
        (("--through-regs",), dict(action="store_true", help="do not stop at registers")),
        (("--data-only",), dict(action="store_true", help="ignore control dependencies")),
    ]
    add("fanin", "cone of logic that drives a signal, up to registers", *cone)
    add("fanout", "cone of logic that a signal drives, up to registers", *cone)
    add("path", "shortest data-flow path between two signals",
        (("src",), {}), (("dst",), {}), clocks)
    add("macros", "definition and uses of a macro", name)
    add("includes", "who includes a file, or what a file includes", name)
    add("sql", "run a read-only SQL query on the index", (("statement",), {}))
    add("schema", "print the index schema, for use with sql")
    return p


def run(argv: list[str]) -> int:
    p = parser()
    if not argv:
        p.print_help()
        return 2
    if argv[0] == "build":
        from . import index

        args = argv[1:]
        db_path = db.DEFAULT_DB
        if args[:1] == ["--db"] and len(args) > 1:
            db_path, args = args[1], args[2:]
        if not args or args in (["-h"], ["--help"]):
            print("usage: slang-scope build [--db FILE] <slang arguments>\n"
                  "       e.g. slang-scope build -f files.f --top soc_top", file=sys.stderr)
            return 2
        try:
            stats = index.build(args, db_path)
        except index.BuildError as ex:
            print(f"slang-scope: build failed: {ex}", file=sys.stderr)
            return 1
        tops = stats["tops"].split()
        shown = " ".join(tops[:6]) + (f" (+{len(tops) - 6} more)" if len(tops) > 6 else "")
        print(f"indexed {stats['instances']} instances ({stats['bodies']} elaborations) of "
              f"top {shown or '(none)'} into {db_path} in "
              f"{float(stats['elab_seconds']) + float(stats['index_seconds']):.1f}s; "
              f"slang reported {stats['errors']} errors, {stats['warnings']} warnings")
        n_missing = len(stats["load_problems"].splitlines())
        if n_missing:
            print(f"warning: {n_missing} inputs could not be loaded; the index covers the rest")
        if int(stats["errors"]):
            print("the index is usable despite the errors; see `slang-scope diags --errors`")
        return 0

    a = p.parse_args(argv)
    out = query.Output(a.limit, a.json)
    try:
        ix = Index(a.db)
        c = a.cmd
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
            query.tree(ix, out, a.path, a.depth)
        elif c == "show":
            query.show(ix, out, a.name)
        elif c == "outline":
            query.outline(ix, out, a.name)
        elif c in ("drivers", "loads"):
            query.trace_step(ix, out, a.name, c == "loads", a.clocks)
        elif c in ("fanin", "fanout"):
            query.trace_cone(ix, out, a.name, c == "fanout", a.depth, a.through_regs,
                             a.data_only, a.clocks)
        elif c == "path":
            query.trace_path(ix, out, a.src, a.dst, a.clocks)
        elif c == "macros":
            query.macros(ix, out, a.name)
        elif c == "includes":
            query.includes(ix, out, a.name)
        elif c == "sql":
            query.sql(ix, out, a.statement)
        elif c == "schema":
            query.schema(ix, out)
        if c not in ("status", "schema") and not a.json:
            stale = db.stale_files(ix.con, 1)
            if stale:
                print(f"slang-scope: warning: index is stale ({stale[0]} changed); rebuild",
                      file=sys.stderr)
    except (QueryError, db.IndexError_) as ex:
        print(f"slang-scope: {ex}", file=sys.stderr)
        return 1
    text = out.render()
    if text:
        print(text)
    return 0


def main() -> None:
    try:
        sys.exit(run(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)


if __name__ == "__main__":
    main()
