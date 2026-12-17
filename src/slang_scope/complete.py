"""Shell completion: `slang-scope completion bash|zsh` prints a script that asks
`slang-scope __complete` for the candidates, which come from the index: commands, options,
instance paths one level at a time, signals of an instance, modules, files of the build."""

from __future__ import annotations

import os
import sys

BASH = r"""# slang-scope completion for bash: eval "$(slang-scope completion bash)"
_slang_scope() {
    local line="${COMP_LINE:0:$COMP_POINT}"
    local -a words
    read -ra words <<< "$line"
    [[ "$line" == *" " ]] && words+=("")
    local IFS=$'\n'
    COMPREPLY=($(slang-scope __complete "${words[@]:1}" 2>/dev/null))
    # bash splits words at : and =, so pkg::x and file.sv:12 need the part before trimmed
    local cur="${words[-1]}" pre
    if [[ "$cur" == *[:=]* && "$COMP_WORDBREAKS" == *:* ]]; then
        pre="${cur%"${cur##*[:=]}"}"
        COMPREPLY=("${COMPREPLY[@]#"$pre"}")
    fi
}
complete -o nospace -o default -F _slang_scope slang-scope
"""

ZSH = r"""# slang-scope completion for zsh: eval "$(slang-scope completion zsh)"
_slang_scope() {
    local -a got
    got=("${(@f)$(slang-scope __complete "${(@)words[2,CURRENT]}" 2>/dev/null)}")
    local c
    for c in $got; do
        if [[ "$c" == *" " ]]; then
            compadd -Q -- "${c% }"
        else
            compadd -Q -S '' -- "$c"
        fi
    done
}
compdef _slang_scope slang-scope
"""

# commands whose first free argument is a signal or instance name, and what fits there
NAMES = {"def", "refs", "insts", "tree", "binds", "show", "outline", "drivers", "loads",
         "fanin", "fanout", "path", "asserts", "regs", "cdc", "check", "fsm", "whynot",
         "names", "graph", "macros", "includes", "diff"}
FILES = {"at", "whynot", "show", "outline", "includes"}


def script(args: list[str]) -> int:
    shell = args[0] if args else os.path.basename(os.environ.get("SHELL", "bash"))
    if shell not in ("bash", "zsh"):
        print("usage: slang-scope completion bash|zsh", file=sys.stderr)
        return 2
    print(BASH if shell == "bash" else ZSH, end="")
    return 0


def candidates(words: list[str]) -> int:
    """words: the command line after `slang-scope`, the last one being completed. Prints
    one candidate per line; a candidate that is complete ends with a space."""
    from . import cli

    if not words:
        words = [""]
    cur = words[-1]
    p = cli.parser()
    sub = next(a for a in p._actions if a.dest == "cmd")
    commands = sorted(sub.choices)
    got: list[str] = []
    if len(words) == 1:
        got = [c + " " for c in commands if c.startswith(cur) and not c.startswith("_")]
    else:
        cmd = words[0]
        sp = sub.choices.get(cmd)
        if cur.startswith("-") and sp is not None:
            got = sorted({o + " " for a in sp._actions for o in a.option_strings
                          if o.startswith(cur)})
        elif cmd in NAMES | FILES:
            got = names(cmd, cur, words)
    for g in got[:300]:
        print(g)
    return 0


def names(cmd: str, cur: str, words: list[str]) -> list[str]:
    from .core import Index

    db = None
    if "--db" in words[:-1]:
        n = words.index("--db")
        db = words[n + 1] if n + 1 < len(words) - 1 else None
    try:
        ix = Index(db)
    except Exception:
        return []
    out: list[str] = []
    if cmd in FILES and ("/" in cur or "." in cur.rsplit("/", 1)[-1][-3:] or cmd == "at"):
        for fid, _path in ix.q("SELECT id, path FROM file ORDER BY path"):
            shown = ix.file(fid)
            if shown.startswith(cur) and shown != "?":
                out.append(shown + ":")
        if out or cmd == "at":
            return out
    if "." in cur:
        parent, part = cur.rsplit(".", 1)
        inst = ix.inst_by_path(parent)
        if inst is not None:
            for path, n_kids in ix.q(
                    "SELECT i.path, (SELECT count(*) FROM inst k WHERE k.parent=i.id) FROM inst i "
                    "WHERE i.parent=? ORDER BY i.path", (inst.id,)):
                name = path[len(parent) + 1:]
                if name.startswith(part):
                    out.append(path + ("" if n_kids else " "))
                    if n_kids:
                        out.append(path + ".")
            if inst.body_id is not None:
                for (rel,) in ix.q("SELECT DISTINCT rel FROM sym WHERE body_id=? AND kind IN "
                                   "('net','var') AND rel NOT LIKE '%.%' ORDER BY rel",
                                   (inst.body_id,)):
                    if rel.startswith(part):
                        out.append(f"{parent}.{rel} ")
        return out
    for (path,) in ix.q("SELECT path FROM inst WHERE parent IS NULL ORDER BY path"):
        if path.startswith(cur):
            out += [path + " ", path + "."]
    for (name,) in ix.q("SELECT DISTINCT name FROM def ORDER BY name"):
        if name.startswith(cur) and name + " " not in out:
            out.append(name + " ")
    return out
