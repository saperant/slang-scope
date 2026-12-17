"""Answers from a waveform: `value` (a signal over time), `why` (which assignment gave a
signal its value at a time, under which conditions, from which inputs) and the coverage of
state machines (`fsm --wave`)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .core import Index, Inst, Node, QueryError, make_node
from .exprtree import Bits, case_item, evaluate
from .wave import Session, fmt_bits

EVENT = re.compile(r"(posedge|negedge|edge)?\s*([A-Za-z_][\w$.]*(?:\[[^\]]*\])?)")


# ------------------------------------------------------------------------- helpers


def signals_in(tree, out=None) -> list[dict]:
    """The signal nodes of an expression tree, in order, each once."""
    if out is None:
        out = []
    if isinstance(tree, dict):
        if tree.get("op") == "signal":
            if all(o.get("name") != tree.get("name") for o in out):
                out.append(tree)
        for v in tree.values():
            if isinstance(v, (dict, list)):
                signals_in(v, out)
    elif isinstance(tree, list):
        for v in tree:
            signals_in(v, out)
    return out


@dataclass
class Level:
    kind: str
    text: str
    ok: bool | None  # holds, does not hold, unknown
    values: list[str] = field(default_factory=list)


@dataclass
class Verdict:
    flow_id: int
    file_id: int
    line: int
    active: bool | None
    levels: list[Level]


class Explainer:
    def __init__(self, ix: Index, s: Session):
        self.ix, self.s = ix, s

    # ---- events of a clocked process -------------------------------------------------

    def events(self, edge) -> list[tuple[str, Node]]:
        """(edge kind, signal) of the event control of the process an edge is in."""
        ks = [n for r, n in edge.ends if r == "k"]
        out = []
        for m in EVENT.finditer(edge.clock or ""):
            kind, name = m.group(1) or "edge", m.group(2)
            if name in ("or", "iff"):
                continue
            base = name.split("[")[0].split(".")[-1]
            hit = next((n for n in ks if n.sym.name == base or n.sym.rel == name), None)
            if hit is not None:
                out.append((kind, hit))
        return out

    def last_event(self, edge, t: int) -> tuple[int, str] | None:
        """The last time at or before t when the event control fired, and which event."""
        best = None
        for kind, node in self.events(edge):
            path = self.s.bind.node_path(make_node(node.inst, node.sym))
            h = self.s.wave.history(path) if path else None
            if h is None:
                continue
            times, values = h
            lo_bit = (node.lo or 0)
            prev = None
            for tm, val in zip(times, values, strict=False):
                if tm > t:
                    break
                bit = Bits.parse(val, node.sym.width or 1).slice(lo_bit, 1)
                b = str(bit)
                fired = (kind == "posedge" and b == "1" and prev != "1") or \
                    (kind == "negedge" and b == "0" and prev != "0") or \
                    (kind == "edge" and prev is not None and b != prev)
                if fired and prev is not None and (best is None or tm >= best[0]):
                    best = (tm, f"{kind} {node.sym.name}")
                prev = b
        return best

    def last_change(self, node: Node, t: int) -> int | None:
        path = self.s.bind.node_path(make_node(node.inst, node.sym))
        h = self.s.wave.history(path) if path else None
        if not h:
            return None
        times, values = h
        width = node.sym.width or 1
        mine = None
        prev = None
        for tm, val in zip(times, values, strict=False):
            if tm > t:
                break
            b = Bits.parse(val, width)
            if node.lo is not None:
                b = b.slice(node.lo, node.hi - node.lo + 1)
            if prev is None or b != prev:
                mine = tm
            prev = b
        return mine

    # ---- conditions --------------------------------------------------------------------

    def verdict(self, inst: Inst, flow_id: int, t: int, before: bool,
                event_syms: set[int]) -> Verdict:
        ix = self.ix
        fid, line, ctx_id = ix.one("SELECT file_id, line, ctx_id FROM flow WHERE id=?",
                                   (flow_id,))
        chain = []
        c = ctx_id
        while c is not None:
            row = ix.one("SELECT id, parent, kind, text, expr FROM ctx WHERE id=?", (c,))
            chain.append(row)
            c = row[1]
        chain.reverse()
        base = self.s.ref_value(inst, t, before)
        after = self.s.ref_value(inst, t, False)

        def get(ref):
            if ref[0] is not None and ref[0] in event_syms:
                return after(ref)
            return base(ref)

        levels: list[Level] = []
        active: bool | None = True
        for n, (_cid, parent, kind, text, expr) in enumerate(chain):
            tree = json.loads(expr) if expr else None
            nxt = chain[n + 1][2] if n + 1 < len(chain) else None
            if kind == "if":
                want = 0 if nxt == "else" else 1
                got = evaluate(tree, get).truth() if tree else None
                ok = None if got is None else got == want
                shown = ("if not " if want == 0 else "if ") + f"({text})"
                levels.append(Level("if", shown, ok, self.values(tree, get)))
            elif kind in ("item", "arm", "default", "arm_default"):
                prow = ix.one("SELECT text, expr FROM ctx WHERE id=?", (parent,))
                ptree = json.loads(prow[1]) if prow and prow[1] else None
                want = -1 if kind.endswith("default") else (tree or {}).get("item")
                got = case_item(ptree, get) if ptree else None
                ok = None if got is None or want is None else got == want
                what = "default" if want == -1 else (text or f"item {want}")
                levels.append(Level("case", f"case ({prow[0] if prow else '?'}) is {what}",
                                    ok, self.values(ptree.get("sel") if ptree else None,
                                                    get)))
            elif kind == "loop":
                levels.append(Level("loop", f"loop ({text})", None))
            else:
                continue
            if levels[-1].ok is False:
                active = False
                break
            if levels[-1].ok is None and kind != "loop":
                active = None
        return Verdict(flow_id, fid, line, active, levels)

    def values(self, tree, get) -> list[str]:
        out = []
        for sig in signals_in(tree)[:6]:
            b = evaluate(sig, get)
            text = fmt_bits(b)
            ref = sig.get("ref") or [None]
            if ref[0] is not None and sig.get("lo") is None and b.known:
                names = self.s.enum_names(self.ix.sym(ref[0]))
                if b.v in names:
                    text = f"{names[b.v]} ({text})"
            out.append(f"{sig.get('name', '?')} = {text}")
        return out

    # ---- the answer ----------------------------------------------------------------------

    def why(self, out, node: Node, t: int, depth: int, level: int = 0,
            seen: set | None = None, before: bool = False, label: str = "") -> None:
        ix, s = self.ix, self.s
        seen = set() if seen is None else seen
        pad = "    " * level
        b = s.value(node, t, before)
        _raw, source = s.raw(make_node(node.inst, node.sym), t, before)
        when = f"just before {t}" if before else f"at {t}"
        head = f"{pad}{label}{ix.label(node)} = {s.show(node, b)} {when}"
        if source == "derived":
            head += "  (not in the dump: from what drives it)"
        elif source == "missing":
            head += "  (not in the dump)"
        key = (node.key, t, before)
        if key in seen:
            out.row(head + "  [shown above]", signal=ix.label(node), time=t, value=None)
            return
        seen.add(key)
        edges = s.tr.drivers(node, clocks=True)
        out.row(head, signal=ix.label(node), time=t, before=before,
                value=str(b) if b is not None else None, shown=s.show(node, b),
                source=source, depth=level)
        if not edges:
            top = node.inst.parent is None and node.sym.dir == "in"
            out.row(f"{pad}    " + ("(a primary input: set by the testbench)" if top
                                     else "(nothing in the index drives it)"),
                    note="input" if top else "undriven", depth=level)
            return
        flows: dict[int, list] = {}
        for e in edges:
            if e.flow_id is None:
                ends = [n for r, n in e.ends if r == "r"]
                where = ix.at(e.file_id, e.line)
                if e.kind == "blackbox":
                    out.row(f"{pad}    {where}: from a black box ({e.detail})", depth=level)
                    continue
                for n in ends[:2]:
                    out.row(f"{pad}    {where}: through port {e.detail}".rstrip(),
                            kind="port", file=ix.file(e.file_id), line=e.line, depth=level)
                    if level < depth:
                        self.why(out, n, t, depth, level + 1, seen, before)
                continue
            proc = ix.one("SELECT proc_id FROM flow WHERE id=?", (e.flow_id,))[0]
            flows.setdefault(proc, []).append(e)
        for group in flows.values():
            e0 = group[0]
            when_t, why_t, use_before = t, "", before
            event_syms: set[int] = set()
            if e0.seq:
                tc = self.last_change(node, t)
                ev = self.last_event(e0, t if tc is None else tc)
                if ev is None:
                    out.row(f"{pad}    {ix.at(e0.file_id, e0.line)}: {e0.kind} "
                            f"@({e0.clock}): no clock event in the dump up to {t}",
                            depth=level)
                    continue
                when_t, use_before = ev[0], True
                event_syms = {n.sym.id for _k, n in self.events(e0)}
                why_t = f", set by the {ev[1]} at {ev[0]}" + (
                    f" (last change at {tc})" if tc is not None and tc != ev[0] else "")
            verdicts = sorted(((self.verdict(e.ctx or node.inst, e.flow_id, when_t, use_before,
                                             event_syms), e) for e in group),
                              key=lambda ve: (ve[0].line, ve[0].flow_id))
            taken = [v for v in verdicts if v[0].active]
            unsure = [v for v in verdicts if v[0].active is None]
            if not taken and not unsure:
                text = (f"{pad}    {e0.kind}" + (f" @({e0.clock})" if e0.clock else "")
                        + f": no assignment of it ran{why_t or ' at ' + str(t)}")
                if e0.seq:
                    text += ": the register kept its value"
                out.row(text, depth=level)
                if self.args_all:
                    for v, e in verdicts:
                        self.show_verdict(out, v, e, pad, taken=False)
                continue
            v, e = (taken or unsure)[-1]
            out.row(f"{pad}    {e.kind}" + (f" @({e.clock})" if e.clock else "") + why_t,
                    kind="process", depth=level)
            self.show_verdict(out, v, e, pad, taken=bool(taken))
            if self.args_all:
                for other, oe in verdicts:
                    if other is not v:
                        self.show_verdict(out, other, oe, pad, taken=False)
            if level >= depth:
                continue
            for r, n in e.ends:
                if r == "r":
                    self.why(out, n, when_t, depth, level + 1, seen, use_before)

    args_all = False

    def show_verdict(self, out, v: Verdict, e, pad: str, taken: bool) -> None:
        ix = self.ix
        mark = "" if taken else {False: "  [not taken]", None: "  [unknown]",
                                 True: "  [ran, but a later assignment wins]"}[v.active]
        out.row(f"{pad}    {ix.at(v.file_id, v.line)}: {ix.src(v.file_id, v.line, 90)}{mark}",
                kind="assignment", file=ix.file(v.file_id), line=v.line, taken=taken,
                active=v.active, conditions=[
                    {"if": lv.text, "holds": lv.ok, "values": lv.values} for lv in v.levels])
        for lv in v.levels:
            state = {True: "yes", False: "no", None: "unknown"}[lv.ok]
            vals = f"  ({', '.join(lv.values)})" if lv.values else ""
            out.row(f"{pad}        {lv.text}: {state}{vals}", kind="condition")


# ------------------------------------------------------------------------- commands


def open_session(ix: Index, wave_file: str | None, scopes: list[str] | None) -> Session:
    return Session(ix, wave_file, scopes)


def wave_cmd(ix: Index, out, path: str | None, scopes: list[str] | None) -> None:
    from . import wave

    s = Session(ix, None if path is None else path, scopes)
    if path:
        wave.attach(ix, path, scopes)
    w = s.wave
    have, total = s.bind.coverage()
    out.head(f"waveform {w.path} ({w.format}, timescale {w.unit_text()}, "
             f"{len(w.vars)} variables, ends at {w.last_end()})")
    for top, scope in s.bind.scope.items():
        out.row(f"  {top} is {scope}", top=top, scope=scope)
    missing = [r[0] for r in ix.q("SELECT path FROM inst WHERE parent IS NULL")
               if r[0] not in s.bind.scope]
    for top in missing:
        out.row(f"  {top}: no scope found (give --scope {top}=SCOPE)", top=top, scope=None)
    out.extra.update(file=w.path, format=w.format, timescale=w.unit_text(), end=w.end,
                     signals_in_dump=have, signals=total)
    out.note(f"{have} of the design's {total} signals are in the dump; the others are "
             "derived from what drives them where that is a plain connection")
    if path:
        out.note("value, why and fsm --cover use this waveform from now on")


def times_of(s: Session, at: str | None) -> int:
    if at is None:
        return s.wave.last_end()
    return s.wave.parse_time(at)


def wanted(s: Session, node: Node, text: str):
    """The value `--eq` names: a state or enum name, a number (12, 0x1f, 8'h1f) or bits."""
    from .wave import literal

    names = {n: v for v, n in s.enum_names(node.sym).items()} if node.lo is None else {}
    if text in names:
        return names[text]
    t = text.strip().lower()
    if t.startswith("0x"):
        return int(t[2:], 16)
    v = literal(t)
    if v is not None:
        return v
    if set(t) <= set("01xz?") and t:
        return t
    raise QueryError(f"cannot read the value '{text}'"
                     + (f" (names: {', '.join(sorted(names))})" if names else
                        " (a number such as 12, 0x1f or 8'h1f, or bits)"))


def value_cmd(ix: Index, out, spec: str, at: str | None, start: str | None,
              stop: str | None, wave_file: str | None, scopes: list[str] | None,
              eq: str | None = None) -> None:
    s = Session(ix, wave_file, scopes)
    nodes, _ = ix.find_signals(spec)
    if not nodes:
        raise ix.not_found(f"no signal matches '{spec}'", spec)
    exact = ix.inst_by_path(spec.split("[")[0].rsplit(".", 1)[0]) is not None
    if not exact:
        node, note = ix.one_signal(spec)
        nodes = [node]
        if note:
            out.note(note)
    node = nodes[0]
    if at is not None:
        t = s.wave.parse_time(at)
        b = s.value(node, t)
        _r, source = s.raw(make_node(node.inst, node.sym), t)
        out.row(f"{ix.label(node)} = {s.show(node, b)} at {t}"
                + ("  (derived from its drivers)" if source == "derived" else "")
                + ("  (not in the dump)" if source == "missing" else ""),
                signal=ix.label(node), time=t, value=None if b is None else str(b),
                shown=s.show(node, b), source=source)
        return
    lo = s.wave.parse_time(start) if start else None
    hi = s.wave.parse_time(stop) if stop else None
    path = s.bind.node_path(make_node(node.inst, node.sym))
    h = s.wave.history(path) if path else None
    if h is None:
        raise QueryError(f"{ix.label(node)} is not in the dump (scope {path}); "
                         "`value --at T` derives it from its drivers")
    out.head(f"{ix.label(node)}  ({path} in {s.wave.path})")
    if eq is not None:
        target = wanted(s, node, eq)
        width = (node.hi - node.lo + 1) if node.lo is not None else (node.sym.width or 1)
        want = Bits.parse(target, width) if isinstance(target, str) else Bits(width, target)
        since = None
        count = 0

        def emit(a, b):
            nonlocal count
            if (lo is not None and b is not None and b <= lo) or (hi is not None and a > hi):
                return
            count += 1
            out.row(f"  {a:>10} .. {'' if b is None else b}"
                    + ("  (to the end)" if b is None else f"  ({b - a})"),
                    start=a, end=b)

        for tm, val in zip(*h, strict=False):
            b = Bits.parse(val, node.sym.width or 1)
            if node.lo is not None:
                b = b.slice(node.lo, width)
            if b == want and since is None:
                since = tm
            elif b != want and since is not None:
                emit(since, tm)
                since = None
        if since is not None:
            emit(since, None)
        out.note(f"{ix.label(node)} == {eq} ({fmt_bits(want)}): {count} interval"
                 f"{'s' if count != 1 else ''}")
        return
    prev = None
    pending = None  # the value in effect when the window opens
    for tm, val in zip(*h, strict=False):
        b = Bits.parse(val, node.sym.width or 1)
        if node.lo is not None:
            b = b.slice(node.lo, node.hi - node.lo + 1)
        if prev is not None and b == prev:
            continue
        prev = b
        if lo is not None and tm < lo:
            pending = (tm, b)
            continue
        if hi is not None and tm > hi:
            break
        if pending is not None and tm > lo:
            out.row(f"  {pending[0]:>10}  {s.show(node, pending[1])}  (in effect at {lo})",
                    time=pending[0], value=str(pending[1]), shown=s.show(node, pending[1]))
        pending = None
        out.row(f"  {tm:>10}  {s.show(node, b)}", time=tm, value=str(b), shown=s.show(node, b))
    if pending is not None:
        out.row(f"  {pending[0]:>10}  {s.show(node, pending[1])}  (in effect at {lo})",
                time=pending[0], value=str(pending[1]), shown=s.show(node, pending[1]))


def why_cmd(ix: Index, out, spec: str, at: str | None, depth: int, show_all: bool,
            wave_file: str | None, scopes: list[str] | None) -> None:
    s = Session(ix, wave_file, scopes)
    node, note = ix.one_signal(spec)
    t = times_of(s, at)
    ex = Explainer(ix, s)
    ex.args_all = show_all
    ex.why(out, node, t, depth)
    out.note("legend: each signal with its value, then the assignment that gave it that "
             "value and the conditions it ran under; a register's inputs are shown as they "
             "were just before the clock edge that set it")
    if note:
        out.note(note)


def fsm_coverage(ix: Index, out, root: str | None, wave_file: str | None,
                 scopes: list[str] | None) -> None:
    """Which states and transitions of each state machine the run went through."""
    from . import checks
    from .wave import literal

    s = Session(ix, wave_file, scopes)
    insts, note = checks.scope_insts(ix, root, every_match=True)
    by_body: dict[int, list[Inst]] = {}
    for i in insts:
        if i.body_id is not None:
            by_body.setdefault(i.body_id, []).append(i)
    for body_id, members in by_body.items():
        for m in checks.fsms(ix, body_id):
            names = {literal(v): n for n, v in m.states if literal(v) is not None}
            consts = {} if names else s.state_constants(m.reg)
            if consts:
                names = {v: n for n, v in consts.items()}
            for inst in members:
                node = make_node(inst, m.reg)
                path = s.bind.node_path(node)
                h = s.wave.history(path) if path else None
                if h is None:
                    out.row(f"{inst.path}.{m.reg.rel}: not in the dump",
                            signal=f"{inst.path}.{m.reg.rel}", in_dump=False)
                    continue
                visits: dict[str, list[int]] = {}
                seen_tr: dict[tuple[str, str], list[int]] = {}
                prev, prev_known = None, False
                for tm, val in zip(*h, strict=False):
                    b = Bits.parse(val, m.reg.width or 1)
                    name = names.get(b.v, fmt_bits(b)) if b.known else fmt_bits(b)
                    if name == prev:
                        continue
                    visits.setdefault(name, []).append(tm)
                    if prev is not None and prev_known and b.known:
                        seen_tr.setdefault((prev, name), []).append(tm)
                    prev, prev_known = name, b.known
                states = [n for n, _ in m.states] or [
                    n for n, _v in sorted(consts.items(), key=lambda kv: kv[1])] or sorted(visits)
                hit = [n for n in states if n in visits]
                explicit = {x.strip() for tr in m.transitions if tr.src not in ("*", "default")
                            for x in tr.src.replace("(default)", "").split(",")}
                listed = set()
                for tr in m.transitions:
                    if tr.src == "*":
                        srcs = states
                    elif tr.src == "default":
                        srcs = [n for n in states if n not in explicit]
                    else:
                        srcs = [x.strip() for x in tr.src.replace("(default)", "").split(",")]
                    for src in srcs:
                        if src and src != tr.dst:
                            listed.add((src, tr.dst))
                taken = [p for p in listed if p in seen_tr]
                head = (f"{ix.at(m.reg.file_id, m.reg.line)}: {inst.path}.{m.reg.rel}  "
                        f"{len(hit)}/{len(states)} states, {len(taken)}/{len(listed)} "
                        "transitions")
                lines = [head]
                wid = max([12] + [len(n) + 1 for n in states])
                for n in states:
                    if n in visits:
                        lines.append(f"    {n:{wid}} entered x{len(visits[n])}, first at "
                                     f"{visits[n][0]}")
                    else:
                        lines.append(f"    {n:{wid}} never entered")
                for a, b2 in sorted(listed - set(seen_tr)):
                    lines.append(f"    never taken: {a} -> {b2}")
                odd = sorted(p for p in seen_tr if p not in listed)
                for a, b2 in odd:
                    lines.append(f"    seen but not written as a transition: {a} -> {b2} "
                                 f"at {seen_tr[(a, b2)][0]}")
                out.row("\n".join(lines), signal=f"{inst.path}.{m.reg.rel}", in_dump=True,
                        states={n: len(visits.get(n, [])) for n in states},
                        transitions=[{"from": a, "to": b2, "count": len(seen_tr.get((a, b2),
                                                                                     []))}
                                     for a, b2 in sorted(listed | set(seen_tr))],
                        never_entered=[n for n in states if n not in visits],
                        never_taken=[f"{a} -> {b2}" for a, b2 in sorted(listed - set(seen_tr))])
    if not out.n_rows:
        out.note("(no state machine found here)")
    if note:
        out.note(note)
