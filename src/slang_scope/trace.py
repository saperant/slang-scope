"""Signal tracing across the hierarchy: one-step drivers / loads, cones and paths.

The index stores data flow per body. Tracing walks (instance, symbol) pairs and crosses
instance boundaries through port connections, interface ports and hierarchical references.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .core import Index, Inst, Node, overlaps

READ_ROLES = ("r", "c", "k")


@dataclass
class Edge:
    """One step of data flow, seen from the node that was asked about."""

    kind: str  # always_ff always_comb assign gate ... | port | blackbox
    file_id: int | None
    line: int | None
    seq: bool = False
    clock: str | None = None
    detail: str = ""  # e.g. ".d(m[3:0]) of top.u_core"
    # other end of the step: (role, node). role: r data, c control, k clock, w written
    ends: list[tuple[str, Node]] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    flow_id: int | None = None


class Tracer:
    def __init__(self, ix: Index):
        self.ix = ix
        self._foreign: dict[str, bool] = {}

    # ------------------------------------------------------------ foreign refs

    def foreign_path(self, inst: Inst, fkind: str, fa: str, fb: str | None) -> str | None:
        if fkind == "port":
            row = self.ix.one("SELECT target FROM ifconn WHERE inst_id=? AND port=?",
                              (inst.id, fa))
            if row is None:
                return None
            return row[0] + ("" if fb.startswith("[") else ".") + fb
        if fkind == "down":
            return f"{inst.path}.{fa}"
        return fa

    def to_node(self, inst: Inst, row, edge: Edge, role: str) -> None:
        """Turn an access / conn_sym row into a node on the edge."""
        sym_id, fkind, fa, fb, lo, hi = row
        if sym_id is not None:
            edge.ends.append((role, Node(inst, self.ix.sym(sym_id), lo, hi)))
            return
        path = self.foreign_path(inst, fkind, fa, fb)
        got = self.ix.resolve_abs(path) if path else None
        if got and got[1] is not None:
            edge.ends.append((role, Node(got[0], got[1], lo, hi)))
        else:
            edge.unresolved.append(path or f"{inst.path}.{fa}.{fb}")

    def foreign_hits(self, node: Node, table: str) -> list[tuple[Inst, tuple]]:
        """Rows of `table` in other bodies that point at this node through an interface port,
        a downward hierarchical reference or an absolute reference.

        Returns (context instance, row) with row = (owner id, lo, hi[, role]).
        """
        ix = self.ix
        if not self.has_foreign(table):
            return []
        inst, rel = node.inst, node.sym.rel
        if table == "access":
            base = ("SELECT f.body_id, a.flow_id, a.lo, a.hi, a.role "
                    "FROM access a INDEXED BY access_foreign JOIN flow f ON f.id=a.flow_id "
                    "WHERE a.fkind=? AND a.fa=?")
        elif table == "ctrl":
            base = ("SELECT f.body_id, a.ctx_id, a.lo, a.hi "
                    "FROM ctrl a INDEXED BY ctrl_foreign JOIN ctx f ON f.id=a.ctx_id "
                    "WHERE a.fkind=? AND a.fa=?")
        else:
            base = ("SELECT f.body_id, a.conn_id, a.lo, a.hi "
                    "FROM conn_sym a INDEXED BY conn_sym_foreign JOIN conn f ON f.id=a.conn_id "
                    "WHERE a.fkind=? AND a.fa=?")
        out: list[tuple[Inst, tuple]] = []
        # interface ports bound to this instance (or to the array it is an element of)
        targets = [(inst.path, rel)]
        if inst.path.endswith("]"):
            cut = inst.path.rfind("[")
            targets.append((inst.path[:cut], f"{inst.path[cut:]}.{rel}"))
        for tpath, member in targets:
            for inst_id, port in ix.q("SELECT inst_id, port FROM ifconn WHERE target=?",
                                      (tpath,)):
                user = ix.inst(inst_id)
                for r in ix.q(base + " AND a.fb=?", ("port", port, member)):
                    if r[0] == user.body_id:
                        out.append((user, tuple(r[1:])))
        # hierarchical references from ancestors
        anc = inst
        down = rel
        while anc.parent is not None:
            parent = ix.inst(anc.parent)
            down = f"{anc.path[len(parent.path) + 1:]}.{down}"
            anc = parent
            for r in ix.q(base, ("down", down)):
                if r[0] == anc.body_id:
                    out.append((anc, tuple(r[1:])))
        # absolute references
        for r in ix.q(base, ("abs", node.path)):
            ctx = ix.first_inst(r[0])
            if ctx is not None:
                out.append((ctx, tuple(r[1:])))
        return out

    def has_foreign(self, table: str) -> bool:
        """Whether the design has any cross-body reference at all (most signals have none)."""
        got = self._foreign.get(table)
        if got is None:
            index = f"{table}_foreign"
            got = self.ix.one(f"SELECT 1 FROM {table} INDEXED BY {index} "
                              "WHERE fkind IN ('port','down','abs') LIMIT 1") is not None
            self._foreign[table] = got
        return got

    # ------------------------------------------------------------------ flows

    def flow_edge(self, inst: Inst, flow_id: int, want: tuple[str, ...]) -> Edge:
        ix = self.ix
        f = ix.one("SELECT p.kind, p.seq, p.clock, f.file_id, f.line, f.ctx_id FROM flow f "
                   "JOIN proc p ON p.id=f.proc_id WHERE f.id=?", (flow_id,))
        edge = Edge(f[0], f[3], f[4], bool(f[1]), f[2], flow_id=flow_id)
        marks = ",".join("?" * len(want))
        for role, *row in ix.q(
                f"SELECT role, sym_id, fkind, fa, fb, lo, hi FROM access "
                f"WHERE flow_id=? AND role IN ({marks})", (flow_id, *want)):
            self.to_node(inst, row, edge, role)
        if "c" in want:
            ctx = f[5]
            while ctx is not None:
                for row in ix.q("SELECT sym_id, fkind, fa, fb, lo, hi FROM ctrl WHERE ctx_id=?",
                                (ctx,)):
                    self.to_node(inst, tuple(row), edge, "c")
                ctx = ix.one("SELECT parent FROM ctx WHERE id=?", (ctx,))[0]
        return edge

    def flows_under(self, ctx_id: int) -> list[int]:
        """Flows controlled by a condition context: its own and those of nested contexts."""
        return [r[0] for r in self.ix.q(
            "WITH RECURSIVE sub(id) AS (SELECT ? UNION ALL "
            "SELECT c.id FROM ctx c JOIN sub ON c.parent=sub.id) "
            "SELECT f.id FROM flow f JOIN sub ON f.ctx_id=sub.id", (ctx_id,))]

    def conn_edge(self, parent: Inst, conn_id: int, kind: str = "port") -> tuple[Edge, tuple]:
        ix = self.ix
        c = ix.one("SELECT child_id, port, dir, expr, file_id, line FROM conn WHERE id=?",
                   (conn_id,))
        edge = Edge(kind, c[4], c[5])
        return edge, tuple(c)

    def child_inst(self, parent: Inst, child_id: int) -> Inst | None:
        row = self.ix.one("SELECT * FROM inst WHERE parent=? AND child_id=?",
                          (parent.id, child_id))
        return Inst(*row) if row else None

    # ---------------------------------------------------------------- drivers

    def drivers(self, node: Node, *, clocks: bool = False) -> list[Edge]:
        ix = self.ix
        inst, sym = node.inst, node.sym
        want = READ_ROLES if clocks else ("r", "c")
        edges: list[Edge] = []
        seen_flows: set[tuple[int, int]] = set()

        def add_flow(ctx: Inst, flow_id: int) -> None:
            if (ctx.id, flow_id) not in seen_flows:
                seen_flows.add((ctx.id, flow_id))
                edges.append(self.flow_edge(ctx, flow_id, want))

        # assignments in the same body
        for flow_id, lo, hi in ix.q(
                "SELECT flow_id, lo, hi FROM access WHERE sym_id=? AND role='w'", (sym.id,)):
            if overlaps(node.lo, node.hi, lo, hi):
                add_flow(inst, flow_id)
        # assignments elsewhere, through interface ports and hierarchical references
        for ctx, (flow_id, lo, hi, role) in self.foreign_hits(node, "access"):
            if role == "w" and overlaps(node.lo, node.hi, lo, hi):
                add_flow(ctx, flow_id)
        # this is an input port: follow the connection in the parent
        if sym.dir in ("in", "inout") and inst.parent is not None and sym.rel == sym.name:
            parent = ix.inst(inst.parent)
            for (conn_id,) in ix.q("SELECT id FROM conn WHERE child_id=? AND port=?",
                                   (inst.child_id, sym.name)):
                edge, c = self.conn_edge(parent, conn_id)
                edge.detail = f".{c[1]}({c[3] if c[3] is not None else ''}) of {inst.path}"
                for row in ix.q("SELECT sym_id, fkind, fa, fb, lo, hi FROM conn_sym "
                                "WHERE conn_id=?", (conn_id,)):
                    self.to_node(parent, tuple(row), edge, "r")
                edges.append(edge)
        # an output port of a child instance drives this signal
        hits = [(inst, tuple(r)) for r in ix.q(
            "SELECT conn_id, lo, hi FROM conn_sym WHERE sym_id=?", (sym.id,))]
        hits += self.foreign_hits(node, "conn_sym")
        for ctx, (conn_id, lo, hi) in hits:
            if not overlaps(node.lo, node.hi, lo, hi):
                continue
            edge, c = self.conn_edge(ctx, conn_id)
            child = self.child_inst(ctx, c[0])
            if c[2] is None:
                edge.kind = "blackbox"
                name = child.path if child else "?"
                edge.detail = f".{c[1]}({c[3]}) of {name} (unknown module, direction unknown)"
                edges.append(edge)
            elif c[2] in ("out", "inout") and child is not None:
                edge.detail = f".{c[1]}({c[3]}) of {child.path}"
                port = ix.sym_in(child.body_id, c[1])
                if port is not None:
                    edge.ends.append(("r", Node(child, port)))
                edges.append(edge)
        return edges

    # ------------------------------------------------------------------ loads

    def loads(self, node: Node, *, clocks: bool = False) -> list[Edge]:
        ix = self.ix
        inst, sym = node.inst, node.sym
        roles = READ_ROLES if clocks else ("r", "c")
        edges: list[Edge] = []
        seen: set[tuple[int, int]] = set()

        def add_flow(ctx: Inst, flow_id: int, role: str) -> None:
            if (ctx.id, flow_id) in seen:
                return
            seen.add((ctx.id, flow_id))
            edge = self.flow_edge(ctx, flow_id, ("w",))
            edge.ends = [(role, n) for _, n in edge.ends]
            edges.append(edge)

        for flow_id, role, lo, hi in ix.q(
                "SELECT flow_id, role, lo, hi FROM access WHERE sym_id=? AND role!='w'",
                (sym.id,)):
            if role in roles and overlaps(node.lo, node.hi, lo, hi):
                add_flow(inst, flow_id, role)
        for ctx, (flow_id, lo, hi, role) in self.foreign_hits(node, "access"):
            if role in roles and overlaps(node.lo, node.hi, lo, hi):
                add_flow(ctx, flow_id, role)
        # conditions that read it control every assignment below them
        hits = [(inst, tuple(r)) for r in ix.q(
            "SELECT ctx_id, lo, hi FROM ctrl WHERE sym_id=?", (sym.id,))]
        hits += self.foreign_hits(node, "ctrl")
        for ctx, (ctx_id, lo, hi) in hits:
            if overlaps(node.lo, node.hi, lo, hi):
                for flow_id in self.flows_under(ctx_id):
                    add_flow(ctx, flow_id, "c")
        # this is an output port: follow the connection in the parent
        if sym.dir in ("out", "inout") and inst.parent is not None and sym.rel == sym.name:
            parent = ix.inst(inst.parent)
            for (conn_id,) in ix.q("SELECT id FROM conn WHERE child_id=? AND port=?",
                                   (inst.child_id, sym.name)):
                edge, c = self.conn_edge(parent, conn_id)
                edge.detail = f".{c[1]}({c[3] if c[3] is not None else ''}) of {inst.path}"
                for row in ix.q("SELECT sym_id, fkind, fa, fb, lo, hi FROM conn_sym "
                                "WHERE conn_id=?", (conn_id,)):
                    self.to_node(parent, tuple(row), edge, "r")
                if edge.ends or edge.unresolved:
                    edges.append(edge)
        # this signal feeds an input port of a child instance
        hits = [(inst, tuple(r)) for r in ix.q(
            "SELECT conn_id, lo, hi FROM conn_sym WHERE sym_id=?", (sym.id,))]
        hits += self.foreign_hits(node, "conn_sym")
        for ctx, (conn_id, lo, hi) in hits:
            if not overlaps(node.lo, node.hi, lo, hi):
                continue
            edge, c = self.conn_edge(ctx, conn_id)
            child = self.child_inst(ctx, c[0])
            if c[2] is None:
                edge.kind = "blackbox"
                name = child.path if child else "?"
                edge.detail = f".{c[1]}({c[3]}) of {name} (unknown module, direction unknown)"
                edges.append(edge)
            elif c[2] in ("in", "inout") and child is not None:
                edge.detail = f".{c[1]}({c[3]}) of {child.path}"
                port = ix.sym_in(child.body_id, c[1])
                if port is not None:
                    edge.ends.append(("r", Node(child, port)))
                edges.append(edge)
        return edges

    def clocked_count(self, node: Node) -> int:
        return self.ix.one("SELECT count(*) FROM access WHERE sym_id=? AND role='k'",
                           (node.sym.id,))[0]

    # ------------------------------------------------------------------ cones

    def cone(self, start: Node, *, forward: bool, depth: int, through_regs: bool,
             data_only: bool, clocks: bool, max_nodes: int):
        """Depth-first cone. Yields (level, role, node, edge, state).

        node is None for a step with nothing on the other side (a constant).
        state: '' expanded below, 'seen' already printed, 'reg' stops at a register,
        'depth' cut by the depth limit, 'input' / 'output' primary port,
        'end' nothing drives (or reads) it, 'const', 'unresolved', 'limit'.
        """
        step = self.loads if forward else self.drivers
        seen: set[tuple[int, int]] = {start.key}
        count = 0

        def expand(edges: list[Edge], level: int):
            nonlocal count
            for edge in edges:
                ends = [(r, n) for r, n in edge.ends if not (data_only and r != "r")]
                if edge.kind == "blackbox":
                    yield (level, "r", edge.detail, edge, "blackbox")
                elif not ends and not edge.unresolved and not forward:
                    yield (level, "r", None, edge, "const")
                for role, nxt in ends:
                    if count >= max_nodes:
                        yield (level, role, nxt, edge, "limit")
                        return
                    count += 1
                    yield from visit(nxt, level, role, edge)
                for path in edge.unresolved:
                    yield (level, "r", path, edge, "unresolved")

        def visit(nxt: Node, level: int, role: str, edge: Edge):
            if nxt.key in seen:
                yield (level, role, nxt, edge, "seen")
                return
            seen.add(nxt.key)
            if forward and edge.seq and not through_regs:
                yield (level, role, nxt, edge, "reg")
                return
            edges = step(nxt, clocks=clocks)
            if not forward and not through_regs and any(e.seq for e in edges):
                yield (level, role, nxt, edge, "reg")
            elif not edges:
                top_port = nxt.inst.parent is None and nxt.sym.dir is not None
                yield (level, role, nxt, edge,
                       ("output" if forward else "input") if top_port else "end")
            elif level + 1 >= depth:
                yield (level, role, nxt, edge, "depth")
            else:
                yield (level, role, nxt, edge, "")
                yield from expand(edges, level + 1)

        yield from expand(step(start, clocks=clocks), 0)

    # ------------------------------------------------------------------ paths

    def path(self, src: Node, dst: Node, *, clocks: bool = False, max_nodes: int = 40_000):
        """Shortest data-flow path from src to dst, as [(node, edge that led to it)].

        Searches forward from src and backward from dst at the same time. Returns None when
        there is no path, and raises SearchLimit when the budget ran out before an answer.
        """
        if src.key == dst.key:
            return [(src, None)]
        nodes: dict[tuple[int, int], Node] = {src.key: src, dst.key: dst}
        # fwd[k] = (previous key, edge) on the way from src; bwd[k] = (next key, edge) to dst
        fwd: dict[tuple[int, int], tuple | None] = {src.key: None}
        bwd: dict[tuple[int, int], tuple | None] = {dst.key: None}
        f_todo, b_todo = deque([src]), deque([dst])
        meet = None
        while f_todo and b_todo and meet is None:
            if len(fwd) + len(bwd) > max_nodes:
                raise SearchLimit(len(fwd) + len(bwd))
            forward = len(f_todo) <= len(b_todo)
            todo, mine, other = (f_todo, fwd, bwd) if forward else (b_todo, bwd, fwd)
            for _ in range(len(todo)):
                node = todo.popleft()
                step = self.loads if forward else self.drivers
                for edge in step(node, clocks=clocks):
                    for _role, nxt in edge.ends:
                        if nxt.key in mine:
                            continue
                        mine[nxt.key] = (node.key, edge)
                        nodes[nxt.key] = nxt
                        if nxt.key in other:
                            meet = nxt.key
                            break
                        todo.append(nxt)
                    if meet is not None:
                        break
                if meet is not None:
                    break
        if meet is None:
            return None
        chain = []
        key = meet
        while key is not None:
            step_ = fwd[key]
            chain.append((nodes[key], step_[1] if step_ else None))
            key = step_[0] if step_ else None
        chain.reverse()
        key = meet
        while bwd[key] is not None:
            nxt_key, edge = bwd[key]
            chain.append((nodes[nxt_key], edge))
            key = nxt_key
        return chain


class SearchLimit(Exception):
    """A search gave up after visiting this many signals."""
