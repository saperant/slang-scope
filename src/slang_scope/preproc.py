"""Preprocessor facts: macro definitions, macro uses and the include graph.

Macros are found with a lexical scan of the source files. slang keeps directives as trivia
attached to tokens, which is expensive to walk from Python, and a macro inside a disabled
`ifdef branch is still worth finding.
"""

from __future__ import annotations

import re

DIRECTIVES = {
    "define", "undef", "undefineall", "ifdef", "ifndef", "elsif", "else", "endif", "include",
    "timescale", "default_nettype", "resetall", "celldefine", "endcelldefine", "pragma", "line",
    "begin_keywords", "end_keywords", "unconnected_drive", "nounconnected_drive",
    "default_decay_time", "default_trireg_strength", "delay_mode_distributed",
    "delay_mode_path", "delay_mode_unit", "delay_mode_zero", "protect", "endprotect",
    "protected", "endprotected", "__FILE__", "__LINE__",
}

COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"", re.S)
DEFINE = re.compile(r"`define[ \t]+([A-Za-z_]\w*)(\([^)\n]*\))?[ \t]*((?:[^\n\\]|\\.|\\\n)*)")
USE = re.compile(r"`([A-Za-z_]\w*)")
COND = re.compile(r"`(?:ifdef|ifndef|elsif)[ \t]+([A-Za-z_]\w*)")


def blank(match: re.Match) -> str:
    """Replace a comment with spaces, keeping newlines so that line numbers survive."""
    text = match.group(0)
    if text.startswith('"'):
        return text
    return re.sub(r"[^\n]", " ", text)


def scan(text: str):
    """Yield ('define', name, line, params, body) and ('use', name, line)."""
    text = COMMENT.sub(blank, text)
    starts = [0]
    for m in re.finditer(r"\n", text):
        starts.append(m.end())

    def line_of(pos: int) -> int:
        lo, hi = 0, len(starts)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if starts[mid] <= pos:
                lo = mid
            else:
                hi = mid
        return lo + 1

    for m in DEFINE.finditer(text):
        body = " ".join(m.group(3).replace("\\\n", " ").split())
        yield ("define", m.group(1), line_of(m.start()), m.group(2), body[:300])
    for m in COND.finditer(text):
        yield ("use", m.group(1), line_of(m.start()))
    for m in USE.finditer(text):
        if m.group(1) not in DIRECTIVES:
            yield ("use", m.group(1), line_of(m.start()))


def index(ix, drv) -> None:
    con = ix.con
    macros, uses = [], []
    for path, fid in list(ix.files.items()):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        if "`" not in text:
            continue
        for item in scan(text):
            if item[0] == "define":
                macros.append((item[1], fid, item[2], item[3], item[4]))
            else:
                uses.append((item[1], fid, item[2]))
    con.executemany("INSERT INTO macro VALUES (?,?,?,?,?)", macros)
    con.executemany("INSERT INTO macro_use VALUES (?,?,?)", uses)
    includes = []
    for tree in drv.syntaxTrees:
        try:
            for inc in tree.getIncludeDirectives():
                fid, line, _ = ix.loc(inc.syntax.sourceRange.start)
                if fid is None:
                    fid, line, _ = ix.loc(inc.syntax.fileName.location)
                target = str(inc.path)
                includes.append((fid, line, target))
        except Exception as ex:
            ix.warn(f"include directives: {ex!r}")
    con.executemany("INSERT INTO include VALUES (?,?,?)", includes)
