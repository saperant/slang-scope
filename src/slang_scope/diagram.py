"""Graphviz DOT and Mermaid text for `tree` and `fsm`, for a picture in a review or a
document. Made from the records the text output is made from."""

from __future__ import annotations

import re


def _q(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _mid(n: int) -> str:
    return f"n{n}"


def _mtext(text: str) -> str:
    """Text inside a Mermaid label: quotes and the characters Mermaid reads are escaped."""
    return '"' + re.sub(r'["<>]', lambda m: f"#{ord(m.group(0))};", text) + '"'


def tree(rows: list[dict], fmt: str) -> str:
    """rows: label, module, depth, count, params, bind, black_box, below; in tree order."""
    nodes, edges, stack = [], [], []
    for n, r in enumerate(rows):
        while stack and stack[-1][1] >= r["depth"]:
            stack.pop()
        if stack:
            edges.append((stack[-1][0], n))
        stack.append((n, r["depth"]))
        text = [r["label"], r["module"]]
        if r.get("count", 1) > 1:
            text[1] += f" x{r['count']}"
        if r.get("params"):
            text.append(r["params"])
        if r.get("bind"):
            text.append("(bind)")
        if r.get("black_box"):
            text.append("(black box)")
        if r.get("cut"):
            text.append(f"+{r['below']} below")
        nodes.append((text, r.get("bind"), r.get("black_box")))
    if fmt == "dot":
        lines = ["digraph tree {", "  rankdir=LR;", "  node [shape=box, fontname=monospace];"]
        for n, (text, bind, bb) in enumerate(nodes):
            style = ", style=dashed" if bind or bb else ""
            label = '"' + "\\n".join(_q(t)[1:-1] for t in text) + '"'
            lines.append(f"  {_mid(n)} [label={label}{style}];")
        lines += [f"  {_mid(a)} -> {_mid(b)};" for a, b in edges]
        return "\n".join(lines + ["}"])
    lines = ["flowchart LR"]
    for n, (text, _bind, _bb) in enumerate(nodes):
        lines.append(f"  {_mid(n)}[{_mtext('<br/>'.join(text)).replace('#60;br/#62;', '<br/>')}]")
    lines += [f"  {_mid(a)} --> {_mid(b)}" for a, b in edges]
    return "\n".join(lines)


def fsm(machines: list[dict], fmt: str) -> str:
    """machines: the records of `fsm --json`."""
    if fmt == "dot":
        lines = ["digraph fsm {", "  node [shape=ellipse, fontname=monospace];",
                 "  edge [fontname=monospace, fontsize=10];"]
        for m_n, m in enumerate(machines):
            lines.append(f"  subgraph cluster_{m_n} {{")
            lines.append(f"    label={_q(m['signal'])};")
            names = {}
            for s in m["states"] or sorted({t["from"] for t in m["transitions"]}
                                           | {t["to"] for t in m["transitions"]}):
                names[s] = f"m{m_n}_{len(names)}"
                shape = ", peripheries=2" if s == _reset(m) else ""
                lines.append(f"    {names[s]} [label={_q(s)}{shape}];")
            for t in m["transitions"]:
                for src in _sources(t["from"], m):
                    a = names.setdefault(src, f"m{m_n}_{len(names)}")
                    b = names.setdefault(t["to"], f"m{m_n}_{len(names)}")
                    label = f" [label={_q(t['if'])}]" if t.get("if") else ""
                    lines.append(f"    {a} -> {b}{label};")
            lines.append("  }")
        return "\n".join(lines + ["}"])
    out = []
    for m in machines:
        lines = ["stateDiagram-v2", f"  %% {m['signal']}"]
        if _reset(m):
            lines.append(f"  [*] --> {_mstate(_reset(m))}")
        for t in m["transitions"]:
            for src in _sources(t["from"], m):
                label = f" : {t['if']}" if t.get("if") else ""
                lines.append(f"  {_mstate(src)} --> {_mstate(t['to'])}{label}")
        out.append("\n".join(lines))
    return "\n\n".join(out)


def _reset(m: dict) -> str | None:
    """The reset state's name: `reset` may carry a note, as in `Idle (if !rst_ni)`."""
    got = re.match(r"[\w:$]+", m.get("reset") or "")
    return got.group(0) if got else None


def _sources(text: str, m: dict) -> list[str]:
    """The states a transition leaves from: `*` is every state, `A (default)` is A, and
    `A, B` is both."""
    text = text.replace("(default)", "").strip()
    if text == "*":
        return list(m["states"]) or ["*"]
    if text == "default" and m["states"]:
        named = {x.strip() for t in m["transitions"] if t["from"] not in ("*", "default")
                 for x in t["from"].replace("(default)", "").split(",")}
        return [s for s in m["states"] if s not in named] or ["default"]
    return [s.strip() for s in text.split(",") if s.strip()] or [text]


def _mstate(name: str) -> str:
    return re.sub(r"\W", "_", name)
