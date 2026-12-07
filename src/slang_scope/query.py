"""The query commands. Each one fills an Output with compact, grep-style lines."""

from __future__ import annotations

import json
import os
import re
import sqlite3

from . import db
from .core import Index, Inst, Node, QueryError, Sym, bits_text, like
from .trace import Edge, SearchLimit, Tracer

ROLE_TEXT = {"r": "read", "w": "write", "c": "ctrl", "k": "clock", "p": "port", "x": "use"}
ARROW = {"r": "<-", "c": "<?", "k": "<@"}
ARROW_FWD = {"r": "->", "c": "?>", "k": "@>"}


class Output:
    """Collects result lines. Head lines are always printed; rows obey the limit."""

    def __init__(self, limit: int, as_json: bool):
        self.limit, self.as_json = limit, as_json
        self.items: list[tuple[str, str, dict | None]] = []
        self.n_rows = 0
        self.notes: list[str] = []

    def head(self, text: str) -> None:
        self.items.append(("head", text, None))

    def row(self, text: str, /, **data) -> None:
        self.n_rows += 1
        if self.limit and self.n_rows > self.limit:
            return
        self.items.append(("row", text, data))

    def note(self, text: str) -> None:
        self.notes.append(text)

    @property
    def full(self) -> bool:
        return bool(self.limit) and self.n_rows >= self.limit

    def render(self) -> str:
        hidden = self.n_rows - self.limit if self.limit and self.n_rows > self.limit else 0
        if self.as_json:
            doc = {"results": [d for kind, _, d in self.items if kind == "row"]}
            if hidden:
                doc["truncated"] = hidden
            if self.notes:
                doc["notes"] = self.notes
            return json.dumps(doc, indent=1)
        lines = [text for _, text, _ in self.items]
        if hidden:
            lines.append(f"... +{hidden} more (raise --limit or narrow the query)")
        lines.extend(self.notes)
        return "\n".join(lines)


# -------------------------------------------------------------------- overview


def status(ix: Index, out: Output) -> None:
    m = ix.meta
    out.head(f"index built {m('built')} by slang-scope {m('version')} (pyslang {m('pyslang')})")
    args = m("args")
    out.head(f"cwd: {m('cwd')}")
    if len(args) > 300:
        args = args[:300] + f" ... (+{len(args) - 300} chars)"
    out.head("args: " + args)
    out.head(f"tops: {tops_text(ix)}")
    counts = {t: ix.one(f"SELECT count(*) FROM {t}")[0]
              for t in ("file", "def", "body", "inst", "sym", "proc", "flow", "ref")}
    out.head("files {file}, definitions {def}, elaborated bodies {body}, instances {inst}, "
             "symbols {sym}, processes {proc}, assignments {flow}, references {ref}"
             .format(**counts))
    out.head(f"slang diagnostics: {m('errors')} errors, {m('warnings')} warnings "
             f"(see `slang-scope diags`)")
    problems = m("load_problems").splitlines()
    if problems:
        out.head(f"INCOMPLETE: slang could not load {len(problems)} inputs, e.g. "
                 + problems[0].removeprefix("error: "))
    n_bb = ix.one("SELECT count(*) FROM child WHERE child_body IS NULL")[0]
    if n_bb:
        names = ix.q("SELECT def_name, count(*) FROM child WHERE child_body IS NULL "
                     "GROUP BY def_name ORDER BY 2 DESC LIMIT 8")
        out.head(f"black boxes (unknown modules): {n_bb} instantiation sites: "
                 + ", ".join(f"{r[0]} x{r[1]}" for r in names))
    unused = ix.q("SELECT name FROM def d WHERE kind!='package' AND NOT EXISTS "
                  "(SELECT 1 FROM body b WHERE b.def_name=d.name) ORDER BY name")
    if unused:
        out.head(f"not elaborated (outside every top): {len(unused)} definitions, e.g. "
                 + ", ".join(r[0] for r in unused[:6]))
    warns = m("index_warnings")
    if warns:
        out.head(f"index warnings: {len(warns.splitlines())}; first: {warns.splitlines()[0]}")
    stale = db.stale_files(ix.con)
    if stale:
        out.head(f"STALE: sources changed since the build, e.g. {stale[0]}: rebuild")
    for kind, n in ix.q("SELECT severity, count(*) FROM diag GROUP BY 1"):
        out.row(f"diag {kind}: {n}", severity=kind, count=n)


def tops_text(ix: Index, limit: int = 8) -> str:
    tops = ix.meta("tops").split()
    if not tops:
        return "(none)"
    more = f" (+{len(tops) - limit} more, see `tree --depth 0`)" if len(tops) > limit else ""
    return " ".join(tops[:limit]) + more


def files(ix: Index, out: Output, pattern: str | None) -> None:
    for fid, path in ix.q("SELECT id, path FROM file ORDER BY path"):
        shown = ix.file(fid)
        if pattern and not _glob(pattern, shown) and not _glob(pattern, os.path.basename(path)):
            continue
        defs = ix.q("SELECT name FROM def WHERE file_id=? ORDER BY line", (fid,))
        out.row(shown + ("  " + " ".join(d[0] for d in defs) if defs else ""),
                file=shown, defs=[d[0] for d in defs])


def _glob(pattern: str, text: str) -> bool:
    import fnmatch

    return fnmatch.fnmatchcase(text, pattern) or pattern in text


def diags(ix: Index, out: Output, errors_only: bool, pattern: str | None) -> None:
    where, args = [], []
    if errors_only:
        where.append("severity='error'")
    if pattern:
        where.append("(code LIKE ? OR message LIKE ?)")
        args += [f"%{pattern}%", f"%{pattern}%"]
    sql = "SELECT severity, code, message, file_id, line FROM diag"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY severity='error' DESC, file_id, line"
    for sev, code, msg, fid, line in ix.q(sql, tuple(args)):
        out.row(f"{ix.at(fid, line)}: {sev} [{code}] {msg}",
                file=ix.file(fid), line=line, severity=sev, code=code, message=msg)


# ----------------------------------------------------------------- definitions


def sym_groups(ix: Index, rows) -> list[tuple[Sym, list[Sym]]]:
    """Group body-level symbols that are one declaration in the source."""
    groups: dict[tuple, list[Sym]] = {}
    for r in rows:
        s = r if isinstance(r, Sym) else Sym(*r)
        groups.setdefault((s.file_id, s.line, s.name, s.kind), []).append(s)
    return [(g[0], g) for g in groups.values()]


def owner(ix: Index, s: Sym) -> str:
    b = ix.one("SELECT def_name, kind FROM body WHERE id=?", (s.body_id,))
    if b is None:
        return s.rel
    if b[1] == "package":
        return f"{b[0]}::{s.rel}"
    if b[1] == "unit":
        return s.rel
    return f"{b[0]}.{s.rel}"


def describe_sym(ix: Index, s: Sym, group: list[Sym]) -> str:
    kind = f"{s.dir} port" if s.dir else s.kind
    text = f"{kind} {owner(ix, s)}"
    types = sorted({g.type for g in group if g.type})
    if types:
        text += f"  {types[0]}" + (f" (+{len(types) - 1} other types)" if len(types) > 1 else "")
    values = []
    for g in group:
        if g.value is not None and g.value not in values:
            values.append(g.value)
    if values:
        text += " = " + " | ".join(values[:6]) + (" | ..." if len(values) > 6 else "")
    return text


def lookup_syms(ix: Index, name: str, kinds: str | None = None) -> list[Sym]:
    cond = f" AND s.kind IN {kinds}" if kinds else ""
    if "::" in name:
        pkg, member = name.split("::", 1)
        op, val = like(member)
        rows = ix.q(f"SELECT s.* FROM sym s JOIN body b ON b.id=s.body_id WHERE b.def_name=? "
                    f"AND b.kind IN ('package','unit') AND s.name {op} ?{cond}", (pkg, val))
    elif "." in name:
        got = ix.resolve_abs(name)
        if got and got[1] is not None:
            return [got[1]]
        head, rel = name.split(".", 1)
        op, val = like(rel)
        rows = ix.q(f"SELECT s.* FROM sym s JOIN body b ON b.id=s.body_id WHERE b.def_name=? "
                    f"AND s.rel {op} ?{cond}", (head, val))
    else:
        op, val = like(name)
        rows = ix.q(f"SELECT s.* FROM sym s WHERE s.name {op} ?{cond} ORDER BY s.id LIMIT 5000",
                    (val,))
    return [Sym(*r) for r in rows]


def define(ix: Index, out: Output, name: str) -> None:
    op, val = like(name)
    for n, kind, fid, line, end in ix.q(
            f"SELECT name, kind, file_id, line, end_line FROM def WHERE name {op} ? "
            "ORDER BY name", (val,)):
        n_inst = ix.one("SELECT count(*) FROM inst WHERE def_name=?", (n,))[0]
        n_body = ix.one("SELECT count(*) FROM body WHERE def_name=?", (n,))[0]
        extra = ""
        if kind != "package":
            extra = (f"  ({n_inst} instances, {n_body} elaborations)" if n_inst
                     else "  (not elaborated)")
        out.row(f"{ix.at(fid, line)}: {kind} {n}  lines {line}-{end}{extra}",
                file=ix.file(fid), line=line, kind=kind, name=n, instances=n_inst)
    for s, group in sym_groups(ix, lookup_syms(ix, name)):
        out.row(f"{ix.at(s.file_id, s.line)}: {describe_sym(ix, s, group)}",
                file=ix.file(s.file_id), line=s.line, kind=s.kind, name=owner(ix, s),
                type=s.type, value=s.value)
    for n, fid, line, params, body in ix.q(
            f"SELECT name, file_id, line, params, body FROM macro WHERE name {op} ?", (val,)):
        out.row(f"{ix.at(fid, line)}: macro `{n}{params or ''} {body}".rstrip(),
                file=ix.file(fid), line=line, kind="macro", name=n, body=body)
    if not out.n_rows:
        raise QueryError(f"nothing named '{name}'" + ix.suggest(name))


def refs(ix: Index, out: Output, name: str, role: str | None) -> None:
    seen: set = set()
    syms = lookup_syms(ix, name)
    groups = sym_groups(ix, syms)
    if len(groups) > 1 and "*" not in name:
        out.note(f"note: '{name}' matches {len(groups)} declarations; qualify it as "
                 "module.name or pkg::name to narrow: "
                 + ", ".join(owner(ix, g[0]) for g in groups[:8])
                 + (" ..." if len(groups) > 8 else ""))
    ids = [s.id for s in syms]
    for chunk in range(0, len(ids), 500):
        part = ids[chunk:chunk + 500]
        marks = ",".join("?" * len(part))
        for fid, line, col, r in ix.q(
                f"SELECT DISTINCT file_id, line, col, role FROM ref WHERE sym_id IN ({marks}) "
                "ORDER BY file_id, line, col", tuple(part)):
            if role and r != role:
                continue
            if (fid, line, col) in seen:
                continue
            seen.add((fid, line, col))
            out.row(f"{ix.at(fid, line)}: {ROLE_TEXT.get(r, r):5} {ix.src(fid, line)}",
                    file=ix.file(fid), line=line, col=col, role=ROLE_TEXT.get(r, r))
    if not role:
        # variables and ports declared with a typedef count as uses of it
        for s, _group in groups:
            if s.kind != "typedef":
                continue
            qual = owner(ix, s)
            pat = re.compile(r"(?<![\w:.$])" + re.escape(qual) + r"(?![\w$])")
            for r in ix.q("SELECT * FROM sym WHERE type LIKE ? AND kind IN ('net','var') "
                          "ORDER BY file_id, line", (f"%{qual}%",)):
                u = Sym(*r)
                if pat.search(u.type or "") and (u.file_id, u.line, 0) not in seen:
                    seen.add((u.file_id, u.line, 0))
                    out.row(f"{ix.at(u.file_id, u.line)}: type  {ix.src(u.file_id, u.line)}",
                            file=ix.file(u.file_id), line=u.line, role="type")
    op, val = like(name)
    if not role:
        sites: dict[tuple, list] = {}
        for dn, rel, bid, cb, fid, line in ix.q(
                f"SELECT def_name, rel, body_id, child_body, file_id, line FROM child "
                f"WHERE def_name {op} ? ORDER BY file_id, line, id", (val,)):
            sites.setdefault((fid, line, dn, bid), []).append((rel, cb))
        for (fid, line, dn, bid), members in sites.items():
            rel, cb = members[0]
            parent = ix.one("SELECT def_name FROM body WHERE id=?", (bid,))[0]
            params = ix.params_text(cb, 4)
            out.row(f"{ix.at(fid, line)}: inst  {dn} {rel} in {parent}"
                    + (f" (+{len(members) - 1} more from this line)" if len(members) > 1 else "")
                    + (f"  [{params}]" if params else ""),
                    file=ix.file(fid), line=line, role="inst", module=dn, parent=parent,
                    count=len(members))
        for _n, fid, line in ix.q(
                f"SELECT name, file_id, line FROM macro_use WHERE name {op} ? "
                "ORDER BY file_id, line", (val,)):
            out.row(f"{ix.at(fid, line)}: macro {ix.src(fid, line)}",
                    file=ix.file(fid), line=line, role="macro")
    if not out.n_rows:
        if syms:
            raise QueryError(f"'{name}' is declared but the index holds no references to it "
                             "(uses inside declarations, e.g. a parameter in a port width, "
                             "are not tracked: fall back to a text search)")
        raise QueryError(f"nothing named '{name}'" + ix.suggest(name))


# ------------------------------------------------------------------- hierarchy


def insts(ix: Index, out: Output, name: str) -> None:
    found = ix.find_insts(name)
    if not found:
        bb = ix.q("SELECT body_id, rel, file_id, line FROM child WHERE def_name=? "
                  "AND child_body IS NULL", (name,))
        if bb:
            out.head(f"{name} is an unknown module (black box), instantiated at:")
            for bid, rel, fid, line in bb:
                parent = ix.one("SELECT def_name FROM body WHERE id=?", (bid,))[0]
                out.row(f"{ix.at(fid, line)}: {parent}.{rel}", file=ix.file(fid), line=line)
            return
        if ix.one("SELECT 1 FROM def WHERE name=?", (name,)):
            raise QueryError(f"'{name}' is defined but never instantiated under the tops "
                             f"({tops_text(ix)})")
        raise QueryError(f"no instance or module matches '{name}'")
    bodies = {i.body_id for i in found if i.body_id is not None}
    out.head(f"{len(found)} instances, {len(bodies)} distinct elaborations")
    for i in found:
        fid, line = (None, None)
        if i.child_id is not None:
            fid, line = ix.one("SELECT file_id, line FROM child WHERE id=?", (i.child_id,))
        params = ix.params_text(i.body_id)
        where = f"{ix.at(fid, line)}: " if line else ""
        out.row(f"{where}{i.path}  {i.def_name}" + (f"  [{params}]" if params else "")
                + ("  (black box)" if i.body_id is None else ""),
                path=i.path, module=i.def_name, body=i.body_id, file=ix.file(fid), line=line,
                params={p.name: p.value for p in ix.params(i.body_id)})


def subtree_size(ix: Index, body_id: int | None, memo: dict) -> int:
    if body_id is None:
        return 0
    if body_id in memo:
        return memo[body_id]
    memo[body_id] = 0
    total = 0
    for (cb,) in ix.q("SELECT child_body FROM child WHERE body_id=?", (body_id,)):
        total += 1 + subtree_size(ix, cb, memo)
    memo[body_id] = total
    return total


INDEXED = re.compile(r"^(.*)\[(\d+)\]$")


def tree(ix: Index, out: Output, path: str | None, depth: int) -> None:
    if path:
        roots = ix.find_insts(path)
        if not roots:
            raise QueryError(f"no instance or module matches '{path}'")
        if len({r.body_id for r in roots}) > 1 and ix.inst_by_path(path) is None:
            out.note(f"note: {len(roots)} instances match; showing {roots[0].path}")
        roots = roots[:1]
    else:
        roots = [Inst(*r) for r in ix.q("SELECT * FROM inst WHERE parent IS NULL ORDER BY path")]
    memo: dict = {}

    def emit(inst: Inst, label: str, level: int, mult: int) -> None:
        below = subtree_size(ix, inst.body_id, memo)
        text = f"{'  ' * level}{label}  {inst.def_name}"
        if mult > 1:
            text += f"  x{mult}"
        params = ix.params_text(inst.body_id, 4)
        if params:
            text += f"  [{params}]"
        if inst.body_id is None:
            text += "  (black box)"
        cut = level >= depth and below
        if cut:
            text += f"  (+{below} below)"
        out.row(text, path=inst.path, module=inst.def_name, depth=level, count=mult,
                below=below)
        if cut or out.full:
            return
        kids = [Inst(*r) for r in ix.q("SELECT * FROM inst WHERE parent=? ORDER BY id",
                                       (inst.id,))]
        # fold runs of array / generate-loop siblings that elaborate identically
        groups: dict[tuple, list[Inst]] = {}
        for k in kids:
            rel = k.path[len(inst.path) + 1:]
            m = re.match(r"^(.*?)\[\d+\](.*)$", rel)
            key = (m.group(1), m.group(2), k.body_id) if m else (rel, None, k.body_id)
            groups.setdefault(key, []).append(k)
        for (base, tail, _), members in groups.items():
            first = members[0]
            rel = first.path[len(inst.path) + 1:]
            if len(members) > 1 and tail is not None:
                idx = [int(re.match(r"^.*?\[(\d+)\]", m.path[len(inst.path) + 1:]).group(1))
                       for m in members]
                rel = f"{base}[{min(idx)}..{max(idx)}]{tail}"
            emit(first, rel, level + 1, len(members))

    for r in roots:
        emit(r, r.path, 0, 1)


# ----------------------------------------------------------------- show/outline


def ports_of(ix: Index, body_id: int) -> list[Sym]:
    return [Sym(*r) for r in ix.q(
        "SELECT * FROM sym WHERE body_id=? AND (dir IS NOT NULL OR kind='ifport') ORDER BY id",
        (body_id,))]


def show_instance(ix: Index, out: Output, inst: Inst) -> None:
    d = ix.one("SELECT kind, file_id, line FROM def WHERE name=?", (inst.def_name,))
    where = f"  defined at {ix.at(d[1], d[2])}" if d else ""
    out.head(f"{inst.path}  {d[0] if d else 'module'} {inst.def_name}{where}")
    if inst.body_id is None:
        out.head("black box: the module definition was not found")
    else:
        n = ix.one("SELECT n_inst FROM body WHERE id=?", (inst.body_id,))[0]
        if n > 1:
            out.head(f"shares its elaboration with {n - 1} other instances "
                     f"(see `insts {inst.def_name}`)")
    if inst.child_id is not None:
        fid, line = ix.one("SELECT file_id, line FROM child WHERE id=?", (inst.child_id,))
        out.head(f"instantiated at {ix.at(fid, line)}")
    for p in ix.params(inst.body_id):
        out.row(f"  param {p.name} = {p.value}" + ("  (set by instantiation)" if p.overridden
                                                    else ""),
                kind="param", name=p.name, value=p.value, overridden=bool(p.overridden))
    conns = {}
    if inst.child_id is not None:
        conns = {r[0]: r[1] for r in ix.q("SELECT port, expr FROM conn WHERE child_id=?",
                                          (inst.child_id,))}
        for port, target in ix.q("SELECT port, target FROM ifconn WHERE inst_id=?",
                                 (inst.id,)):
            conns[port] = target
    if inst.body_id is not None:
        for p in ports_of(ix, inst.body_id):
            conn = ""
            if p.name in conns:
                conn = f"  <= {conns[p.name]}" if conns[p.name] is not None else "  (unconnected)"
            kind = p.dir or "interface"
            out.row(f"  {kind:5} {p.name}  {p.type or ''}{conn}", kind="port", name=p.name,
                    dir=p.dir, type=p.type, connection=conns.get(p.name))
        kids = ix.q("SELECT def_name, count(*) FROM inst WHERE parent=? GROUP BY def_name "
                    "ORDER BY 2 DESC", (inst.id,))
        if kids:
            out.row("  children: " + ", ".join(f"{k[0]} x{k[1]}" if k[1] > 1 else k[0]
                                               for k in kids),
                    kind="children", modules={k[0]: k[1] for k in kids})
    elif inst.child_id is not None:
        for port, expr in conns.items():
            out.row(f"  ?     {port}  <= {expr}", kind="port", name=port, connection=expr)


def edge_text(ix: Index, e: Edge) -> str:
    if e.kind in ("port", "blackbox"):
        return f"{ix.at(e.file_id, e.line)}: port {e.detail}"
    clock = f" @({e.clock})" if e.clock else ""
    return f"{ix.at(e.file_id, e.line)}: {e.kind}{clock}: {ix.src(e.file_id, e.line, 90)}"


def short(node: Node, home: Node | None) -> str:
    """Label of a node; relative (leading dot) when it sits in the same instance as home."""
    if home is not None and node.inst.id == home.inst.id:
        return "." + node.sym.rel + bits_text(node.lo, node.hi, node.sym.width)
    return node.label()


def ends_text(e: Edge, forward: bool, home: Node | None = None, per: int = 10) -> list[str]:
    lines = []
    names = {"r": "data", "c": "ctrl", "k": "clock"}
    if forward:
        names = {"r": "drives", "c": "controls", "k": "clocks"}
    for role in ("r", "c", "k"):
        labels = []
        for r, n in e.ends:
            if r == role and short(n, home) not in labels:
                labels.append(short(n, home))
        if role == "r":
            labels += [f"{u} (unresolved)" for u in e.unresolved]
        if labels:
            more = f" +{len(labels) - per}" if len(labels) > per else ""
            lines.append(f"    {names[role]}: " + " ".join(labels[:per]) + more)
    return lines


def signal_head(ix: Index, node: Node) -> str:
    s = node.sym
    kind = f"{s.dir} port" if s.dir else s.kind
    text = f"{node.label()}  {kind} {s.type or ''}".rstrip()
    return f"{text}  in {node.inst.def_name}, declared {ix.at(s.file_id, s.line)}"


def show(ix: Index, out: Output, spec: str) -> None:
    inst = ix.inst_by_path(spec)
    if inst is not None:
        return show_instance(ix, out, inst)
    nodes, _ = ix.find_signals(spec)
    if nodes and len({(n.sym.body_id, n.sym.rel) for n in nodes}) == 1:
        node, note = ix.one_signal(spec)
        out.head(signal_head(ix, node))
        tr = Tracer(ix)
        drv, lds = tr.drivers(node), tr.loads(node)
        out.head(f"drivers: {len(drv)}, loads: {len(lds)}"
                 + (f", clocks {tr.clocked_count(node)} assignments"
                    if tr.clocked_count(node) else ""))
        for e in drv:
            out.row("  driven by " + edge_text(ix, e), kind="driver", file=ix.file(e.file_id),
                    line=e.line)
        for e in lds:
            out.row("  read by   " + edge_text(ix, e), kind="load", file=ix.file(e.file_id),
                    line=e.line)
        if note:
            out.note(note)
        return None
    if ix.one("SELECT 1 FROM def WHERE name=?", (spec,)):
        return outline(ix, out, spec)
    syms = lookup_syms(ix, spec)
    if syms:
        for s, group in sym_groups(ix, syms):
            out.row(f"{ix.at(s.file_id, s.line)}: {describe_sym(ix, s, group)}",
                    file=ix.file(s.file_id), line=s.line, kind=s.kind, name=owner(ix, s))
        return None
    found = ix.find_insts(spec)
    if found:
        return show_instance(ix, out, found[0])
    raise QueryError(f"nothing named '{spec}'" + ix.suggest(spec))


def outline_body(ix: Index, out: Output, name: str, body_id: int, n_bodies: int) -> None:
    d = ix.one("SELECT kind, file_id, line, end_line FROM def WHERE name=?", (name,))
    b = ix.one("SELECT n_inst, canon_path FROM body WHERE id=?", (body_id,))
    out.head(f"{ix.at(d[1], d[2])}: {d[0]} {name}  lines {d[2]}-{d[3]}  "
             f"({b[0]} instances" + (f", showing 1 of {n_bodies} elaborations: {b[1]})"
                                     if n_bodies > 1 else ")"))
    for p in ix.params(body_id, local=True):
        out.row(f"  {p.kind} {p.name} = {p.value}", kind=p.kind, name=p.name, value=p.value)
    for p in ports_of(ix, body_id):
        out.row(f"  {p.dir or 'interface'} {p.name}  {p.type or ''}", kind="port", name=p.name,
                dir=p.dir, type=p.type)
    for r in ix.q("SELECT * FROM sym WHERE body_id=? AND dir IS NULL AND kind IN "
                  "('net','var','typedef','function','task') ORDER BY file_id, line, id",
                  (body_id,)):
        s = Sym(*r)
        out.row(f"  {s.kind} {s.rel}  {s.type or ''}  :{s.line}", kind=s.kind, name=s.rel,
                type=s.type, line=s.line)
    for pid, kind, clock, _fid, line, end in ix.q(
            "SELECT id, kind, clock, file_id, line, end_line FROM proc WHERE body_id=? "
            "AND kind NOT IN ('assign','gate') ORDER BY file_id, line", (body_id,)):
        written = ix.q("SELECT DISTINCT s.rel FROM flow f JOIN access a ON a.flow_id=f.id "
                       "JOIN sym s ON s.id=a.sym_id WHERE f.proc_id=? AND a.role='w' LIMIT 9",
                       (pid,))
        names = " ".join(w[0] for w in written[:8]) + (" ..." if len(written) > 8 else "")
        clock_text = f" @({clock})" if clock else ""
        out.row(f"  {kind}{clock_text} :{line}-{end}  writes: {names}",
                kind=kind, line=line, end_line=end, clock=clock,
                writes=[w[0] for w in written])
    n_assign = ix.one("SELECT count(*) FROM proc WHERE body_id=? AND kind IN ('assign','gate')",
                      (body_id,))[0]
    if n_assign:
        out.row(f"  {n_assign} continuous assignments / gates", kind="assigns", count=n_assign)
    for rel, dn, cb, line in ix.q(
            "SELECT rel, def_name, child_body, line FROM child WHERE body_id=? ORDER BY id",
            (body_id,)):
        params = ix.params_text(cb, 4)
        out.row(f"  inst {rel}  {dn}" + (f"  [{params}]" if params else "")
                + ("  (black box)" if cb is None else "") + f"  :{line}",
                kind="inst", name=rel, module=dn, line=line)


def outline(ix: Index, out: Output, name: str) -> None:
    bodies = ix.q("SELECT id FROM body WHERE def_name=? ORDER BY n_inst DESC, id", (name,))
    if bodies:
        kind = ix.one("SELECT kind FROM body WHERE id=?", (bodies[0][0],))[0]
        if kind == "package":
            d = ix.one("SELECT file_id, line, end_line FROM def WHERE name=?", (name,))
            out.head(f"{ix.at(d[0], d[1])}: package {name}  lines {d[1]}-{d[2]}")
            for r in ix.q("SELECT * FROM sym WHERE body_id=? ORDER BY file_id, line, id",
                          (bodies[0][0],)):
                s = Sym(*r)
                value = f" = {s.value}" if s.value is not None else ""
                out.row(f"  {s.kind} {s.rel}{value}  {s.type or ''}  :{s.line}".rstrip(),
                        kind=s.kind, name=s.rel, value=s.value, type=s.type, line=s.line)
            return
        return outline_body(ix, out, name, bodies[0][0], len(bodies))
    d = ix.one("SELECT kind, file_id, line, end_line FROM def WHERE name=?", (name,))
    if d:
        out.head(f"{ix.at(d[1], d[2])}: {d[0]} {name}  lines {d[2]}-{d[3]}")
        out.note(f"note: {name} is not instantiated under the tops ({tops_text(ix)}), so it "
                 "was not elaborated; rebuild with --top to index it")
        return None
    # a file: outline everything defined in it
    hits = [(fid, path) for fid, path in ix.q("SELECT id, path FROM file")
            if path.endswith(name) or ix.file(fid) == name]
    if not hits:
        raise QueryError(f"no module, package or file matches '{name}'")
    for fid, _ in hits:
        defs = ix.q("SELECT name, kind, line, end_line FROM def WHERE file_id=? ORDER BY line",
                    (fid,))
        if len(hits) == 1 and len(defs) == 1:
            return outline(ix, out, defs[0][0])
        if not defs:
            out.head(f"{ix.file(fid)}: no definitions")
        for n, kind, line, end in defs:
            n_inst = ix.one("SELECT count(*) FROM inst WHERE def_name=?", (n,))[0]
            out.row(f"{ix.file(fid)}:{line}: {kind} {n}  lines {line}-{end}"
                    + (f"  ({n_inst} instances)" if kind != "package" else ""),
                    file=ix.file(fid), line=line, kind=kind, name=n)
    return None


# -------------------------------------------------------------------- tracing


def trace_step(ix: Index, out: Output, spec: str, forward: bool, clocks: bool) -> None:
    node, note = ix.one_signal(spec)
    tr = Tracer(ix)
    out.head(signal_head(ix, node))
    edges = tr.loads(node, clocks=clocks) if forward else tr.drivers(node, clocks=clocks)
    for e in edges:
        lines = [edge_text(ix, e)] + ends_text(e, forward, node)
        out.row("\n".join(lines), file=ix.file(e.file_id), line=e.line, kind=e.kind,
                clock=e.clock, detail=e.detail or None,
                ends=[{"role": r, "signal": n.label()} for r, n in e.ends],
                unresolved=e.unresolved)
    if not edges:
        s = node.sym
        if forward:
            what = ("primary output" if s.dir == "out" and node.inst.parent is None
                    else "nothing reads it")
        else:
            what = ("primary input" if s.dir == "in" and node.inst.parent is None
                    else "no driver found")
        out.note(f"({what})")
    if any(n.inst.id == node.inst.id for e in edges for _, n in e.ends):
        out.note(f"(.name is relative to {node.inst.path})")
    n_clk = tr.clocked_count(node)
    if forward and n_clk and not clocks:
        out.note(f"note: also clocks {n_clk} assignments (add --clocks to list them)")
    if note:
        out.note(note)


STATE_TEXT = {
    "seen": "(seen above)", "reg": "[reg]", "depth": "[...]", "input": "[primary input]",
    "output": "[primary output]", "end": "[end]", "const": "", "unresolved": "(unresolved)",
    "limit": "[node limit]", "blackbox": "",
}


def trace_cone(ix: Index, out: Output, spec: str, forward: bool, depth: int,
               through_regs: bool, data_only: bool, clocks: bool) -> None:
    node, note = ix.one_signal(spec)
    tr = Tracer(ix)
    out.head(signal_head(ix, node))
    arrows = ARROW_FWD if forward else ARROW
    n_seen = 0
    for level, role, nxt, e, state in tr.cone(
            node, forward=forward, depth=depth, through_regs=through_regs,
            data_only=data_only, clocks=clocks, max_nodes=max(out.limit * 4, 400)):
        if state == "seen":
            n_seen += 1
            continue
        pad = "  " * (level + 1)
        where = f"{ix.at(e.file_id, e.line)} {e.kind}"
        if nxt is None:
            label = "(constant)"
        elif isinstance(nxt, str):
            label = nxt
        else:
            label = nxt.label()
        tag = STATE_TEXT.get(state, "")
        if state == "reg" and e.clock and forward:
            tag = f"[reg @({e.clock})]"
        text = f"{pad}{arrows.get(role, '<-')} {label}  {tag}".rstrip()
        out.row(f"{text}  ({where})", depth=level + 1, role=role,
                signal=label, state=state or "expanded", file=ix.file(e.file_id), line=e.line,
                kind=e.kind)
        if out.full:
            break
    if not out.n_rows:
        out.note("(empty cone)")
    legend = "<- data, <? control, <@ clock" if not forward else "-> data, ?> control, @> clock"
    out.note(f"legend: {legend}; [reg] stops at a register (--through-regs to continue), "
             f"[...] cut at --depth {depth}"
             + (f"; {n_seen} repeated visits omitted" if n_seen else ""))
    if note:
        out.note(note)


def trace_path(ix: Index, out: Output, src: str, dst: str, clocks: bool) -> None:
    a, note_a = ix.one_signal(src)
    b, note_b = ix.one_signal(dst)
    tr = Tracer(ix)
    try:
        chain = tr.path(a, b, clocks=clocks)
        if chain is None:
            chain = tr.path(b, a, clocks=clocks)
            if chain is None:
                raise QueryError(f"no data-flow path between {a.path} and {b.path} "
                                 "(in either direction)")
            out.note(f"note: no path from {a.path} to {b.path}; showing the reverse direction")
    except SearchLimit as ex:
        raise QueryError(f"gave up after visiting {ex.args[0]} signals without connecting "
                         f"{a.path} and {b.path}; they are far apart or unrelated. Narrow it "
                         "down with fanin / fanout from either end") from ex
    for n, (node, e) in enumerate(chain):
        if e is None:
            out.row(node.label(), step=n, signal=node.label())
        else:
            reg = " [reg]" if e.seq else ""
            out.row(f"  -> {node.label()}{reg}  ({ix.at(e.file_id, e.line)} {e.kind}"
                    + (f" {e.detail}" if e.detail else "") + ")",
                    step=n, signal=node.label(), file=ix.file(e.file_id), line=e.line,
                    kind=e.kind, registered=e.seq)
    for note in (note_a, note_b):
        if note:
            out.note(note)


# ---------------------------------------------------------------- preprocessor


def macros(ix: Index, out: Output, name: str) -> None:
    op, val = like(name)
    for n, fid, line, params, body in ix.q(
            f"SELECT name, file_id, line, params, body FROM macro WHERE name {op} ? "
            "ORDER BY name, file_id, line", (val,)):
        out.row(f"{ix.at(fid, line)}: define `{n}{params or ''} {body}".rstrip(),
                file=ix.file(fid), line=line, kind="define", name=n, body=body)
    for n, fid, line in ix.q(
            f"SELECT name, file_id, line FROM macro_use WHERE name {op} ? "
            "ORDER BY file_id, line", (val,)):
        out.row(f"{ix.at(fid, line)}: use    {ix.src(fid, line)}",
                file=ix.file(fid), line=line, kind="use", name=n)
    if not out.n_rows:
        raise QueryError(f"no macro matches '{name}'")


def includes(ix: Index, out: Output, name: str) -> None:
    for fid, line, target in ix.q("SELECT file_id, line, target FROM include ORDER BY 1, 2"):
        src = ix.file(fid)
        if name in os.path.basename(target) or src.endswith(name):
            out.row(f"{src}:{line}: includes {target}", file=src, line=line, target=target)
    if not out.n_rows:
        raise QueryError(f"no include of or from '{name}'")


# ------------------------------------------------------------------------- sql


def sql(ix: Index, out: Output, statement: str) -> None:
    try:
        cur = ix.con.execute(statement)
    except sqlite3.Error as ex:
        raise QueryError(f"SQL error: {ex} (see `slang-scope schema`)") from ex
    cols = [c[0] for c in cur.description or []]
    out.head("|".join(cols))
    for r in cur:
        out.row("|".join("" if v is None else str(v) for v in r),
                **dict(zip(cols, r, strict=False)))


def schema(ix: Index, out: Output) -> None:
    out.head(db.SCHEMA.strip())
