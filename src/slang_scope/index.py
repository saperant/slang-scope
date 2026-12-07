"""Build the index: slang elaboration -> SQLite facts.

slang analyses each distinct elaboration of a module once (the "canonical body") and marks
every other identical instance as a copy. The index follows the same model: symbols,
processes and data flow are stored once per body, and the instance tree refers to bodies.
"""

from __future__ import annotations

import os
import shlex
import sys
import time
import traceback

import pyslang
from pyslang import ast

from . import __version__, db

SK, EK, STK = ast.SymbolKind, ast.ExpressionKind, ast.StatementKind
SKIP = ast.VisitAction.Skip

MAX_INSTANCES = 5_000_000
MAX_TEXT = 160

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
LOOPS = (STK.ForLoop, STK.RepeatLoop, STK.ForeachLoop, STK.WhileLoop, STK.DoWhileLoop,
         STK.ForeverLoop)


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
        self.net_inits: list = []
        self.scopes: list = []
        self.ports: list = []


class Indexer:
    def __init__(self, drv, comp, am, con):
        self.drv, self.comp, self.am, self.con = drv, comp, am, con
        self.sm = drv.sourceManager
        self.root = comp.getRoot()
        self.ectx = ast.EvalContext(ast.ASTContext(self.root, ast.LookupLocation.max))
        self.files: dict[str, int] = {}
        self.buf_file: dict[int, int | None] = {}
        self.buf_text: dict[int, str | None] = {}
        self.symid: dict = {}  # Symbol -> sym id, all bodies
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
        }
        # row buffers
        self.rows: dict[str, list] = {
            k: [] for k in ("sym", "child", "child_ifconn", "proc", "flow", "access", "conn",
                            "conn_sym", "ref", "ctx", "ctrl")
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
            self.con.execute("INSERT INTO file VALUES (?,?,?,?)", (fid, path, mtime, size))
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
        row = [sid, B.id, rel, s.name, kind, dirn, type_, width, value, fid, line, overridden]
        self.rows["sym"].append(row)
        B.syms[s] = sid
        B.symrow[sid] = row
        self.symid[s] = sid
        return sid

    def type_info(self, s) -> tuple[str | None, int | None]:
        try:
            t = s.type
            width = t.bitstreamWidth or t.bitWidth or None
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
        if s not in self.symid:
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
        """A user function call: recorded as a reference only (it is not a signal)."""
        try:
            if not e.isSystemCall:
                self._out.append((e.subroutine, None, None, e.sourceRange.start))
        except Exception:
            pass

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

    def leaves(self, expr) -> list:
        """Symbols read by an expression: (symbol, lo, hi, location). lo is None = whole."""
        out: list = []
        if expr is None:
            return out
        saved, self._out = self._out, out
        try:
            expr.visit(lookup_table=self._leaf_table)
        except Exception as ex:
            self.warn(f"expression walk failed: {ex!r}")
        finally:
            self._out = saved
        return out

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
            if k not in SIGNAL_KINDS:
                return None
            if k == SK.Variable and s.lifetime == ast.VariableLifetime.Automatic:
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

    def note_refs(self, B: Body, items, role: str) -> None:
        for s, _lo, _hi, location in items:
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
        for s, lo, hi, _loc in items:
            t = self.target(B, s)
            if t is None:
                continue
            key = (t, lo, hi)
            if key in seen:
                continue
            seen.add(key)
            if role is None:
                rows.append((owner, *t, lo, hi))
            else:
                rows.append((owner, role, *t, lo, hi))
        return seen

    # ------------------------------------------------------------------- flows

    def add_flow(self, B: Body, proc_id: int, location, targets, reads, ctrl, clocks=(),
                 ctx: int | None = None) -> None:
        if not targets:
            return
        fid = self.new_id("flow")
        f, line, _ = self.loc(location)
        self.rows["flow"].append((fid, proc_id, B.id, f, line, ctx))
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
        reads = self.leaves(e.right)
        try:
            if e.isCompound:
                reads = reads + targets
        except Exception:
            pass
        self.note_refs(B, targets, "w")
        self.note_refs(B, reads, "r")
        self.note_refs(B, idx, "c")
        for t in targets:
            written.add(t[0])
        self.add_flow(B, proc_id, e.sourceRange.start, targets, reads, idx, clocks, ctx)

    def cond(self, B: Body, pid: int, ctx: int | None, *exprs) -> int | None:
        """Open a condition context below ctx for the signals these expressions read."""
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
        self.rows["ctx"].append((cid, ctx, pid, B.id))
        return cid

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
            else:
                self.walk_other(B, pid, e, ctx, clocks, written)
        elif k == STK.Timed:
            self.walk(B, pid, st.stmt, ctx, clocks, written)
        elif k == STK.Conditional:
            c = self.cond(B, pid, ctx, *[x.expr for x in st.conditions])
            self.walk(B, pid, st.ifTrue, c, clocks, written)
            if st.ifFalse is not None:
                self.walk(B, pid, st.ifFalse, c, clocks, written)
        elif k == STK.Case:
            exprs = [st.expr]
            for item in st.items:
                exprs.extend(item.expressions)
            c = self.cond(B, pid, ctx, *exprs)
            for item in st.items:
                self.walk(B, pid, item.stmt, c, clocks, written)
            if st.defaultCase is not None:
                self.walk(B, pid, st.defaultCase, c, clocks, written)
        elif k in LOOPS:
            c = ctx
            if k == STK.ForLoop:
                c = self.cond(B, pid, ctx, st.stopExpr)
            elif k in (STK.WhileLoop, STK.DoWhileLoop):
                c = self.cond(B, pid, ctx, st.cond)
            elif k == STK.RepeatLoop:
                c = self.cond(B, pid, ctx, st.count)
            self.walk(B, pid, st.body, c, clocks, written)
        elif k in (STK.Empty, STK.VariableDeclaration, STK.Return, STK.Break, STK.Continue,
                   STK.ImmediateAssertion, STK.ConcurrentAssertion):
            return
        else:
            self.walk_other(B, pid, st, ctx, clocks, written)

    def walk_other(self, B: Body, pid: int, node, ctx, clocks, written: set) -> None:
        """Anything without a dedicated case: pick up the assignments inside it."""
        found: list = []
        node.visit(lookup_table={EK.Assignment: found.append})
        for e in found:
            self.on_assign(B, pid, e, ctx, clocks, written)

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
        pid = self.add_proc(B, kind, seq, clock, p)
        written: set = set()
        try:
            self.walk(B, pid, body, None, clocks, written)
        except Exception as ex:
            self.warn(f"statement walk failed in {p.hierarchicalPath}: {ex!r}")
        self.fallback_flow(B, pid, p, aprocs.get(p), written)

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

    def index_net_init(self, B: Body, net) -> None:
        pid = self.add_proc(B, "assign", 0, None, net)
        reads = self.leaves(net.initializer)
        self.note_refs(B, reads, "r")
        self.add_flow(B, pid, net.location, [(net, None, None, net.location)], reads, ())

    def index_gate(self, B: Body, g) -> None:
        pid = self.add_proc(B, "gate", 0, None, g)
        targets: list = []
        reads: list = []
        idx: list = []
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
                                   cbid, fid, line))
        B.child_rels.append(crel)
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
        if dirn == "in":
            items = self.leaves(e)
        else:
            idx: list = []
            self.lvalue(e, items, idx)
            self.note_refs(B, idx, "c")
        self.note_refs(B, items, "p")
        self.emit("conn_sym", conn_id, None, B, items)

    def on_blackbox(self, B: Body, u):
        crel = self.rel(B, u)
        cid = self.new_id("child")
        fid, line, _ = self.loc(u.location)
        self.rows["child"].append((cid, B.id, crel, crel.rsplit(".", 1)[-1], u.definitionName,
                                   None, fid, line))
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
        if g.isUninstantiated:
            return SKIP
        B.scopes.append(g)
        return None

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
            SK.ProceduralBlock: defer(B.procs),
            SK.ContinuousAssign: defer(B.assigns),
            SK.PrimitiveInstance: defer(B.gates),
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
        for ca in B.assigns:
            self.index_assign(B, ca, aprocs)
        for p in B.procs:
            self.index_proc(B, p, aprocs)
        for g in B.gates:
            try:
                self.index_gate(B, g)
            except Exception as ex:
                self.warn(f"gate {g.hierarchicalPath}: {ex!r}")

    def index_scope(self, scope, name: str, kind: str, prefix: str) -> None:
        """Packages and compilation units: declarations only."""
        bid = self.body_id(scope, name, kind, name)
        self.indexed.add(bid)
        B = Body(bid, prefix)
        self.visit_body(B, scope, top_level=True)
        if not B.syms and kind == "unit":
            del self.body_rows[bid]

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
            "sym": 12, "child": 8, "child_ifconn": 5, "proc": 8, "flow": 6, "access": 8,
            "conn": 8, "conn_sym": 7, "ref": 5, "ctx": 4, "ctrl": 7,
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
        for s, fid, line, col, role in self.pending_refs:
            try:
                if s.kind == SK.ModportPort:
                    s = s.internalSymbol
                sid = self.symid.get(s)
            except Exception:
                sid = None
            if sid is not None:
                self.rows["ref"].append((sid, fid, line, col, role))
        self.flush()
        missing = [r for bid, r in self.body_rows.items() if bid not in self.indexed]
        if missing:
            self.warn(f"{len(missing)} bodies were referenced but never indexed, "
                      f"e.g. {missing[0][1]}")
        self.con.executemany("INSERT INTO body(id, def_name, kind, canon_path) VALUES (?,?,?,?)",
                             list(self.body_rows.values()))
        n_inst = self.expand(tops)
        return {
            "tops": " ".join(t.name for t, _ in tops),
            "instances": n_inst,
            "bodies": sum(1 for r in self.body_rows.values() if r[2] not in ("package", "unit")),
            "walk_fallbacks": self.n_walk_fallback,
        }


class CaptureStderr:
    """Collect what slang's C++ side prints to stderr, and still show it."""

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
        if self.text:
            sys.stderr.write(self.text)
            sys.stderr.flush()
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


def build(args: list[str], db_path: str, *, quiet: bool = False) -> dict:
    """Elaborate the design described by slang arguments and write the index."""
    t0 = time.time()
    drv, problems = make_driver(args)
    comp = drv.createCompilation()
    comp.getRoot()
    diags = list(comp.getAllDiagnostics())
    try:
        am = drv.runAnalysis(comp)
        diags += list(am.getDiagnostics())
    except Exception as ex:  # pragma: no cover - depends on slang internals
        raise BuildError(f"slang analysis failed: {ex!r}") from ex
    t1 = time.time()
    con = db.create(db_path)
    ix = Indexer(drv, comp, am, con)
    stats = ix.run()
    n_err, n_warn = ix.index_diags(diags)
    from . import preproc

    try:
        preproc.index(ix, drv)
    except Exception as ex:
        ix.warn(f"preprocessor facts: {ex!r}")
    stats.update(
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
