"""Build the index: slang elaboration -> SQLite facts.

slang analyses each distinct elaboration of a module once (the "canonical body") and marks
every other identical instance as a copy. The index follows the same model: symbols,
processes and data flow are stored once per body, and the instance tree refers to bodies.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
import time
import traceback

import pyslang
from pyslang import ast

from . import __version__, db
from .exprtree import Builder

SK, EK, STK = ast.SymbolKind, ast.ExpressionKind, ast.StatementKind
YK = pyslang.syntax.SyntaxKind
SKIP = ast.VisitAction.Skip

MAX_INSTANCES = 5_000_000
MAX_TEXT = 160
MAX_FIELDS = 4000  # members recorded per struct type

PROC_KIND = {
    ast.ProceduralBlockKind.Initial: "initial",
    ast.ProceduralBlockKind.Final: "final",
    ast.ProceduralBlockKind.Always: "always",
    ast.ProceduralBlockKind.AlwaysComb: "always_comb",
    ast.ProceduralBlockKind.AlwaysLatch: "always_latch",
    ast.ProceduralBlockKind.AlwaysFF: "always_ff",
}
DIRECTION = {
    ast.ArgumentDirection.In: "in",
    ast.ArgumentDirection.Out: "out",
    ast.ArgumentDirection.InOut: "inout",
    ast.ArgumentDirection.Ref: "ref",
}
SELECTS = (EK.ElementSelect, EK.RangeSelect, EK.MemberAccess)
VALUES = (EK.NamedValue, EK.HierarchicalValue)
SIGNAL_KINDS = (SK.Variable, SK.Net)
INCDEC = (ast.UnaryOperator.Postincrement, ast.UnaryOperator.Preincrement,
          ast.UnaryOperator.Postdecrement, ast.UnaryOperator.Predecrement)
TRAN_GATES = {"tran", "rtran", "tranif0", "tranif1", "rtranif0", "rtranif1"}
MUTATORS = {"push_back", "push_front", "pop_back", "pop_front", "insert", "delete", "sort",
            "rsort", "reverse", "shuffle"}
STRUCT_KINDS = tuple(getattr(SK, n) for n in (
    "PackedStructType", "UnpackedStructType", "PackedUnionType", "UnpackedUnionType")
    if hasattr(SK, n))
AEK = ast.AssertionExprKind
ASSERT_KIND = {
    ast.AssertionKind.Assert: "assert", ast.AssertionKind.Assume: "assume",
    ast.AssertionKind.CoverProperty: "cover", ast.AssertionKind.CoverSequence: "cover",
    ast.AssertionKind.Restrict: "assume", ast.AssertionKind.Expect: "assert",
}
# kinds of symbol whose uses are also recorded from the syntax tree, by name
DECL_REF_KINDS = {"param": "x", "localparam": "x", "enum": "x", "function": "x",
                  "typedef": "t", "typeparam": "t"}
LITERALS = tuple(getattr(EK, n) for n in ("IntegerLiteral", "UnbasedUnsizedIntegerLiteral")
                 if hasattr(EK, n))
LOOPS = (STK.ForLoop, STK.RepeatLoop, STK.ForeachLoop, STK.WhileLoop, STK.DoWhileLoop,
         STK.ForeverLoop)


def json_tree(obj) -> str | None:
    return None if obj is None else json.dumps(obj, separators=(",", ":"))


class BuildError(Exception):
    pass


def squash(text: str, limit: int = MAX_TEXT) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


class Body:
    """Per-body state while it is being indexed."""

    def __init__(self, bid: int, prefix: str):
        self.id = bid
        self.prefix = prefix  # hierarchical path prefix of members, with separator
        self.syms: dict = {}  # Symbol -> sym id
        self.symrow: dict[int, list] = {}
        self.child_rels: list[str] = []
        self.ifports: list[tuple[str, str]] = []  # (port name, target instance path)
        self.tcache: dict = {}
        self.procs: list = []
        self.assigns: list = []
        self.gates: list = []
        self.aliases: list = []
        self.net_inits: list = []
        self.scopes: list = []
        self.ports: list = []
        self.loop_vars: set = set()
        self.wrote: dict[int, list] = {}  # sym id -> bit ranges written (self-check only)
        self.no_slang_driver: set[int] = set()  # sym ids slang's analysis does not cover
        self.sub_rels: list[str] = []  # 'name.' of each function / task
        self.subs: list = []
        self.rels: set[str] = set()  # names of the signals, to keep them unique
        self.var_inits: list = []


class Indexer:
    def __init__(self, drv, comp, am, con, *, check: bool = False):
        self.drv, self.comp, self.am, self.con = drv, comp, am, con
        # self-check: compare the drivers in the index with slang's own driver analysis
        self.check = check
        self.check_stats = {"signals": 0, "missed": 0, "extra": 0}
        self.check_examples: list[str] = []
        self.n_dead_branches = 0
        self._conn_out = False
        self.sm = drv.sourceManager
        self.root = comp.getRoot()
        self.ectx = ast.EvalContext(ast.ASTContext(self.root, ast.LookupLocation.max))
        self.files: dict[str, int] = {}
        self.buf_file: dict[int, int | None] = {}
        self.buf_text: dict[int, str | None] = {}
        self.symid: dict = {}  # Symbol -> sym id, all bodies
        self.symkind: dict[int, str] = {}
        self.decl_names: dict = {}  # definition syntax -> identifiers in its declarations
        self.body_ids: dict = {}  # body Symbol -> body id
        self.body_rows: dict[int, list] = {}
        self.indexed: set[int] = set()
        self.queue: list = []
        self.next_id = dict(sym=0, child=0, proc=0, flow=0, conn=0, ctx=0)
        self.pending_refs: list = []
        self.warnings: list[str] = []
        self.n_walk_fallback = 0
        self._out: list = []
        self._leaf_table = {
            EK.NamedValue: self._leaf_value,
            EK.HierarchicalValue: self._leaf_value,
            EK.ElementSelect: self._leaf_select,
            EK.RangeSelect: self._leaf_select,
            EK.MemberAccess: self._leaf_select,
            EK.Call: self._leaf_call,
            EK.ConditionalOp: self._leaf_cond,
            EK.AssertionInstance: self._leaf_property,
        }
        self._ctl: list | None = None
        self._aclk: list | None = None  # clocks / disable conditions met inside an assertion
        self._adis: list | None = None
        self._sub_reads: dict = {}
        self.type_ids: dict = {}
        self.n_types = 0
        # row buffers
        self.rows: dict[str, list] = {
            k: [] for k in ("sym", "child", "child_ifconn", "proc", "flow", "access", "conn",
                            "conn_sym", "ref", "ctx", "ctrl", "field", "type", "gen")
        }

    # ---------------------------------------------------------------- utilities

    def new_id(self, kind: str) -> int:
        self.next_id[kind] += 1
        return self.next_id[kind]

    def warn(self, msg: str) -> None:
        if len(self.warnings) < 50:
            self.warnings.append(msg)

    def file_id(self, path: str) -> int:
        path = os.path.normpath(path)
        fid = self.files.get(path)
        if fid is None:
            fid = len(self.files) + 1
            self.files[path] = fid
            try:
                st = os.stat(path)
                mtime, size = st.st_mtime, st.st_size
            except OSError:
                mtime, size = None, None
            digest = db.file_hash(path) if mtime is not None else None
            self.con.execute("INSERT INTO file VALUES (?,?,?,?,?)",
                             (fid, path, mtime, size, digest))
        return fid

    def buffer_file(self, buf) -> int | None:
        b = buf.id
        if b in self.buf_file:
            return self.buf_file[b]
        fid = None
        try:
            path = str(self.sm.getFullPath(buf))
            if not path or path == ".":
                path = self.sm.getRawFileName(buf)
            if path:
                fid = self.file_id(path)
        except Exception:
            fid = None
        self.buf_file[b] = fid
        return fid

    def loc(self, location) -> tuple[int | None, int | None, int | None]:
        """(file id, line, column) of a source location; macro locations map to their use."""
        try:
            if not location:
                return (None, None, None)
            sm = self.sm
            if sm.isMacroLoc(location):
                location = sm.getFullyExpandedLoc(location)
            fid = self.buffer_file(location.buffer)
            if fid is None:
                return (None, None, None)
            return (fid, sm.getLineNumber(location), sm.getColumnNumber(location))
        except Exception:
            return (None, None, None)

    def end_line(self, node) -> int | None:
        try:
            syn = node.syntax
            if syn is None:
                return None
            return self.loc(syn.sourceRange.end)[1]
        except Exception:
            return None

    def text(self, node) -> str | None:
        """Source text of an expression / timing control, without leading comments."""
        try:
            rng = node.sourceRange
            start, end = rng.start, rng.end
            sm = self.sm
            if start and end and not sm.isMacroLoc(start) and not sm.isMacroLoc(end):
                b = start.buffer.id
                if b == end.buffer.id and end.offset > start.offset:
                    src = self.buf_text.get(b)
                    if src is None and b not in self.buf_text:
                        try:
                            src = sm.getSourceText(start.buffer)
                        except Exception:
                            src = None
                        self.buf_text[b] = src
                    if src is not None and src.isascii():
                        return squash(src[start.offset:end.offset])
        except Exception:
            pass
        try:
            syn = node.syntax
            if syn is not None:
                return squash(str(syn))
        except Exception:
            pass
        return None

    # ------------------------------------------------------------------ bodies

    def body_id(self, body_sym, def_name: str, kind: str, canon_path: str | None) -> int:
        bid = self.body_ids.get(body_sym)
        if bid is None:
            bid = len(self.body_ids) + 1
            self.body_ids[body_sym] = bid
            self.body_rows[bid] = [bid, def_name, kind, canon_path]
        elif canon_path is not None and self.body_rows[bid][3] is None:
            self.body_rows[bid][3] = canon_path
        return bid

    def instance_body(self, inst) -> tuple[int, bool]:
        """Body id of an instance and whether this instance is the canonical one."""
        canon = inst.canonicalBody
        d = inst.definition
        kind = str(d.definitionKind).rsplit(".", 1)[-1].lower()
        if canon is not None:
            return self.body_id(canon, d.name, kind, None), False
        return self.body_id(inst.body, d.name, kind, inst.hierarchicalPath), True

    def rel(self, B: Body, sym) -> str:
        p = sym.hierarchicalPath
        return p[len(B.prefix):] if p.startswith(B.prefix) else p

    # ----------------------------------------------------------------- symbols

    def add_sym(self, B: Body, s, kind: str, *, dirn=None, type_=None, width=None, value=None,
                rel: str | None = None, overridden=None) -> int:
        sid = self.new_id("sym")
        fid, line, _ = self.loc(s.location)
        if rel is None:
            rel = self.rel(B, s)
        if kind in ("net", "var"):
            # two variables of unnamed blocks can have the same path: keep names unique
            if rel in B.rels:
                rel = f"{rel}@{line}"
                n = 2
                while rel in B.rels:
                    rel = f"{rel.rsplit('@', 1)[0]}@{line}.{n}"
                    n += 1
            B.rels.add(rel)
        type_id = self.struct_type(s) if kind in ("net", "var") else None
        row = [sid, B.id, rel, s.name, kind, dirn, type_, width, value, fid, line, overridden,
               type_id]
        self.rows["sym"].append(row)
        B.syms[s] = sid
        B.symrow[sid] = row
        self.symid[s] = sid
        self.symkind[sid] = kind
        return sid

    def struct_type(self, s) -> int | None:
        """Id of the shape of a signal's type (see the type table), None for a plain bit."""
        try:
            return self.type_id(s.type)
        except Exception as ex:
            self.warn(f"type of {s.name}: {ex!r}")
            return None

    def type_id(self, t) -> int | None:
        ct = t.canonicalType
        if ct in self.type_ids:
            return self.type_ids[ct]
        self.type_ids[ct] = None  # a type cannot contain itself, but be safe
        k = ct.kind
        width = ct.selectableWidth
        row = None
        if k in (SK.PackedArrayType, SK.FixedSizeUnpackedArrayType):
            rng = ct.range
            row = ("p" if k == SK.PackedArrayType else "u", rng.left, rng.right,
                   self.type_id(ct.elementType), width)
        elif k in STRUCT_KINDS:
            fields = []
            for f in ct:
                if f.kind != SK.Field or len(fields) >= MAX_FIELDS:
                    continue
                w = f.type.selectableWidth
                if w:
                    fields.append((f.name, f.bitOffset, f.bitOffset + w - 1,
                                   self.type_id(f.type)))
            if fields:
                row = ("s", None, None, None, width)
        elif ct.isIntegral and width and width > 1:
            row = ("p", width - 1, 0, None, width)  # int, byte, an enum, ...
        if row is None:
            return None
        self.n_types += 1
        tid = self.n_types
        self.rows["type"].append((tid, *row))
        if row[0] == "s":
            self.rows["field"].extend((tid, *f) for f in fields)
        self.type_ids[ct] = tid
        return tid

    def type_info(self, s) -> tuple[str | None, int | None]:
        try:
            t = s.type
            width = t.selectableWidth or t.bitstreamWidth or t.bitWidth or None
            text = str(t)
            # a named struct / enum prints its whole body before the name: keep the name
            name = text.rsplit("}", 1)[-1]
            if name and name != text and "$" not in name:
                text = name
            return squash(text, 120), width
        except Exception:
            return None, None

    def on_value(self, B: Body, s):
        if s in self.symid:
            return SKIP
        k = s.kind
        if k == SK.Variable:
            try:
                if s.lifetime == ast.VariableLifetime.Automatic:
                    return SKIP
            except Exception:
                pass
        type_, width = self.type_info(s)
        self.add_sym(B, s, "net" if k == SK.Net else "var", type_=type_, width=width)
        if k == SK.Net:
            try:
                if s.initializer is not None:
                    B.net_inits.append(s)
            except Exception:
                pass
            return SKIP
        try:
            if s.initializer is not None:
                B.var_inits.append(s)
        except Exception:
            pass
        return None

    def on_param(self, B: Body, s):
        if s in self.symid:
            return None
        type_, width = self.type_info(s)
        try:
            value = squash(str(s.value), 200)
        except Exception:
            value = None
        try:
            kind = "localparam" if s.isLocalParam else "param"
        except Exception:
            kind = "param"
        try:
            overridden = int(s.isOverridden)
        except Exception:
            overridden = None
        self.add_sym(B, s, kind, type_=type_, width=width, value=value, overridden=overridden)
        return None

    def on_typeparam(self, B: Body, s):
        if s in self.symid:
            return None
        try:
            value = squash(str(s.targetType.type), 200)
        except Exception:
            value = None
        self.add_sym(B, s, "typeparam", value=value)
        return None

    def on_typedef(self, B: Body, s):
        if s in self.symid:
            return None
        try:
            t = s.targetType.type
            type_, width = squash(str(t.canonicalType), 300), (t.bitstreamWidth or None)
        except Exception:
            type_, width = None, None
        self.add_sym(B, s, "typedef", type_=type_, width=width)
        return None

    def on_enum(self, B: Body, s):
        if s in self.symid:
            return None
        try:
            value = squash(str(s.value), 80)
        except Exception:
            value = None
        type_, width = self.type_info(s)
        self.add_sym(B, s, "enum", type_=type_, width=width, value=value, rel=s.name)
        return None

    def on_transparent(self, B: Body, s):
        """Enum values are visible in the enclosing scope through a transparent member."""
        try:
            w = s.wrapped
            if w.kind == SK.EnumValue:
                self.on_enum(B, w)
        except Exception:
            pass
        return None

    def on_subroutine(self, B: Body, s):
        try:
            B.sub_rels.append(self.rel(B, s) + ".")
            B.subs.append(s)
        except Exception:
            pass
        if s not in self.symid and self.loc(s.location)[0] is not None:  # not a built-in
            try:
                kind = "task" if s.subroutineKind == ast.SubroutineKind.Task else "function"
            except Exception:
                kind = "function"
            try:
                type_ = squash(str(s.returnType), 120) if kind == "function" else None
            except Exception:
                type_ = None
            self.add_sym(B, s, kind, type_=type_)
        return SKIP

    def on_ifport(self, B: Body, s):
        if s in self.symid:
            return None
        try:
            d = s.interfaceDef
            type_ = d.name if d is not None else "interface"
            if s.modport:
                type_ += "." + s.modport
        except Exception:
            type_ = "interface"
        self.add_sym(B, s, "ifport", type_=type_)
        return None

    # ------------------------------------------------------- expression leaves

    def _leaf_value(self, e):
        try:
            self._out.append((e.symbol, None, None, e.sourceRange.start))
        except Exception:
            pass

    def _leaf_call(self, e):
        """A user function call: a reference to the function, plus the signals outside the
        function that its body reads (the arguments are visited as usual)."""
        try:
            if e.isSystemCall:
                return
            sub = e.subroutine
            self._out.append((sub, None, None, e.sourceRange.start))
            self._out.extend(self.sub_reads(sub))
        except Exception:
            pass

    def sub_reads(self, sub) -> list:
        """Leaves of a function / task body, nested calls included. Arguments and locals
        are dropped later because they are not signals of any body."""
        got = self._sub_reads.get(sub)
        if got is None:
            self._sub_reads[sub] = got = []  # also stops recursion
            saved, self._out = self._out, got
            saved_ctl, self._ctl = self._ctl, None
            try:
                sub.body.visit(lookup_table=self._leaf_table)
            except Exception:
                pass
            finally:
                self._out, self._ctl = saved, saved_ctl
        return got

    def on_task_call(self, B: Body, pid: int, e, ctx, clocks, written: set) -> bool:
        """A task / function call statement with output arguments: every output depends on
        every input and on what the body reads. False when there is nothing to record."""
        if e.isSystemCall:
            return False
        targets: list = []
        reads: list = []
        idx: list = []
        formals = list(e.subroutine.arguments)
        for n, arg in enumerate(e.arguments):
            d = formals[n].direction if n < len(formals) else None
            if arg.kind == EK.Assignment:  # output argument, as slang binds it
                arg = arg.left
            if d in (ast.ArgumentDirection.Out, ast.ArgumentDirection.InOut,
                     ast.ArgumentDirection.Ref):
                self.lvalue(arg, targets, idx)
                if d == ast.ArgumentDirection.Out:
                    continue
            reads.extend(self.leaves(arg))
        if not targets:
            return False
        reads.append((e.subroutine, None, None, e.sourceRange.start))
        reads.extend(self.sub_reads(e.subroutine))
        self.note_refs(B, targets, "w")
        self.note_refs(B, reads, "r")
        self.note_refs(B, idx, "c")
        for t in targets:
            written.add(t[0])
        self.add_flow(B, pid, e.sourceRange.start, targets, reads, idx, clocks, ctx)
        return True

    def _leaf_cond(self, e):
        """a ? b : c reads a as control when the caller asked for the split."""
        if self._ctl is None:
            return None
        out = self._out
        try:
            self._out = self._ctl
            for c in e.conditions:
                c.expr.visit(lookup_table=self._leaf_table)
            self._out = out
            e.left.visit(lookup_table=self._leaf_table)
            e.right.visit(lookup_table=self._leaf_table)
        finally:
            self._out = out
        return SKIP

    def _leaf_property(self, e):
        """A property or sequence instance: the signals are in its body."""
        try:
            self.assertion_walk(e.body, 0)
        except Exception:
            pass
        return SKIP

    def assertion_walk(self, a, depth: int) -> None:
        """Visit the expressions of an assertion expression tree (pyslang cannot visit it)."""
        if a is None or depth > 64:
            return
        kind = getattr(a, "kind", None)
        if kind == AEK.Clocking and self._aclk is not None:
            # the clock of a named property or sequence is a clock, not something it reads
            self._aclk.extend(self.leaves_timing(a.clocking))
            self.assertion_walk(a.expr, depth + 1)
            return
        if kind == AEK.DisableIff and self._adis is not None:
            self._adis.extend(self.leaves(a.condition))
            self.assertion_walk(a.expr, depth + 1)
            return
        for name in ("expr", "left", "right", "condition", "ifExpr", "elseExpr", "seq",
                     "sequence", "defaultCase", "body"):
            v = getattr(a, name, None)
            if v is None:
                continue
            if isinstance(v, ast.Expression):
                v.visit(lookup_table=self._leaf_table)
            elif isinstance(v, ast.AssertionExpr):
                self.assertion_walk(v, depth + 1)
        for name in ("elements", "items", "matchItems", "expressions"):
            for item in getattr(a, name, None) or ():
                if isinstance(item, ast.Expression):
                    item.visit(lookup_table=self._leaf_table)
                else:
                    self.assertion_walk(item, depth + 1)
        if getattr(a, "kind", None) == AEK.Clocking:
            a.clocking.visit(lookup_table=self._leaf_table)

    def assertion_leaves(self, a) -> list:
        out: list = []
        saved, self._out = self._out, out
        saved_ctl, self._ctl = self._ctl, None
        try:
            self.assertion_walk(a, 0)
        except Exception as ex:
            self.warn(f"assertion walk failed: {ex!r}")
        finally:
            self._out, self._ctl = saved, saved_ctl
        return out

    def _leaf_select(self, e):
        try:
            vp = ast.ValuePath(e, self.ectx)
            root = vp.rootSymbol
            if root is None or not vp.isFullyStatic:
                return None
            lo, hi = vp.lspBounds
        except Exception:
            return None
        self._out.append((root, lo, hi, e.sourceRange.start))
        return SKIP

    def leaves(self, expr, ctl: list | None = None) -> list:
        """Symbols read by an expression: (symbol, lo, hi, location). lo is None = whole.

        With ctl, the conditions of ?: operators go there instead of into the result.
        """
        out: list = []
        if expr is None:
            return out
        saved, self._out = self._out, out
        saved_ctl, self._ctl = self._ctl, ctl
        try:
            expr.visit(lookup_table=self._leaf_table)
        except Exception as ex:
            self.warn(f"expression walk failed: {ex!r}")
        finally:
            self._out, self._ctl = saved, saved_ctl
        return out

    def conn_pieces(self, e, off: int = 0) -> list | None:
        """A port connection as (symbol, lo, hi, location, port bit of lo), or None when the
        expression is more than a select or a concatenation of selects."""
        k = e.kind
        if k == EK.Conversion:
            if e.operand.type.bitstreamWidth != e.type.bitstreamWidth:
                return None
            return self.conn_pieces(e.operand, off)
        if k in VALUES:
            return [(e.symbol, None, None, e.sourceRange.start, off)]
        if k in SELECTS:
            vp = ast.ValuePath(e, self.ectx)
            if vp.rootSymbol is None or not vp.isFullyStatic:
                return None
            lo, hi = vp.lspBounds
            return [(vp.rootSymbol, lo, hi, e.sourceRange.start, off)]
        if k == EK.Concatenation:
            out: list = []
            for o in reversed(list(e.operands)):
                width = o.type.bitstreamWidth
                part = self.conn_pieces(o, off) if width else None
                if part is None:
                    return None
                out += part
                off += width
            return out
        return None

    def lvalue(self, e, targets: list, reads: list) -> None:
        """Split an assignment target into written symbols and index-expression reads."""
        k = e.kind
        if k == EK.Concatenation:
            for o in e.operands:
                self.lvalue(o, targets, reads)
        elif k == EK.Conversion:
            self.lvalue(e.operand, targets, reads)
        elif k in VALUES:
            targets.append((e.symbol, None, None, e.sourceRange.start))
        elif k in SELECTS:
            root = None
            try:
                vp = ast.ValuePath(e, self.ectx)
                root = vp.rootSymbol
                static = vp.isFullyStatic
                bounds = vp.lspBounds if static else None
            except Exception:
                root = None
            if root is None:
                targets.extend(self.leaves(e))
            elif bounds is not None:
                targets.append((root, bounds[0], bounds[1], e.sourceRange.start))
            else:
                targets.append((root, None, None, e.sourceRange.start))
                reads.extend(x for x in self.leaves(e) if x[0] != root)
        else:
            targets.extend(self.leaves(e))

    # ------------------------------------------------------ target classifying

    def target(self, B: Body, s):
        """Where a symbol lives relative to body B: (sym_id, fkind, fa, fb) or None."""
        sid = B.syms.get(s)
        if sid is not None:
            return (sid, None, None, None) if B.symrow[sid][4] in ("net", "var") else None
        try:
            return B.tcache[s]
        except KeyError:
            pass
        res = self._classify(B, s)
        B.tcache[s] = res
        return res

    def _classify(self, B: Body, s):
        try:
            k = s.kind
            if k == SK.ModportPort:
                s = s.internalSymbol
                if s is None:
                    return None
                k = s.kind
                sid = B.syms.get(s)
                if sid is not None:
                    return (sid, None, None, None)
            if k not in SIGNAL_KINDS or s in B.loop_vars:
                return None
            if (k == SK.Variable and s.lifetime == ast.VariableLifetime.Automatic
                    and not self.block_local(B, s)):
                return None
            p = s.hierarchicalPath
        except Exception:
            return None
        if p.startswith(B.prefix):
            rel = p[len(B.prefix):]
            for crel in B.child_rels:
                if rel.startswith(crel) and rel[len(crel):len(crel) + 1] in (".", "["):
                    return (None, "down", rel, None)
            # declared inside a procedural block of this body
            type_, width = self.type_info(s)
            sid = self.add_sym(B, s, "net" if k == SK.Net else "var", type_=type_, width=width,
                               rel=rel)
            return (sid, None, None, None)
        for pname, tpath in B.ifports:
            if p.startswith(tpath) and p[len(tpath):len(tpath) + 1] in (".", "["):
                return (None, "port", pname, p[len(tpath):].lstrip("."))
        if "::" in p:
            return None
        return (None, "abs", p, None)

    def block_local(self, B: Body, s) -> bool:
        """An automatic variable of a procedural block (not of a function or task)."""
        try:
            p = s.hierarchicalPath
        except Exception:
            return False
        if not p.startswith(B.prefix):
            return False
        rel = p[len(B.prefix):]
        return not any(rel.startswith(sub) for sub in B.sub_rels)

    def bind_target(self, sym) -> str | None:
        """The target of the bind directive that created an instance, as written."""
        try:
            node = sym.syntax
            for _ in range(3):
                node = node.parent
                if node is None:
                    return None
                if node.kind == pyslang.syntax.SyntaxKind.BindDirective:
                    text = str(node.target).strip()
                    if node.targetInstances is not None:
                        text += " " + " ".join(str(node.targetInstances).split())
                    return squash(" ".join(text.split()), 200)
        except Exception:
            pass
        return None

    def note_refs(self, B: Body, items, role: str) -> None:
        for item in items:
            s, location = item[0], item[3]
            fid, line, col = self.loc(location)
            if fid is None:
                continue
            sid = B.syms.get(s)
            if sid is None:
                sid = self.symid.get(s)
            if sid is not None:
                self.rows["ref"].append((sid, fid, line, col, role))
            else:
                self.pending_refs.append((s, fid, line, col, role))

    def emit(self, table: str, owner: int, role, B: Body, items) -> set:
        """Write access / conn_sym rows for classified leaves. Returns the symbols written."""
        seen = set()
        rows = self.rows[table]
        for item in items:
            s, lo, hi = item[:3]
            t = self.target(B, s)
            if t is None:
                continue
            off = item[4] if len(item) > 4 else None
            key = (t, lo, hi, off)
            if key in seen:
                continue
            seen.add(key)
            if self.check and t[0] is not None and (
                    role == "w" or (table == "conn_sym" and self._conn_out)):
                B.wrote.setdefault(t[0], []).append((lo, hi))
            if table == "conn_sym":
                rows.append((owner, *t, lo, hi, off))
            elif role is None:
                rows.append((owner, *t, lo, hi))
            else:
                rows.append((owner, role, *t, lo, hi))
        return seen

    # ------------------------------------------------------------------- flows

    def add_flow(self, B: Body, proc_id: int, location, targets, reads, ctrl, clocks=(),
                 ctx: int | None = None, kind: str | None = None, rhs=None) -> None:
        """rhs: the right-hand side expression; its text is kept when it reads no signal."""
        if not targets and kind is None:
            return
        fid = self.new_id("flow")
        f, line, _ = self.loc(location)
        value = None
        if rhs is not None and not any(self.target(B, r[0]) is not None for r in reads):
            value = self.text(rhs)
            if value is not None:
                value = squash(value, 60)
        self.rows["flow"].append((fid, proc_id, B.id, f, line, ctx, kind, value))
        self.emit("access", fid, "w", B, targets)
        self.emit("access", fid, "r", B, reads)
        if ctrl:
            self.emit("access", fid, "c", B, ctrl)
        if clocks:
            self.emit("access", fid, "k", B, clocks)

    def on_assign(self, B: Body, proc_id: int, e, ctx, clocks, written: set) -> None:
        targets: list = []
        idx: list = []
        self.lvalue(e.left, targets, idx)
        sel: list = []
        reads = self.leaves(e.right, sel)
        rhs = e.right
        try:
            if e.isCompound:
                reads = reads + targets
                rhs = None
        except Exception:
            pass
        if any(self.target(B, r[0]) is not None for r in sel):
            rhs = None  # a ?: on a signal: not one constant
        idx += sel
        self.note_refs(B, targets, "w")
        self.note_refs(B, reads, "r")
        self.note_refs(B, idx, "c")
        for t in targets:
            written.add(t[0])
        self.add_flow(B, proc_id, e.sourceRange.start, targets, reads, idx, clocks, ctx,
                      rhs=rhs)

    def assert_parts(self, st):
        """(kind, clock timing control or None, clock leaves, disable leaves, read leaves)."""
        kind = ASSERT_KIND.get(st.assertionKind, "assert")
        if st.kind == STK.ImmediateAssertion:
            return kind, None, [], [], self.leaves(st.cond)
        e = st.propertySpec
        timing, clk, dis = None, [], []
        for _ in range(8):
            if e.kind == AEK.Clocking:
                timing = timing or e.clocking
                clk += self.leaves_timing(e.clocking)
                e = e.expr
            elif e.kind == AEK.DisableIff:
                dis += self.leaves(e.condition)
                e = e.expr
            else:
                break
        self._aclk, self._adis = [], []
        try:
            reads = self.assertion_leaves(e)
            clk += self._aclk
            dis += self._adis
        finally:
            self._aclk = self._adis = None
        return kind, timing, clk, dis, reads

    def on_assert(self, B: Body, pid: int, st, ctx) -> None:
        kind, _timing, clk, dis, reads = self.assert_parts(st)
        self.note_refs(B, reads, "r")
        self.note_refs(B, dis, "c")
        self.note_refs(B, clk, "k")
        self.add_flow(B, pid, st.sourceRange.start, [], reads, dis, clk, ctx, kind)

    def trees(self, B: Body) -> Builder:
        """Evaluable trees of the expressions of body B (the ctx table's expr)."""
        return Builder(self.ectx, lambda s: self.target(B, s), self.text)

    def cond(self, B: Body, pid: int, ctx: int | None, *exprs, kind: str | None = None,
             text: str | None = None, expr=None) -> int | None:
        """Open a condition context below ctx for the signals these expressions read.
        expr: a function giving the level's evaluable tree, called only if the level is
        opened."""
        items: list = []
        for e in exprs:
            if e is not None:
                items.extend(self.leaves(e))
        if not items:
            return ctx
        self.note_refs(B, items, "c")
        cid = self.new_id("ctx")
        if not self.emit("ctrl", cid, None, B, items):
            self.next_id["ctx"] -= 1
            return ctx
        tree = None
        if expr is not None:
            try:
                tree = json_tree(expr())
            except Exception as ex:
                self.warn(f"condition tree: {ex!r}")
        self.rows["ctx"].append((cid, ctx, pid, B.id, kind, text, tree))
        return cid

    def branch(self, B: Body, pid: int, ctx: int | None, parent: int | None, kind: str,
               text: str | None = None, item: int | None = None) -> int | None:
        """A level that only says which branch of ctx its flows are in. parent is the
        context the condition was opened in: when they are the same, the condition reads no
        signal and there is nothing to hang the branch on."""
        if ctx is None or ctx == parent:
            return ctx
        cid = self.new_id("ctx")
        tree = None if item is None else json_tree({"item": item})
        self.rows["ctx"].append((cid, ctx, pid, B.id, kind, text, tree))
        return cid

    def named_case(self, st) -> bool:
        """A case over an enum or a constant, or whose items are all enum values /
        parameters."""
        try:
            sel = st.expr
            while sel.kind == EK.Conversion:
                sel = sel.operand
            if sel.type.isEnum or sel.kind in LITERALS:
                return True  # case (1'b1): the items are the conditions
            n = 0
            for item in st.items:
                for e in item.expressions:
                    while e.kind == EK.Conversion:
                        e = e.operand
                    if e.kind != EK.NamedValue or e.symbol.kind not in (SK.EnumValue,
                                                                        SK.Parameter):
                        return False
                    n += 1
            return n > 0
        except Exception:
            return False

    def texts(self, exprs, limit: int = 80, sep: str = ", ") -> str | None:
        parts = [self.text(e) for e in exprs if e is not None]
        if not parts or any(p is None for p in parts):
            return None
        return squash(sep.join(parts), limit)

    def const_cond(self, exprs) -> bool | None:
        """Value of an if condition that slang folded to a constant, else None."""
        try:
            verdict = True
            for e in exprs:
                v = self.const_value(e)
                if v is None:
                    return None
                verdict = verdict and v
            return verdict
        except Exception:
            return None

    def const_value(self, e, top: bool = True) -> bool | None:
        """Truth of an expression when it is known at elaboration: a folded constant, or
        `x && 0` / `x || 1` / `!const`, which is as far as slang's own analysis goes."""
        c = e.constant
        if c is None and not top:
            # slang folds only the whole condition: evaluate the operand ourselves
            try:
                c = e.eval(ast.EvalContext(ast.ASTContext(self.comp.getRoot(),
                                                          ast.LookupLocation.max)))
            except Exception:
                c = None
        if c is not None and bool(c):
            return True if c.isTrue() else False if c.isFalse() else None
        if e.kind == EK.BinaryOp:
            op = e.op
            if op in (ast.BinaryOperator.LogicalAnd, ast.BinaryOperator.LogicalOr):
                a, b = self.const_value(e.left, False), self.const_value(e.right, False)
                dominant = op == ast.BinaryOperator.LogicalOr
                if a is dominant or b is dominant:
                    return dominant
                if a is not None and b is not None:
                    return not dominant
        elif e.kind == EK.UnaryOp and e.op == ast.UnaryOperator.LogicalNot:
            v = self.const_value(e.operand, False)
            return None if v is None else not v
        return None

    def walk(self, B: Body, pid: int, st, ctx, clocks, written: set) -> None:
        k = st.kind
        if k == STK.List:
            for s in st.list:
                self.walk(B, pid, s, ctx, clocks, written)
        elif k == STK.Block:
            self.walk(B, pid, st.body, ctx, clocks, written)
        elif k == STK.ExpressionStatement:
            e = st.expr
            if e.kind == EK.Assignment:
                self.on_assign(B, pid, e, ctx, clocks, written)
            elif e.kind == EK.Call and self.on_task_call(B, pid, e, ctx, clocks, written):
                pass
            else:
                self.walk_other(B, pid, e, ctx, clocks, written)
        elif k == STK.Timed:
            self.walk(B, pid, st.stmt, ctx, clocks, written)
        elif k == STK.Conditional:
            exprs = [x.expr for x in st.conditions]
            taken = self.const_cond(exprs)
            if taken is not None:
                # decided at elaboration (a parameter): only one branch exists in this body
                self.n_dead_branches += 1
                for e in exprs:
                    self.note_refs(B, self.leaves(e), "c")
                live = st.ifTrue if taken else st.ifFalse
                if live is not None:
                    self.walk(B, pid, live, ctx, clocks, written)
                return
            c = self.cond(B, pid, ctx, *exprs, kind="if", text=self.texts(exprs, sep=" &&& "),
                          expr=lambda: self.trees(B).all_of(exprs))
            self.walk(B, pid, st.ifTrue, c, clocks, written)
            if st.ifFalse is not None:
                self.walk(B, pid, st.ifFalse, self.branch(B, pid, c, ctx, "else"), clocks,
                          written)
        elif k == STK.Case:
            exprs = [st.expr]
            for item in st.items:
                exprs.extend(item.expressions)
            c = self.cond(B, pid, ctx, *exprs, kind="case", text=self.texts([st.expr]),
                          expr=lambda: self.trees(B).case(st))
            # A case over named values (states) has item levels; any other case (an address
            # decoder) has arm levels, which the state machine extraction leaves alone.
            named = c != ctx and self.named_case(st)
            for n, item in enumerate(st.items):
                ic = self.branch(B, pid, c, ctx, "item" if named else "arm",
                                 self.texts(item.expressions), item=n)
                self.walk(B, pid, item.stmt, ic, clocks, written)
            if st.defaultCase is not None:
                dc = self.branch(B, pid, c, ctx, "default" if named else "arm_default")
                self.walk(B, pid, st.defaultCase, dc, clocks, written)
        elif k in LOOPS:
            c = ctx
            if k == STK.ForLoop:
                c = self.cond(B, pid, ctx, st.stopExpr, kind="loop",
                              expr=lambda: self.trees(B).tree(st.stopExpr))
            elif k in (STK.WhileLoop, STK.DoWhileLoop):
                c = self.cond(B, pid, ctx, st.cond, kind="loop",
                              expr=lambda: self.trees(B).tree(st.cond))
            elif k == STK.RepeatLoop:
                c = self.cond(B, pid, ctx, st.count, kind="loop",
                              expr=lambda: self.trees(B).tree(st.count))
            self.walk(B, pid, st.body, c, clocks, written)
        elif k in (STK.ImmediateAssertion, STK.ConcurrentAssertion):
            self.on_assert(B, pid, st, ctx)
        elif k == STK.VariableDeclaration:
            v = st.symbol
            if v.initializer is not None and v not in B.loop_vars:
                sel: list = []
                reads = self.leaves(v.initializer, sel)
                self.note_refs(B, reads, "r")
                self.note_refs(B, sel, "c")
                written.add(v)
                self.add_flow(B, pid, v.location, [(v, None, None, v.location)], reads, sel,
                              clocks, ctx, rhs=None if sel else v.initializer)
                sid = B.syms.get(v)
                if sid is not None:
                    B.no_slang_driver.add(sid)
        elif k in (STK.Empty, STK.Return, STK.Break, STK.Continue):
            return
        else:
            self.walk_other(B, pid, st, ctx, clocks, written)

    def walk_other(self, B: Body, pid: int, node, ctx, clocks, written: set) -> None:
        """Anything without a dedicated case: pick up the assignments inside it."""
        found: list = []
        node.visit(lookup_table={EK.Assignment: found.append, EK.UnaryOp: found.append,
                                 EK.Call: found.append})
        for e in found:
            if e.kind == EK.Assignment:
                self.on_assign(B, pid, e, ctx, clocks, written)
            elif e.kind == EK.Call:
                self.on_method(B, pid, e, ctx, clocks, written)
            elif e.op in INCDEC:
                # x++ writes x from x
                targets: list = []
                idx: list = []
                self.lvalue(e.operand, targets, idx)
                self.note_refs(B, targets, "w")
                self.note_refs(B, idx, "c")
                for t in targets:
                    written.add(t[0])
                self.add_flow(B, pid, e.sourceRange.start, targets, targets, idx, clocks, ctx)

    def on_method(self, B: Body, pid: int, e, ctx, clocks, written: set) -> None:
        """q.push_back(x) and the like: a built-in method that changes the object it is
        called on writes that object from its arguments."""
        if not e.isSystemCall or e.subroutineName not in MUTATORS:
            return
        args = list(e.arguments)
        if not args:
            return
        targets: list = []
        idx: list = []
        self.lvalue(args[0], targets, idx)
        reads: list = []
        for a in args[1:]:
            reads.extend(self.leaves(a))
        self.note_refs(B, targets, "w")
        self.note_refs(B, reads, "r")
        self.note_refs(B, idx, "c")
        for t in targets:
            written.add(t[0])
        self.add_flow(B, pid, e.sourceRange.start, targets, reads, idx, clocks, ctx)
        for t in targets:
            sid = B.syms.get(t[0])
            if sid is not None:
                B.no_slang_driver.add(sid)

    def add_proc(self, B: Body, kind: str, seq: int, clock, sym) -> int:
        pid = self.new_id("proc")
        fid, line, _ = self.loc(sym.location)
        self.rows["proc"].append((pid, B.id, kind, seq, clock, fid, line,
                                  self.end_line(sym) or line))
        return pid

    def fallback_flow(self, B: Body, pid: int, sym, ap, written: set) -> None:
        """Use slang's own analysis for whatever the statement walk did not see."""
        if ap is None:
            return
        missing = []
        for d in ap.drivers:
            s = d.symbol
            try:
                if s.kind == SK.ModportPort and s.internalSymbol is not None:
                    s = s.internalSymbol
            except Exception:
                pass
            if s not in written and d.symbol not in written:
                lo, hi = d.bounds
                missing.append((s, lo, hi, None))
        if not missing:
            return
        reads = [(r.symbol, r.bitRange[0], r.bitRange[1], None) for r in ap.readSet]
        self.n_walk_fallback += 1
        self.add_flow(B, pid, sym.location, missing, reads, ())

    def index_proc(self, B: Body, p, aprocs: dict) -> None:
        kind = PROC_KIND.get(p.procedureKind, "always")
        clock, clocks = None, ()
        body = p.body
        try:
            if body.kind == STK.Timed:
                clock = self.clock_text(body.timing)
                items = self.leaves_timing(body.timing)
                self.note_refs(B, items, "k")
                clocks = tuple(items)
        except Exception:
            pass
        seq = int(kind == "always_ff"
                  or (clock is not None and ("posedge" in clock or "negedge" in clock)))
        if not seq:
            clocks = ()
        try:
            # a module level assertion is an always block around one assertion statement
            st = body
            while st.kind == STK.Block:
                st = st.body
            if kind == "always" and st.kind in (STK.ImmediateAssertion, STK.ConcurrentAssertion):
                kind, timing, *_ = self.assert_parts(st)
                seq, clocks = 0, ()
                clock = self.clock_text(timing) if timing is not None else None
        except Exception:
            pass
        pid = self.add_proc(B, kind, seq, clock, p)
        written: set = set()
        try:
            body.visit(lookup_table={STK.ForLoop: lambda st: B.loop_vars.update(st.loopVars),
                                     STK.ForeachLoop: lambda st: B.loop_vars.update(
                                         d.loopVar for d in st.loopDims if d.loopVar)})
        except Exception:
            pass
        try:
            self.walk(B, pid, body, None, clocks, written)
        except Exception as ex:
            self.warn(f"statement walk failed in {p.hierarchicalPath}: {ex!r}")
        self.fallback_flow(B, pid, p, aprocs.get(p), written)

    def index_subroutine(self, B: Body, sub, aprocs: dict) -> None:
        """Signals of the body that a task or function writes directly. Its arguments and
        locals are not signals, so only these side effects become flows."""
        kind = "task" if sub.subroutineKind == ast.SubroutineKind.Task else "function"
        mark = {k: len(self.rows[k]) for k in ("proc", "flow", "access", "ctx", "ctrl")}
        ids = dict(self.next_id)
        pid = self.add_proc(B, kind, 0, None, sub)
        written: set = set()
        self.walk(B, pid, sub.body, None, (), written)
        self.fallback_flow(B, pid, sub, aprocs.get(sub), written)
        flows = {r[0] for r in self.rows["flow"][mark["flow"]:]}
        live = {r[0] for r in self.rows["access"][mark["access"]:] if r[1] == "w"}
        if not live:
            # nothing but locals: forget the process again
            for k, n in mark.items():
                del self.rows[k][n:]
            for k in ("proc", "flow", "ctx"):
                self.next_id[k] = ids[k]
            return
        dead = flows - live
        if dead:
            self.rows["flow"][mark["flow"]:] = [
                r for r in self.rows["flow"][mark["flow"]:] if r[0] not in dead]
            self.rows["access"][mark["access"]:] = [
                r for r in self.rows["access"][mark["access"]:] if r[0] not in dead]

    def clock_text(self, tc) -> str | None:
        """Event control without the @ and the outer parentheses: 'posedge clk_i'."""
        text = self.text(tc)
        if text is None:
            return None
        text = text.lstrip("@ ").strip()
        if text.startswith("(") and text.endswith(")"):
            text = text[1:-1].strip()
        return text or None

    def leaves_timing(self, tc) -> list:
        out: list = []
        saved, self._out = self._out, out
        try:
            tc.visit(lookup_table=self._leaf_table)
        except Exception:
            pass
        finally:
            self._out = saved
        return out

    def index_assign(self, B: Body, ca, aprocs: dict) -> None:
        pid = self.add_proc(B, "assign", 0, None, ca)
        written: set = set()
        try:
            a = ca.assignment
            if a.kind == EK.Assignment:
                self.on_assign(B, pid, a, None, (), written)
        except Exception as ex:
            self.warn(f"assign walk failed in {ca.hierarchicalPath}: {ex!r}")
        self.fallback_flow(B, pid, ca, aprocs.get(ca), written)

    def index_net_init(self, B: Body, net, kind: str = "assign") -> None:
        """`wire w = a & b;` is a continuous assignment; `logic v = 1'b0;` at module level
        is an initial value."""
        pid = self.add_proc(B, kind, 0, None, net)
        sel: list = []
        reads = self.leaves(net.initializer, sel)
        self.note_refs(B, reads, "r")
        self.note_refs(B, sel, "c")
        self.add_flow(B, pid, net.location, [(net, None, None, net.location)], reads, sel,
                      rhs=None if sel else net.initializer)
        sid = B.syms.get(net)
        if sid is not None:
            B.no_slang_driver.add(sid)

    def index_gate(self, B: Body, g) -> None:
        pid = self.add_proc(B, "gate", 0, None, g)
        targets: list = []
        reads: list = []
        idx: list = []
        try:
            two_way = g.primitiveType.name in TRAN_GATES
        except Exception:
            two_way = False
        if two_way:
            conns = [e.left if e is not None and e.kind == EK.Assignment else e
                     for e in g.portConnections]
            ctl = [r for e in conns[2:] if e is not None for r in self.leaves(e)]
            self.note_refs(B, ctl, "c")
            self.join_nets(B, pid, conns[:2], g.location, ctl)
            return
        for n, e in enumerate(g.portConnections):
            if e is None:
                continue
            if e.kind == EK.Assignment:
                self.lvalue(e.left, targets, idx)
            elif n == 0:
                self.lvalue(e, targets, idx)
            else:
                reads.extend(self.leaves(e))
        self.note_refs(B, targets, "w")
        self.note_refs(B, reads + idx, "r")
        self.add_flow(B, pid, g.location, targets, reads, idx)

    def join_nets(self, B: Body, pid: int, exprs, loc, ctl=()) -> None:
        """Nets tied together (a tran gate, an alias): each is driven by the others."""
        ends = []
        for e in exprs:
            if e is None:
                continue
            targets: list = []
            idx: list = []
            self.lvalue(e, targets, idx)
            ends.append((targets, self.leaves(e)))
        for n, (targets, _) in enumerate(ends):
            reads = [r for m, (_, rd) in enumerate(ends) if m != n for r in rd]
            if not targets or not reads:
                continue
            self.note_refs(B, targets, "w")
            self.note_refs(B, reads, "r")
            self.add_flow(B, pid, loc, targets, reads, list(ctl))
            for t in targets:
                sid = B.syms.get(t[0])
                if sid is not None:
                    B.no_slang_driver.add(sid)

    def index_alias(self, B: Body, a) -> None:
        pid = self.add_proc(B, "alias", 0, None, a)
        self.join_nets(B, pid, list(a.netReferences), a.location)

    # --------------------------------------------------------------- instances

    def on_child(self, B: Body, i):
        try:
            cbid, canonical = self.instance_body(i)
        except Exception as ex:
            self.warn(f"instance {i.hierarchicalPath}: {ex!r}")
            return SKIP
        if canonical and cbid not in self.indexed:
            self.indexed.add(cbid)
            self.queue.append((i, cbid))
        crel = self.rel(B, i)
        cid = self.new_id("child")
        fid, line, _ = self.loc(i.location)
        self.rows["child"].append((cid, B.id, crel, crel.rsplit(".", 1)[-1], i.definition.name,
                                   cbid, fid, line, self.bind_target(i)))
        B.child_rels.append(crel)
        self.param_overrides(i)
        for pc in i.portConnections:
            try:
                self.index_conn(B, cid, pc, (fid, line))
            except Exception as ex:
                self.warn(f"port connection of {i.hierarchicalPath}: {ex!r}")
        return SKIP

    def index_conn(self, B: Body, cid: int, pc, inst_loc) -> None:
        port = pc.port
        pk = port.kind
        if pk == SK.InterfacePort:
            ic = pc.ifaceConn
            tgt = ic[0] if ic else None
            if tgt is None:
                return
            tp = tgt.hierarchicalPath
            modport = ic[1].name if ic[1] is not None else (port.modport or None)
            if tp.startswith(B.prefix):
                spec = ("local", tp[len(B.prefix):])
            else:
                via = [n for n, t in B.ifports if t == tp]
                spec = ("port", via[0]) if via else ("abs", tp)
            self.rows["child_ifconn"].append((cid, port.name, spec[0], spec[1], modport))
            return
        if pk != SK.Port:
            return
        dirn = DIRECTION.get(port.direction, "in")
        e = pc.expression
        conn_id = self.new_id("conn")
        if e is None:
            self.rows["conn"].append((conn_id, cid, B.id, port.name, dirn, None, *inst_loc))
            return
        if e.kind == EK.Assignment:
            e = e.left
        text = self.text(e)
        if text is None and e.kind in VALUES:
            text = e.symbol.name
        fid, line, _ = self.loc(e.sourceRange.start)
        if fid is None:
            fid, line = inst_loc
        self.rows["conn"].append((conn_id, cid, B.id, port.name, dirn, text, fid, line))
        items: list = []
        try:
            pieces = self.conn_pieces(e)
        except Exception:
            pieces = None
        if pieces is not None:
            items = pieces
        elif dirn == "in":
            items = self.leaves(e)
        else:
            idx: list = []
            self.lvalue(e, items, idx)
            self.note_refs(B, idx, "c")
        self.note_refs(B, items, "p")
        self._conn_out = dirn in ("out", "inout")
        try:
            self.emit("conn_sym", conn_id, None, B, items)
        finally:
            self._conn_out = False

    def on_blackbox(self, B: Body, u):
        crel = self.rel(B, u)
        cid = self.new_id("child")
        fid, line, _ = self.loc(u.location)
        self.rows["child"].append((cid, B.id, crel, crel.rsplit(".", 1)[-1], u.definitionName,
                                   None, fid, line, self.bind_target(u)))
        B.child_rels.append(crel)
        try:
            names = list(u.portNames)
            for n, pc in enumerate(u.portConnections):
                e = getattr(pc, "expr", None)
                if e is None:
                    continue
                name = names[n] if n < len(names) and names[n] else f"#{n}"
                conn_id = self.new_id("conn")
                efid, eline, _ = self.loc(e.sourceRange.start)
                self.rows["conn"].append((conn_id, cid, B.id, name, None, self.text(e),
                                          efid or fid, eline or line))
                items = self.leaves(e)
                self.note_refs(B, items, "p")
                self.emit("conn_sym", conn_id, None, B, items)
        except Exception as ex:
            self.warn(f"black box {u.hierarchicalPath}: {ex!r}")
        return SKIP

    # ------------------------------------------------------------- body walking

    def on_ref(self, B: Body, e):
        try:
            self.note_refs(B, [(e.symbol, None, None, e.sourceRange.start)], "x")
        except Exception:
            pass

    def on_call(self, B: Body, e):
        try:
            if not e.isSystemCall:
                self.note_refs(B, [(e.subroutine, None, None, e.sourceRange.start)], "x")
        except Exception:
            pass

    def on_genblock(self, B: Body, g):
        try:
            self.note_gen(B, g)
        except Exception as ex:
            self.warn(f"generate block {g.hierarchicalPath}: {ex!r}")
        if g.isUninstantiated:
            return SKIP
        B.scopes.append(g)
        return None

    def on_genarray(self, B: Body, a):
        """A generate loop: one row, with the number of iterations that exist."""
        try:
            syn = a.syntax
            n = sum(1 for e in a if e.kind == SK.GenerateBlock and not e.isUninstantiated)
            head = None
            if syn is not None and syn.kind == YK.LoopGenerate:
                head = (f"for ({'genvar ' if syn.genvar else ''}{str(syn.identifier).strip()} = "
                        f"{squash(str(syn.initialExpr))}; {squash(str(syn.stopExpr))}; "
                        f"{squash(str(syn.iterationExpr))})")
            fid, line, _ = self.loc(a.location)
            self.rows["gen"].append((B.id, self.rel(B, a), "loop", head, n, fid, line,
                                     self.end_line(a) or line,
                                     None if n else self.gen_contents(syn)))
        except Exception as ex:
            self.warn(f"generate loop {a.hierarchicalPath}: {ex!r}")
        return None

    def note_gen(self, B: Body, g) -> None:
        syn = g.syntax
        if syn is None:
            return
        p = syn.parent
        if p is None or p.kind == YK.LoopGenerate:
            return  # an iteration: the loop has the row
        kind = cond = None
        if p.kind == YK.IfGenerate:
            kind, cond = "if", self.gen_chain(p) + [f"({squash(str(p.condition))})"]
        elif p.kind == YK.ElseClause and p.parent is not None and p.parent.kind == YK.IfGenerate:
            kind, cond = "else", self.gen_chain(p.parent) + [
                f"!({squash(str(p.parent.condition))})"]
        elif p.kind in (YK.StandardCaseItem, YK.DefaultCaseItem) and p.parent is not None \
                and p.parent.kind == YK.CaseGenerate:
            sel = squash(str(p.parent.condition))
            if p.kind == YK.DefaultCaseItem:
                kind, cond = "default", [f"({sel}) matches no case item"]
            else:
                items = [squash(str(e)) for e in p.expressions if isinstance(
                    e, pyslang.syntax.SyntaxNode)]
                kind, cond = "case", [f"({sel}) == " + " or ".join(items)]
        if kind is None:
            return
        fid, line, _ = self.loc(syn.sourceRange.start)
        dead = g.isUninstantiated
        self.rows["gen"].append((B.id, self.rel(B, g), kind, " && ".join(cond), 0 if dead else 1,
                                 fid, line, self.loc(syn.sourceRange.end)[1] or line,
                                 self.gen_contents(syn) if dead else None))

    def gen_chain(self, ifgen) -> list[str]:
        """Conditions of the `if`s that an `else if` hangs below, negated."""
        out: list[str] = []
        node = ifgen
        for _ in range(64):
            p = node.parent
            if p is None or p.kind != YK.ElseClause or p.parent is None \
                    or p.parent.kind != YK.IfGenerate:
                break
            node = p.parent
            out.insert(0, f"!({squash(str(node.condition))})")
        return out

    def gen_contents(self, syn) -> str | None:
        """What a block that is off would instantiate: 'name:module' words."""
        if syn is None:
            return None
        found: list[str] = []

        def on_inst(node):
            module = str(node.type).strip()
            for i in node.instances:
                decl = getattr(i, "decl", None)
                name = decl.name.valueText if decl is not None else ""
                found.append(f"{name}:{module}")

        syn.visit(lookup_table={YK.HierarchyInstantiation: on_inst})
        return " ".join(found)[:2000] if found else None

    # ------------------------------------------------- references in declarations

    def decl_idents(self, syn) -> dict[str, list[tuple]]:
        """name -> [(file id, line, col)] of every name used in the text of a definition.
        The AST walk misses the ones in declarations, parameter assignments and generate
        conditions (slang resolves them into types and constants) and everything in a
        generate branch that is off."""
        got = self.decl_names.get(syn)
        if got is not None:
            return got
        got = {}
        self.decl_names[syn] = got

        def ident(node):
            tok = node.getFirstToken()
            fid, line, col = self.loc(tok.location)
            if fid is not None:
                got.setdefault(tok.valueText, []).append((fid, line, col))

        def scoped(node):
            fid, line, col = self.loc(node.getLastToken().location)
            if fid is not None:
                got.setdefault("".join(str(node).split()), []).append((fid, line, col))
            return SKIP

        syn.visit(lookup_table={YK.IdentifierName: ident, YK.IdentifierSelectName: ident,
                                YK.ScopedName: scoped})
        return got

    def decl_refs(self, B: Body, scope, syn) -> None:
        """References to parameters, types, enum values and functions, by name."""
        if syn is None:
            return
        rows = self.rows["ref"]
        have = {(r[0], r[1], r[2], r[3]) for r in rows}
        for name, places in self.decl_idents(syn).items():
            try:
                s = scope.lookupName(name)
                sid = self.symid.get(s) if s is not None else None
                role = DECL_REF_KINDS.get(self.symkind.get(sid)) if sid is not None else None
                own = self.loc(s.location) if role is not None else None
            except Exception:
                continue
            if role is None:
                continue
            for fid, line, col in places:
                key = (sid, fid, line, col)
                if key not in have and own != (fid, line, col):
                    have.add(key)
                    rows.append((sid, fid, line, col, role))

    def param_overrides(self, i) -> None:
        """`#(.Width(8))`: the name is a use of the child's parameter, as a write."""
        try:
            syn = i.syntax
            inst = syn.parent if syn is not None else None
            if inst is None or inst.kind != YK.HierarchyInstantiation or inst.parameters is None:
                return
            body = i.canonicalBody or i.body
            for a in inst.parameters.parameters:
                if getattr(a, "kind", None) != YK.NamedParamAssignment:
                    continue
                s = body.find(a.name.valueText)
                if s is not None:
                    fid, line, col = self.loc(a.name.location)
                    if fid is not None:
                        self.pending_refs.append((s, fid, line, col, "w"))
        except Exception as ex:
            self.warn(f"parameter assignments of {i.hierarchicalPath}: {ex!r}")

    def on_port(self, B: Body, p):
        B.ports.append(p)
        return None

    def visit_body(self, B: Body, scope, *, top_level: bool = False) -> None:
        def defer(lst):
            def f(s):
                lst.append(s)
                return SKIP
            return f

        table = {
            SK.Variable: lambda s: self.on_value(B, s),
            SK.Net: lambda s: self.on_value(B, s),
            SK.Parameter: lambda s: self.on_param(B, s),
            SK.TypeParameter: lambda s: self.on_typeparam(B, s),
            SK.TypeAlias: lambda s: self.on_typedef(B, s),
            SK.EnumValue: lambda s: self.on_enum(B, s),
            SK.Subroutine: lambda s: self.on_subroutine(B, s),
            SK.InterfacePort: lambda s: self.on_ifport(B, s),
            SK.Port: lambda s: self.on_port(B, s),
            SK.GenerateBlock: lambda s: self.on_genblock(B, s),
            SK.GenerateBlockArray: lambda s: self.on_genarray(B, s),
            SK.ProceduralBlock: defer(B.procs),
            SK.ContinuousAssign: defer(B.assigns),
            SK.PrimitiveInstance: defer(B.gates),
            SK.NetAlias: defer(B.aliases),
            SK.Instance: (lambda s: SKIP) if top_level else (lambda s: self.on_child(B, s)),
            SK.UninstantiatedDef: (lambda s: SKIP) if top_level
            else (lambda s: self.on_blackbox(B, s)),
            # visiting a package calls the handler for the package itself first
            SK.Package: lambda s: None if s == scope else SKIP,
            SK.TransparentMember: lambda s: self.on_transparent(B, s),
            SK.Definition: lambda s: SKIP,
            SK.ClassType: lambda s: SKIP,
            SK.Modport: lambda s: SKIP,
            EK.NamedValue: lambda e: self.on_ref(B, e),
            EK.HierarchicalValue: lambda e: self.on_ref(B, e),
            EK.Call: lambda e: self.on_call(B, e),
        }
        scope.visit(lookup_table=table)

    def index_instance(self, inst, bid: int) -> None:
        B = Body(bid, inst.hierarchicalPath + ".")
        for pc in inst.portConnections:
            try:
                if pc.port.kind == SK.InterfacePort:
                    ic = pc.ifaceConn
                    if ic and ic[0] is not None:
                        B.ifports.append((pc.port.name, ic[0].hierarchicalPath))
            except Exception:
                pass
        body = inst.body
        B.scopes.append(body)
        self.visit_body(B, body)
        for p in B.ports:
            try:
                internal = p.internalSymbol
                sid = B.syms.get(internal) if internal is not None else None
                if sid is not None:
                    B.symrow[sid][5] = DIRECTION.get(p.direction)
            except Exception:
                pass
        aprocs: dict = {}
        for sc in B.scopes:
            try:
                a = self.am.getAnalyzedScope(sc)
                if a is not None:
                    for ap in a.procedures:
                        aprocs[ap.analyzedSymbol] = ap
            except Exception:
                pass
        for net in B.net_inits:
            try:
                self.index_net_init(B, net)
            except Exception as ex:
                self.warn(f"net initializer {net.hierarchicalPath}: {ex!r}")
        for var in B.var_inits:
            try:
                self.index_net_init(B, var, "initial")
            except Exception as ex:
                self.warn(f"variable initializer {var.hierarchicalPath}: {ex!r}")
        for ca in B.assigns:
            self.index_assign(B, ca, aprocs)
        for p in B.procs:
            self.index_proc(B, p, aprocs)
        for g in B.gates:
            try:
                self.index_gate(B, g)
            except Exception as ex:
                self.warn(f"gate {g.hierarchicalPath}: {ex!r}")
        for a in B.aliases:
            try:
                self.index_alias(B, a)
            except Exception as ex:
                self.warn(f"alias in {B.prefix}: {ex!r}")
        for sub in B.subs:
            try:
                self.index_subroutine(B, sub, aprocs)
            except Exception as ex:
                self.warn(f"subroutine {sub.hierarchicalPath}: {ex!r}")
        try:
            self.decl_refs(B, body, inst.definition.syntax)
        except Exception as ex:
            self.warn(f"declaration references in {inst.hierarchicalPath}: {ex!r}")
        if self.check:
            self.self_check(B)

    def self_check(self, B: Body) -> None:
        """Compare what the index says is written in this body with slang's driver list."""
        def hit(rng, ranges) -> bool:
            return any(r[0] is None or rng[0] is None or (r[0] <= rng[1] and rng[0] <= r[1])
                       for r in ranges)

        def note(kind: str, sym, rng) -> None:
            self.check_stats[kind] += 1
            if sum(1 for x in self.check_examples if x.startswith(kind)) < 20:
                fid, line, _ = self.loc(sym.location)
                path = next((p for p, f in self.files.items() if f == fid), "?")
                where = f"{os.path.relpath(path)}:{line}" if fid else "?"
                self.check_examples.append(
                    f"{kind}: {sym.hierarchicalPath}[{rng[1]}:{rng[0]}] declared {where}")

        for sym, sid in list(B.syms.items()):
            if B.symrow[sid][4] not in ("net", "var"):
                continue
            try:
                if sym.kind == SK.Variable and sym.lifetime == ast.VariableLifetime.Automatic:
                    continue  # slang does not track drivers of automatic variables
            except Exception:
                pass
            try:
                # a driver whose container is the body itself is the port seen from inside
                drivers = [d for d in self.am.getDrivers(sym)
                           if not d.isInputPort and d.containingSymbol.kind != SK.InstanceBody]
            except Exception:
                continue
            self.check_stats["signals"] += 1
            mine = B.wrote.get(sid, [])
            theirs = []
            for d in drivers:
                try:
                    inside = (d.containingSymbol.hierarchicalPath + ".").startswith(B.prefix)
                except Exception:
                    inside = True
                theirs.append(tuple(d.bounds))
                if inside and not hit(tuple(d.bounds), mine):
                    note("missed", sym, tuple(d.bounds))
            if sid in B.no_slang_driver:
                continue
            for rng in mine:
                if not hit(rng, theirs):
                    note("extra", sym, rng if rng[0] is not None else (0, 0))

    def index_scope(self, scope, name: str, kind: str, prefix: str) -> None:
        """Packages and compilation units: declarations only."""
        bid = self.body_id(scope, name, kind, name)
        self.indexed.add(bid)
        B = Body(bid, prefix)
        self.visit_body(B, scope, top_level=True)
        if not B.syms and kind == "unit":
            del self.body_rows[bid]
            return
        try:
            if kind == "package":
                self.decl_refs(B, scope, scope.syntax)
        except Exception as ex:
            self.warn(f"declaration references in {name}: {ex!r}")

    # ---------------------------------------------------------------- the rest

    def index_defs(self) -> None:
        rows = []
        for d in self.comp.getDefinitions():
            try:
                if d.kind != SK.Definition:
                    continue
                kind = str(d.definitionKind).rsplit(".", 1)[-1].lower()
                fid, line, _ = self.loc(d.location)
                rows.append((d.name, kind, fid, line, self.end_line(d) or line))
            except Exception as ex:
                self.warn(f"definition: {ex!r}")
        for p in self.comp.getPackages():
            if p.name == "std":
                continue
            fid, line, _ = self.loc(p.location)
            rows.append((p.name, "package", fid, line, self.end_line(p) or line))
        self.con.executemany(
            "INSERT INTO def(name, kind, file_id, line, end_line) VALUES (?,?,?,?,?)", rows)

    def flush(self) -> None:
        marks = {
            "sym": 13, "child": 9, "child_ifconn": 5, "proc": 8, "flow": 8, "access": 8,
            "conn": 8, "conn_sym": 8, "ref": 5, "ctx": 7, "ctrl": 7, "field": 5, "type": 6,
            "gen": 9,
        }
        for table, n in marks.items():
            rows = self.rows[table]
            if rows:
                self.con.executemany(
                    f"INSERT INTO {table} VALUES ({','.join('?' * n)})", rows)
                rows.clear()

    def expand(self, tops) -> int:
        """Materialise the instance tree from the per-body child lists."""
        con = self.con
        children: dict[int, list] = {}
        for cid, bid, rel, name, def_name, cbody in con.execute(
                "SELECT id, body_id, rel, name, def_name, child_body FROM child ORDER BY id"):
            children.setdefault(bid, []).append((cid, rel, name, def_name, cbody))
        ifc: dict[int, list] = {}
        for cid, port, kind, ref, modport in con.execute("SELECT * FROM child_ifconn"):
            ifc.setdefault(cid, []).append((port, kind, ref, modport))
        inst_rows, if_rows = [], []
        count: dict[int, int] = {}
        next_id = 0
        stack = []
        for top, bid in tops:
            next_id += 1
            inst_rows.append((next_id, None, top.name, top.name, top.definition.name, bid,
                              None, 0))
            count[bid] = count.get(bid, 0) + 1
            stack.append((next_id, top.name, bid, 0, {}))
        truncated = False
        while stack:
            pid, ppath, bid, depth, pif = stack.pop()
            for cid, rel, name, def_name, cbody in children.get(bid, ()):
                if next_id >= MAX_INSTANCES:
                    truncated = True
                    break
                next_id += 1
                path = ppath + "." + rel
                inst_rows.append((next_id, pid, path, name, def_name, cbody, cid, depth + 1))
                my_if = {}
                for port, kind, ref, modport in ifc.get(cid, ()):
                    if kind == "local":
                        tgt = ppath + "." + ref
                    elif kind == "port":
                        tgt = pif.get(ref)
                    else:
                        tgt = ref
                    if tgt is not None:
                        my_if[port] = tgt
                        if_rows.append((next_id, port, tgt, modport))
                if cbody is not None:
                    count[cbody] = count.get(cbody, 0) + 1
                    stack.append((next_id, path, cbody, depth + 1, my_if))
            if len(inst_rows) >= 100_000:
                con.executemany("INSERT INTO inst VALUES (?,?,?,?,?,?,?,?)", inst_rows)
                inst_rows.clear()
        con.executemany("INSERT INTO inst VALUES (?,?,?,?,?,?,?,?)", inst_rows)
        con.executemany("INSERT INTO ifconn VALUES (?,?,?,?)", if_rows)
        con.executemany("UPDATE body SET n_inst=? WHERE id=?",
                        [(n, b) for b, n in count.items()])
        if truncated:
            self.warn(f"instance tree truncated at {MAX_INSTANCES} instances")
        return next_id

    def index_diags(self, diags) -> tuple[int, int]:
        eng = self.drv.diagEngine
        rows = []
        n_err = n_warn = 0
        for d in diags:
            try:
                sev = str(eng.getSeverity(d.code, d.location)).rsplit(".", 1)[-1].lower()
                if sev == "ignored":
                    continue
                if sev in ("error", "fatal") or d.isError():
                    sev = "error"
                    n_err += 1
                elif sev == "note":
                    continue
                else:
                    n_warn += 1
                code = eng.getOptionName(d.code) or str(d.code)
                if code.startswith("DiagCode("):
                    code = code[9:-1]
                fid, line, col = self.loc(d.location)
                rows.append((sev, code, squash(eng.formatMessage(d), 300), fid, line, col))
            except Exception:
                continue
        self.con.executemany("INSERT INTO diag VALUES (?,?,?,?,?,?)", rows)
        return n_err, n_warn

    def run(self) -> dict:
        root = self.root
        for buf in self.sm.getAllBuffers():
            self.buffer_file(buf)
        self.index_defs()
        for p in self.comp.getPackages():
            if p.name != "std":
                self.index_scope(p, p.name, "package", p.name + "::")
        for n, unit in enumerate(self.comp.getCompilationUnits()):
            try:
                self.index_scope(unit, "$unit", "unit", "$unit::")
            except Exception as ex:
                self.warn(f"compilation unit {n}: {ex!r}")
        self.flush()
        tops = []
        for top in root.topInstances:
            bid, canonical = self.instance_body(top)
            tops.append((top, bid))
            if canonical and bid not in self.indexed:
                self.indexed.add(bid)
                self.queue.append((top, bid))
        while self.queue:
            inst, bid = self.queue.pop()
            try:
                self.index_instance(inst, bid)
            except Exception as ex:
                self.warn(f"body {inst.hierarchicalPath}: {ex!r}\n{traceback.format_exc()}")
            self.flush()
        done: set = set()
        for s, fid, line, col, role in self.pending_refs:
            try:
                if s.kind == SK.ModportPort:
                    s = s.internalSymbol
                sid = self.symid.get(s)
            except Exception:
                sid = None
            if sid is not None and (sid, fid, line, col, role) not in done:
                done.add((sid, fid, line, col, role))
                self.rows["ref"].append((sid, fid, line, col, role))
        self.flush()
        missing = [r for bid, r in self.body_rows.items() if bid not in self.indexed]
        if missing:
            self.warn(f"{len(missing)} bodies were referenced but never indexed, "
                      f"e.g. {missing[0][1]}")
        self.con.executemany("INSERT INTO body(id, def_name, kind, canon_path) VALUES (?,?,?,?)",
                             list(self.body_rows.values()))
        n_inst = self.expand(tops)
        if self.check:
            c = self.check_stats
            self.check_examples.sort(key=lambda x: not x.startswith("missed"))
            self.selfcheck = (f"{c['signals']} signals compared with slang's driver analysis: "
                              f"{c['missed']} drivers missing from the index, "
                              f"{c['extra']} in the index only")
        return {
            "tops": " ".join(t.name for t, _ in tops),
            "instances": n_inst,
            "bodies": sum(1 for r in self.body_rows.values() if r[2] not in ("package", "unit")),
            "walk_fallbacks": self.n_walk_fallback,
            "dead_branches": self.n_dead_branches,
        }


class CaptureStderr:
    """Collect what slang's C++ side prints to stderr instead of letting it through: the
    index keeps the diagnostics, and a large design prints thousands of lines."""

    def __enter__(self):
        import tempfile

        sys.stderr.flush()
        self.saved = os.dup(2)
        self.tmp = tempfile.TemporaryFile(mode="w+b")
        os.dup2(self.tmp.fileno(), 2)
        self.text = ""
        return self

    def __exit__(self, *exc):
        os.dup2(self.saved, 2)
        os.close(self.saved)
        self.tmp.seek(0)
        self.text = self.tmp.read().decode("utf-8", "replace")
        self.tmp.close()
        return False


# Options that make slang keep going on imperfect input. Each one is added unless the caller
# already passed the option (in any spelling that starts with the same text).
TOLERANT_DEFAULTS = [
    # unknown modules become black boxes instead of errors
    ("--ignore-unknown-modules", ["--ignore-unknown-modules"]),
    # slang stops elaborating after 64 errors by default, which silently leaves the rest of
    # the design unanalysed and without shared elaborations
    ("--error-limit", ["--error-limit", "0"]),
    # files with and without `timescale are routinely mixed; that is one error per module
    ("--timescale", ["--timescale", "1ns/1ps"]),
]


def default_args(args: list[str]) -> list[str]:
    extra: list[str] = []
    for flag, addition in TOLERANT_DEFAULTS:
        if not any(a == flag or a.startswith(flag + "=") for a in args):
            extra += addition
    return extra


def make_driver(args: list[str]):
    """Set up slang's driver. Returns (driver, problems reported while loading)."""
    drv = pyslang.driver.Driver()
    drv.addStandardArgs()
    args = [*args, *default_args(args)]
    cmd = "slang-scope " + " ".join(shlex.quote(a) for a in args)
    with CaptureStderr() as cap:
        parsed = drv.parseCommandLine(cmd)
        processed = parsed and drv.processOptions()
        if parsed:
            drv.parseAllSources()
    problems = list(dict.fromkeys(
        ln for ln in cap.text.splitlines() if ln.startswith("error:")))
    if not parsed:
        raise BuildError("slang rejected the arguments")
    if not drv.syntaxTrees:
        raise BuildError("no source file could be read")
    if not processed and not problems:
        problems.append("error: slang reported a problem with the options")
    return drv, problems


def command_files(args: list[str]) -> list[list]:
    """[path, mtime, size, hash] of the command files named in the arguments: when one of
    them changes, the list of sources may have, so the index is stale."""
    out = []
    for n, a in enumerate(args[:-1]):
        if a in ("-f", "-F", "-C"):
            path = os.path.abspath(args[n + 1])
            try:
                st = os.stat(path)
                out.append([path, st.st_mtime, st.st_size, db.file_hash(path)])
            except OSError:
                out.append([path, None, None, None])
    return out


def build(args: list[str], db_path: str, *, quiet: bool = False, check: bool = False) -> dict:
    """Elaborate the design described by slang arguments and write the index.

    With check, every signal's drivers are compared with slang's own driver analysis and
    the outcome is stored under the meta keys selfcheck and selfcheck_examples.
    """
    t0 = time.time()
    drv, problems = make_driver(args)
    comp = drv.createCompilation()
    comp.getRoot()
    diags = list(comp.getAllDiagnostics())
    try:
        with CaptureStderr():
            am = drv.runAnalysis(comp)
        diags += list(am.getDiagnostics())
    except Exception as ex:  # pragma: no cover - depends on slang internals
        raise BuildError(f"slang analysis failed: {ex!r}") from ex
    t1 = time.time()
    con = db.create(db_path)
    ix = Indexer(drv, comp, am, con, check=check)
    stats = ix.run()
    if check:
        stats["selfcheck"] = ix.selfcheck
        stats["selfcheck_examples"] = "\n".join(ix.check_examples)
    n_err, n_warn = ix.index_diags(diags)
    from . import preproc

    try:
        preproc.index(ix, drv)
    except Exception as ex:
        ix.warn(f"preprocessor facts: {ex!r}")
    stats.update(
        inputs=json.dumps(command_files(args)),
        load_problems="\n".join(problems),
        schema=db.SCHEMA_VERSION,
        version=__version__,
        pyslang=getattr(pyslang, "__version__", "?"),
        args=" ".join(shlex.quote(a) for a in args),
        cwd=os.getcwd(),
        built=time.strftime("%Y-%m-%d %H:%M:%S"),
        errors=n_err,
        warnings=n_warn,
        elab_seconds=f"{t1 - t0:.2f}",
        index_seconds=f"{time.time() - t1:.2f}",
        index_warnings="\n".join(ix.warnings),
    )
    con.executemany("INSERT INTO meta VALUES (?,?)", [(k, str(v)) for k, v in stats.items()])
    db.finish(con, db_path)
    if not quiet:
        for w in ix.warnings[:5]:
            print(f"slang-scope: warning: {w.splitlines()[0]}", file=sys.stderr)
    return stats
