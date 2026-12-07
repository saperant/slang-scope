"""Read side of the index: connection wrapper, name resolution, small helpers."""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass

from . import db

BITS = re.compile(r"^(.*)\[(\d+)(?::(\d+))?\]$")


class QueryError(Exception):
    """A query that cannot be answered as asked. The message is meant for the caller."""


@dataclass(frozen=True)
class Inst:
    id: int
    parent: int | None
    path: str
    name: str
    def_name: str
    body_id: int | None
    child_id: int | None
    depth: int


@dataclass(frozen=True)
class Sym:
    id: int
    body_id: int
    rel: str
    name: str
    kind: str
    dir: str | None
    type: str | None
    width: int | None
    value: str | None
    file_id: int | None
    line: int | None
    overridden: int | None = None


@dataclass(frozen=True)
class Node:
    """A signal in the elaborated design: a body symbol seen through one instance."""

    inst: Inst
    sym: Sym
    lo: int | None = None
    hi: int | None = None

    @property
    def path(self) -> str:
        return f"{self.inst.path}.{self.sym.rel}"

    @property
    def key(self) -> tuple[int, int]:
        return (self.inst.id, self.sym.id)

    def label(self) -> str:
        return self.path + bits_text(self.lo, self.hi, self.sym.width)


def bits_text(lo, hi, width=None) -> str:
    if lo is None:
        return ""
    if width and lo == 0 and hi == width - 1:
        return ""
    return f"[{lo}]" if lo == hi else f"[{hi}:{lo}]"


def overlaps(lo1, hi1, lo2, hi2) -> bool:
    if lo1 is None or lo2 is None:
        return True
    return lo1 <= hi2 and lo2 <= hi1


def like(pattern: str) -> tuple[str, str]:
    """Translate a user glob into a SQL operator and operand."""
    if "*" in pattern or "?" in pattern:
        return "GLOB", pattern
    return "=", pattern


class Index:
    def __init__(self, path: str | None = None):
        self.con: sqlite3.Connection = db.open_ro(path)
        self.cwd = os.getcwd()
        self._files: dict[int, str] = {}
        self._lines: dict[int, list[str]] = {}
        self._inst: dict[int, Inst] = {}
        self._sym: dict[int, Sym] = {}

    # --------------------------------------------------------------- basics

    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        return self.con.execute(sql, args).fetchall()

    def one(self, sql: str, args: tuple = ()):
        return self.con.execute(sql, args).fetchone()

    def meta(self, key: str, default: str = "") -> str:
        row = self.one("SELECT value FROM meta WHERE key=?", (key,))
        return row[0] if row else default

    def file(self, file_id: int | None) -> str:
        """Display path of a file: relative to the working directory when below it."""
        if file_id is None:
            return "?"
        path = self._files.get(file_id)
        if path is None:
            row = self.one("SELECT path FROM file WHERE id=?", (file_id,))
            path = row[0] if row else "?"
            if os.path.isabs(path):
                rel = os.path.relpath(path, self.cwd)
                if not rel.startswith(".."):
                    path = rel
            self._files[file_id] = path
        return path

    def at(self, file_id: int | None, line: int | None) -> str:
        return f"{self.file(file_id)}:{line}" if line else self.file(file_id)

    def src(self, file_id: int | None, line: int | None, limit: int = 110) -> str:
        """The source line, trimmed. Empty when the file cannot be read."""
        if file_id is None or not line:
            return ""
        lines = self._lines.get(file_id)
        if lines is None:
            row = self.one("SELECT path FROM file WHERE id=?", (file_id,))
            try:
                with open(row[0], encoding="utf-8", errors="replace") as f:
                    lines = f.read().split("\n")
            except (OSError, TypeError):
                lines = []
            self._lines[file_id] = lines
        if line > len(lines):
            return ""
        text = " ".join(lines[line - 1].split())
        return text if len(text) <= limit else text[: limit - 3] + "..."

    # ------------------------------------------------------------ row loaders

    def inst(self, inst_id: int) -> Inst:
        got = self._inst.get(inst_id)
        if got is None:
            got = Inst(*self.one("SELECT * FROM inst WHERE id=?", (inst_id,)))
            self._inst[inst_id] = got
        return got

    def inst_by_path(self, path: str) -> Inst | None:
        row = self.one("SELECT * FROM inst WHERE path=?", (path,))
        if row is None:
            return None
        got = Inst(*row)
        self._inst[got.id] = got
        return got

    def sym(self, sym_id: int) -> Sym:
        got = self._sym.get(sym_id)
        if got is None:
            got = Sym(*self.one("SELECT * FROM sym WHERE id=?", (sym_id,)))
            self._sym[sym_id] = got
        return got

    def sym_in(self, body_id: int | None, rel: str) -> Sym | None:
        if body_id is None:
            return None
        row = self.one("SELECT * FROM sym WHERE body_id=? AND rel=?", (body_id, rel))
        return Sym(*row) if row else None

    def first_inst(self, body_id: int) -> Inst | None:
        row = self.one("SELECT * FROM inst WHERE body_id=? ORDER BY depth, path LIMIT 1",
                       (body_id,))
        return Inst(*row) if row else None

    def params(self, body_id: int | None, *, local: bool = False) -> list[Sym]:
        if body_id is None:
            return []
        kinds = "('param','typeparam','localparam')" if local else "('param','typeparam')"
        return [Sym(*r) for r in self.q(
            f"SELECT * FROM sym WHERE body_id=? AND kind IN {kinds} AND rel=name ORDER BY id",
            (body_id,))]

    def params_text(self, body_id: int | None, limit: int = 6) -> str:
        """Parameters that the instantiation set, as 'NAME=value ...'."""
        ps = [p for p in self.params(body_id) if p.overridden]
        parts = [f"{p.name}={p.value}" for p in ps[:limit]]
        if len(ps) > limit:
            parts.append(f"+{len(ps) - limit}")
        return " ".join(parts)

    # ------------------------------------------------------------- resolution

    def resolve_abs(self, path: str) -> tuple[Inst, Sym | None, str] | None:
        """Split an absolute path into (instance, symbol, remainder).

        Finds the longest prefix that is an instance. The symbol is None when the remainder
        is empty or does not name a symbol of that instance's body.
        """
        inst = self.inst_by_path(path)
        if inst is not None:
            return inst, None, ""
        cut = len(path)
        while True:
            cut = path.rfind(".", 0, cut)
            if cut < 0:
                return None
            inst = self.inst_by_path(path[:cut])
            if inst is not None:
                rest = path[cut + 1:]
                return inst, self.sym_in(inst.body_id, rest), rest

    def split_bits(self, spec: str) -> tuple[str, int | None, int | None]:
        m = BITS.match(spec)
        if not m:
            return spec, None, None
        a = int(m.group(2))
        b = int(m.group(3)) if m.group(3) is not None else a
        return m.group(1), min(a, b), max(a, b)

    def find_signals(self, spec: str) -> tuple[list[Node], str | None]:
        """Resolve a user signal spec to nodes. Returns (nodes, note)."""
        for text, lo, hi in (spec, None, None), self.split_bits(spec):
            got = self.resolve_abs(text)
            if got and got[1] is not None:
                return [Node(got[0], got[1], lo, hi)], None
            nodes = self._signals_by_name(text, lo, hi)
            if nodes:
                return nodes, None
            if text == spec and not BITS.match(spec):
                break
        return [], None

    def _signals_by_name(self, text: str, lo, hi) -> list[Node]:
        rows: list = []
        if "." in text and "*" not in text:
            head, rel = text.split(".", 1)
            rows = self.q(
                "SELECT s.* FROM sym s JOIN body b ON b.id=s.body_id "
                "WHERE b.def_name=? AND s.rel=? AND s.kind IN ('net','var')", (head, rel))
        if not rows and "::" not in text:
            op, val = like(text)
            rows = self.q(
                f"SELECT * FROM sym WHERE (name {op} ? OR rel {op} ?) AND kind IN ('net','var') "
                "LIMIT 400", (val, val))
        nodes = []
        for r in rows:
            s = Sym(*r)
            inst = self.first_inst(s.body_id)
            if inst is not None:
                nodes.append(Node(inst, s, lo, hi))
        return nodes

    def one_signal(self, spec: str) -> tuple[Node, str | None]:
        """Resolve to exactly one node or explain why not."""
        nodes, _ = self.find_signals(spec)
        if not nodes:
            raise QueryError(f"no signal matches '{spec}'" + self.suggest(spec))
        distinct = {(n.sym.body_id, n.sym.rel) for n in nodes}
        if len(distinct) > 1:
            lines = [f"'{spec}' is ambiguous, {len(distinct)} candidates:"]
            for n in nodes[:15]:
                where = self.at(n.sym.file_id, n.sym.line)
                lines.append(f"  {n.path}  ({n.inst.def_name}, {where})")
            if len(nodes) > 15:
                lines.append(f"  ... +{len(nodes) - 15} more")
            raise QueryError("\n".join(lines))
        node = nodes[0]
        note = None
        n_inst = self.one("SELECT n_inst FROM body WHERE id=?", (node.sym.body_id,))[0]
        given = self.resolve_abs(self.split_bits(spec)[0]) or self.resolve_abs(spec)
        if n_inst > 1 and not (given and given[1] is not None):
            note = (f"note: {n_inst} instances share this elaboration of {node.inst.def_name}; "
                    f"using {node.inst.path}")
        return node, note

    def suggest(self, spec: str) -> str:
        tail = self.split_bits(spec)[0].rsplit(".", 1)[-1]
        rows = self.q("SELECT DISTINCT name FROM sym WHERE name LIKE ? LIMIT 6",
                      (f"%{tail}%",))
        if not rows:
            got = self.resolve_abs(spec)
            if got and got[2]:
                return f" ('{got[0].path}' is an instance, but it has no symbol '{got[2]}')"
            return ""
        return "; similar names: " + ", ".join(r[0] for r in rows)

    def find_insts(self, spec: str) -> list[Inst]:
        inst = self.inst_by_path(spec)
        if inst is not None:
            return [inst]
        op, val = like(spec)
        rows = self.q(f"SELECT * FROM inst WHERE path {op} ? OR def_name {op} ? "
                      "ORDER BY depth, path LIMIT 2000", (val, val))
        return [Inst(*r) for r in rows]
