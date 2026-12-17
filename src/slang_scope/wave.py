"""Waveforms next to the index: read a VCD (built in) or an FST / GHW (with the optional
pywellen package), map its scopes onto the elaborated design, and answer questions that
need values: what a signal was at a time, why it had that value (which driver, which
branch, which inputs), which states and transitions of a state machine a run covered.

Times are in the units of the dump (`wave` prints its timescale); a number may carry a
unit (`40ns`) when the dump has a timescale to convert it with.
"""

from __future__ import annotations

import bisect
import json
import os
import re
from dataclasses import dataclass

from .core import Index, Inst, Node, QueryError, Sym, make_node
from .exprtree import Bits

UNITS = {"s": 0, "ms": -3, "us": -6, "ns": -9, "ps": -12, "fs": -15}
STATE_FILE = "wave.json"


# ------------------------------------------------------------------------ reading


def norm_name(name: str) -> str:
    """A scope or variable name as the index writes it: escaped identifiers without the
    backslash, generate indexes in brackets (Verilator writes gen(0) or gen__BRA__0__KET__)."""
    name = name.strip()
    if name.startswith("\\"):
        name = name[1:]
    name = name.replace("__BRA__", "[").replace("__KET__", "]")
    name = re.sub(r"\((\d+)\)", r"[\1]", name)
    return name


@dataclass
class Var:
    path: str
    width: int
    key: object  # the dump's own handle: an id code, or a pywellen Var
    real: bool = False


class Wave:
    """The signals of a dump and their changes. Values are strings of 0 1 x z, most
    significant bit first, as a dump has them (shorter strings extend as Verilog does)."""

    def __init__(self, path: str):
        self.path = path
        self.vars: dict[str, Var] = {}
        self.scopes: dict[str, set[str]] = {}  # scope path -> names of what is in it
        self.timescale: tuple[int, int] | None = None  # (number, power of ten)
        self.end = 0
        self._hist: dict[object, tuple[list[int], list[str]]] = {}
        self.format = "vcd"
        ext = os.path.splitext(path)[1].lower()
        if not os.path.exists(path):
            raise QueryError(f"no waveform at {path}")
        try:
            import pywellen  # noqa: F401
            have_wellen = True
        except ImportError:
            have_wellen = False
        if ext in (".fst", ".ghw") or (have_wellen and ext != ".vcd") or (
                have_wellen and os.environ.get("SLANG_SCOPE_WELLEN") == "1"):
            if not have_wellen:
                raise QueryError(f"reading {ext} needs the pywellen package: "
                                 "pip install 'slang-scope[wave]' (a VCD needs nothing)")
            self._open_wellen()
        else:
            self._open_vcd()

    # ---- VCD -----------------------------------------------------------------------

    def _open_vcd(self) -> None:
        stack: list[str] = []
        codes: dict[str, list[Var]] = {}
        with open(self.path, encoding="utf-8", errors="replace") as f:
            words: list[str] = []
            for line in f:
                words += line.split()
                if "$enddefinitions" in words:
                    break
                while "$end" in words:
                    cut = words.index("$end")
                    cmd, words = words[:cut], words[cut + 1:]
                    self._vcd_command(cmd, stack, codes)
        self._codes = codes

    def _vcd_command(self, cmd: list[str], stack: list[str], codes: dict) -> None:
        if not cmd:
            return
        kind = cmd[0]
        if kind == "$scope" and len(cmd) >= 3:
            stack.append(norm_name(cmd[2]))
            here = ".".join(stack)
            self.scopes.setdefault(here, set())
            if len(stack) > 1:
                self.scopes.setdefault(".".join(stack[:-1]), set()).add(stack[-1])
        elif kind == "$upscope" and stack:
            stack.pop()
        elif kind == "$var" and len(cmd) >= 5:
            vtype, width, code, name = cmd[1], int(cmd[2]), cmd[3], norm_name(cmd[4])
            if vtype == "parameter":
                return
            if len(cmd) > 5 and cmd[5].startswith("[") and ":" not in cmd[5] and width == 1:
                name += cmd[5]  # one bit of a vector dumped on its own: v[3]
            path = ".".join(stack + [name])
            v = Var(path, width, code, real=vtype in ("real", "realtime"))
            self.vars[path] = v
            codes.setdefault(code, []).append(v)
            if stack:
                self.scopes.setdefault(".".join(stack), set()).add(name)
        elif kind == "$timescale":
            m = re.match(r"(\d+)\s*([a-z]+)", "".join(cmd[1:]))
            if m and m.group(2) in UNITS:
                self.timescale = (int(m.group(1)), UNITS[m.group(2)])

    def _load_vcd(self) -> None:
        """Read every value change once; kept for all variables."""
        hist: dict[str, tuple[list[int], list[str]]] = {c: ([], []) for c in self._codes}
        t = 0
        in_body = False
        with open(self.path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if not in_body:
                    if "$enddefinitions" in line:
                        in_body = True
                    continue
                for tok_line in (line,):
                    s = tok_line.strip()
                    if not s:
                        continue
                    c = s[0]
                    if c == "#":
                        try:
                            t = int(s[1:].split()[0])
                        except ValueError:
                            continue
                        self.end = max(self.end, t)
                    elif c in "01xXzZ":
                        self._push(hist, s[1:].strip(), t, c.lower())
                    elif c in "bB":
                        parts = s[1:].split()
                        if len(parts) == 2:
                            self._push(hist, parts[1], t, parts[0].lower())
                    elif c in "rR":
                        parts = s[1:].split()
                        if len(parts) == 2:
                            self._push(hist, parts[1], t, "r" + parts[0])
                    # $dumpvars / $end / $comment lines carry no change of their own
        self._hist = hist

    @staticmethod
    def _push(hist: dict, code: str, t: int, value: str) -> None:
        h = hist.get(code)
        if h is None:
            return
        times, values = h
        if times and times[-1] == t:
            values[-1] = value  # the last change in a time step is the value
        elif not values or values[-1] != value:
            times.append(t)
            values.append(value)

    # ---- FST / GHW / fast VCD through pywellen -----------------------------------------

    def _open_wellen(self) -> None:
        import pywellen

        self.format = os.path.splitext(self.path)[1].lstrip(".").lower() or "wave"
        self._w = pywellen.Waveform(self.path)
        ts = str(self._w.timescale) if self._w.timescale is not None else ""
        m = re.match(r"(\d+)\s*([a-z]+)", ts.lower())
        if m and m.group(2) in UNITS:
            self.timescale = (int(m.group(1)), UNITS[m.group(2)])
        for v in self._w.all_vars():
            parts = [norm_name(p) for p in _split_path(v.full_name)]
            path = ".".join(parts)
            width = v.bitwidth or 1
            if str(v.var_type).lower().endswith("parameter"):
                continue
            self.vars[path] = Var(path, width, v, real=bool(v.is_real))
            for n in range(1, len(parts)):
                self.scopes.setdefault(".".join(parts[:n]), set()).add(parts[n])

    def _load_wellen(self, var: Var) -> tuple[list[int], list[str]]:
        times, values = [], []
        for t, val in var.key.tv:
            if isinstance(val, int):
                text = format(val, "b").rjust(var.width, "0")
            elif isinstance(val, float):
                text = "r" + repr(val)
            else:
                text = str(val).lower()
            if times and times[-1] == t:
                values[-1] = text
            elif not values or values[-1] != text:
                times.append(t)
                values.append(text)
            self.end = max(self.end, t)
        return times, values

    # ---- queries -------------------------------------------------------------------

    def history(self, path: str) -> tuple[list[int], list[str]] | None:
        v = self.vars.get(path)
        if v is None:
            return None
        if hasattr(self, "_w"):
            got = self._hist.get(path)
            if got is None:
                got = self._hist[path] = self._load_wellen(v)
            return got
        if not self._hist:
            self._load_vcd()
        return self._hist.get(v.key)

    def at(self, path: str, t: int, *, before: bool = False) -> str | None:
        """The value at time t: after every change at t, or with before, just before t."""
        h = self.history(path)
        if h is None:
            return None
        times, values = h
        n = bisect.bisect_left(times, t) if before else bisect.bisect_right(times, t)
        return values[n - 1] if n else None

    def last_end(self) -> int:
        if not self.end:
            for path in list(self.vars)[:2000]:
                h = self.history(path)
                if h and h[0]:
                    self.end = max(self.end, h[0][-1])
        return self.end

    def unit_text(self) -> str:
        if not self.timescale:
            return "(no timescale)"
        n, p = self.timescale
        return f"{n}{next(k for k, v in UNITS.items() if v == p)}"

    def parse_time(self, text: str) -> int:
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-z]*)\s*", str(text).lower())
        if not m:
            raise QueryError(f"cannot read the time '{text}' (a number, or one with a unit "
                             "such as 40ns)")
        num, unit = float(m.group(1)), m.group(2)
        if not unit:
            return int(num)
        if unit not in UNITS:
            raise QueryError(f"unknown time unit '{unit}' (s ms us ns ps fs)")
        if not self.timescale:
            raise QueryError("the dump has no timescale: give times in its own units")
        n, p = self.timescale
        return round(num * 10 ** (UNITS[unit] - p) / n)


def _split_path(full: str) -> list[str]:
    """Split a dotted path, keeping dots inside escaped names and brackets."""
    out, cur, depth = [], "", 0
    for ch in full:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        if ch == "." and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


# ------------------------------------------------------------------------ binding


class Binding:
    """Which scope of the dump each top of the design is. A scope is found by the names in
    it: the one that holds the most signals and instances of the top's module."""

    def __init__(self, ix: Index, wave: Wave, given: dict[str, str] | None = None):
        self.ix, self.wave = ix, wave
        self.scope: dict[str, str] = {}
        tops = [r[0] for r in ix.q("SELECT path FROM inst WHERE parent IS NULL ORDER BY path")]
        for top in tops:
            if given and top in given:
                if given[top] not in wave.scopes:
                    raise QueryError(f"the dump has no scope {given[top]}")
                self.scope[top] = given[top]
                continue
            names = self._names(top)
            best, score = None, 0
            for scope, inside in wave.scopes.items():
                hit = len(names & inside)
                if hit > score or (hit == score and best and hit and len(scope) < len(best)):
                    best, score = scope, hit
            if best is not None and score >= max(1, min(3, len(names) // 4)):
                self.scope[top] = best
        self._missing: dict[tuple, bool] = {}

    def _names(self, top: str) -> set[str]:
        inst = self.ix.inst_by_path(top)
        if inst is None or inst.body_id is None:
            return set()
        names = {r[0] for r in self.ix.q(
            "SELECT rel FROM sym WHERE body_id=? AND kind IN ('net','var') "
            "AND rel NOT LIKE '%.%'", (inst.body_id,))}
        names |= {r[0].split(".")[0] for r in self.ix.q(
            "SELECT name FROM inst WHERE parent=?", (inst.id,))}
        return names

    def path_of(self, inst_path: str) -> str | None:
        """The dump's scope for an instance path, None when its top is not in the dump."""
        top = inst_path.split(".", 1)[0]
        scope = self.scope.get(top)
        if scope is None:
            return None
        return scope + inst_path[len(top):]

    def node_path(self, node: Node) -> str | None:
        base = self.path_of(node.inst.path)
        return None if base is None else f"{base}.{node.sym.rel}"

    def coverage(self) -> tuple[int, int]:
        """(signals of the design that are in the dump, signals of the design)."""
        have = total = 0
        for _inst_id, path, body_id in self.ix.q("SELECT id, path, body_id FROM inst"):
            base = self.path_of(path)
            for (rel,) in self.ix.q("SELECT rel FROM sym WHERE body_id=? AND kind IN "
                                    "('net','var')", (body_id,)):
                total += 1
                if base is not None and f"{base}.{rel}" in self.wave.vars:
                    have += 1
        return have, total


# ------------------------------------------------------------------------ session


def state_path(ix: Index) -> str:
    from . import db

    return os.path.join(os.path.dirname(os.path.abspath(db.find_db(ix.db_path))), STATE_FILE)


def attach(ix: Index, path: str, scopes: list[str] | None) -> dict:
    given = {}
    for s in scopes or []:
        if "=" not in s:
            raise QueryError(f"--scope takes TOP=SCOPE, e.g. soc_top=tb.dut (got '{s}')")
        a, b = s.split("=", 1)
        given[a] = b
    state = {"file": os.path.abspath(path), "scopes": given}
    with open(state_path(ix), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    return state


class Session:
    """A dump bound to the design, with the values of index signals at a time."""

    def __init__(self, ix: Index, wave_file: str | None = None,
                 scopes: list[str] | None = None):
        self.ix = ix
        given: dict[str, str] = {}
        if wave_file is None:
            wave_file = os.environ.get("SLANG_SCOPE_WAVE")
        if wave_file is None:
            try:
                with open(state_path(ix), encoding="utf-8") as f:
                    state = json.load(f)
                wave_file, given = state["file"], state.get("scopes", {})
            except (OSError, ValueError, KeyError):
                raise QueryError("no waveform: run `slang-scope wave FILE.vcd` first, or "
                                 "give --wave FILE") from None
        for s in scopes or []:
            a, _, b = s.partition("=")
            given[a] = b
        self.wave = Wave(wave_file)
        self.bind = Binding(ix, self.wave, given)
        if not self.bind.scope:
            raise QueryError(f"no scope of {wave_file} looks like the design's tops "
                             f"({ix.meta('tops')}): give --scope TOP=SCOPE")
        from .trace import Tracer

        self.tr = Tracer(ix)
        self._derive_depth = 0
        self._names: dict[int, dict[int, str]] = {}
        self._fsms: dict[int, dict] = {}

    # ---- values --------------------------------------------------------------------

    def raw(self, node: Node, t: int, before: bool = False) -> tuple[Bits | None, str]:
        """Value of a whole signal and where it came from: 'dump', 'derived' (from the
        signals that drive it, because the dump lacks it) or 'missing'."""
        width = node.sym.width or 1
        path = self.bind.node_path(node)
        text = self.wave.at(path, t, before=before) if path else None
        if text is not None:
            if text.startswith("r"):
                return None, "real"
            return Bits.parse(text, width), "dump"
        if path is not None and path not in self.wave.vars:
            got = self._derive(node, t, before)
            if got is not None:
                return got, "derived"
        return None, "missing"

    def value(self, node: Node, t: int, before: bool = False) -> Bits | None:
        whole = make_node(node.inst, node.sym)
        got, _ = self.raw(whole, t, before)
        if got is None or node.lo is None:
            return got
        return got.slice(node.lo, node.hi - node.lo + 1)

    def _derive(self, node: Node, t: int, before: bool) -> Bits | None:
        """A signal that is not in the dump (an unpacked array, say) from what drives each
        of its elements, when each element has one plain driver."""
        if self._derive_depth > 6:
            return None
        width = node.sym.width or 1
        t_info = self.ix.tinfo(node.sym.type_id)
        pieces = [(0, width - 1)]
        if t_info is not None and t_info[0] in ("u", "p"):
            n = abs(t_info[1] - t_info[2]) + 1
            ew = width // n if n else width
            if ew and n > 1:
                pieces = [(k * ew, (k + 1) * ew - 1) for k in range(n)]
        out = Bits.all_x(width)
        found = False
        self._derive_depth += 1
        try:
            for lo, hi in pieces:
                part = make_node(node.inst, node.sym, lo, hi)
                edges = self.tr.drivers(part)
                if len(edges) != 1:
                    continue
                e = edges[0]
                ends = [n_ for r, n_ in e.ends if r == "r"]
                ctrl = [n_ for r, n_ in e.ends if r in ("c", "k")]
                if e.seq or ctrl or len(ends) != 1:
                    continue
                if e.kind not in ("port", "assign", "always_comb", "alias"):
                    continue
                v = self.value(ends[0], t, before)
                if v is None or v.w != hi - lo + 1:
                    continue
                m = ((1 << v.w) - 1) << lo
                out = Bits(width, (out.v & ~m) | (v.v << lo), (out.x & ~m) | (v.x << lo),
                           (out.z & ~m) | (v.z << lo))
                found = True
        finally:
            self._derive_depth -= 1
        return out if found else None

    def ref_value(self, inst: Inst, t: int, before: bool):
        """The callback that exprtree.evaluate wants, for code in one instance."""
        def get(ref):
            sym_id, fkind, fa, fb = ref
            if sym_id is not None:
                node = make_node(inst, self.ix.sym(sym_id))
            else:
                path = self.tr.foreign_path(inst, fkind, fa, fb)
                got = self.ix.resolve_abs(path) if path else None
                if not got or got[1] is None:
                    return None
                node = make_node(got[0], got[1])
            return self.value(node, t, before)
        return get

    # ---- display -------------------------------------------------------------------

    def enum_names(self, sym: Sym) -> dict[int, str]:
        """Names for the values of a signal: its enum type's members, or for a state
        register held in a plain vector, the named constants its transitions use."""
        key = sym.id
        if key in self._names:
            return self._names[key]
        out: dict[int, str] = {}
        if sym.type:
            for name, value in self.ix.q("SELECT name, min(value) FROM sym WHERE kind='enum' "
                                         "AND type=? GROUP BY name", (sym.type,)):
                v = literal(value)
                if v is not None:
                    out.setdefault(v, name)
        if not out:
            out = {v: n for n, v in self.state_constants(sym).items()}
        self._names[key] = out
        return out

    def state_constants(self, sym: Sym) -> dict[str, int]:
        """name -> value of the states of a state machine whose register is sym (found by
        `fsm`), when they are parameters or localparams rather than enum members."""
        from . import checks

        if sym.body_id not in self._fsms:
            self._fsms[sym.body_id] = {m.reg.id: m for m in checks.fsms(self.ix, sym.body_id)}
        m = self._fsms[sym.body_id].get(sym.id)
        if m is None:
            return {}
        names = {n for n, _ in m.states}
        for t in m.transitions:
            names.add(t.dst)
            names.update(x.strip() for x in t.src.replace("(default)", "").split(","))
        if m.reset:
            names.add(m.reset.split()[0])
        out = {}
        for name in names:
            row = self.ix.one("SELECT value FROM sym WHERE body_id=? AND name=? AND kind IN "
                              "('param','localparam','enum')", (sym.body_id, name))
            v = literal(row[0]) if row else None
            if v is not None:
                out[name] = v
        return out

    def show(self, node: Node, b: Bits | None) -> str:
        if b is None:
            return "?"
        names = self.enum_names(node.sym) if node.lo is None else {}
        text = fmt_bits(b)
        if names and b.known and b.v in names:
            return f"{names[b.v]} ({text})"
        return text


def literal(text: str | None) -> int | None:
    """The value of a literal as the index stores it: 2'b10, 8'h3c, 5, 'd7."""
    if text is None:
        return None
    m = re.fullmatch(r"\s*(?:\d+)?'s?([bodh])([0-9a-fA-F_]+)\s*", text)
    if m:
        return int(m.group(2).replace("_", ""), {"b": 2, "o": 8, "d": 10, "h": 16}[m.group(1)])
    try:
        return int(text)
    except ValueError:
        return None


def fmt_bits(b: Bits) -> str:
    if b.w == 1:
        return str(b)
    if b.known:
        return f"{b.w}'h{b.v:x}"
    digits = []
    s = str(b).rjust((b.w + 3) // 4 * 4, "0")
    for i in range(0, len(s), 4):
        nib = s[i:i + 4]
        if set(nib) <= {"0", "1"}:
            digits.append(format(int(nib, 2), "x"))
        elif set(nib) == {"z"}:
            digits.append("z")
        elif set(nib) <= {"x", "z"} and "x" in nib and len(set(nib)) == 1:
            digits.append("x")
        else:
            return f"{b.w}'b{b}"
    return f"{b.w}'h{''.join(digits)}"
