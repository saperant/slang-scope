"""The guides must not drift from the tool: every command and option they name exists."""

import re
from pathlib import Path

import pytest

from slang_scope import cli

ROOT = Path(__file__).parent.parent
DOCS = [ROOT / "README.md", ROOT / "skills" / "slang-scope" / "SKILL.md"]


def commands() -> dict[str, str]:
    """Subcommand -> its --help text."""
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit):
        cli.run(["--help"])
    names = re.findall(r"^    ([a-z]+) ", out.getvalue(), re.M)
    helps = {}
    for name in names:
        if name == "build":
            helps[name] = "--self-check --db"
            continue
        if name == "batch":
            helps[name] = cli.BATCH_HELP
            continue
        if name == "completion":
            helps[name] = "bash zsh"
            continue
        if name == "mcp":
            helps[name] = "--db --cwd"
            continue
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), pytest.raises(SystemExit):
            cli.run([name, "--help"])
        helps[name] = buf.getvalue()
    return helps


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_documented_commands_and_options_exist(doc):
    helps = commands()
    assert len(helps) >= 20
    text = doc.read_text()
    used = set()
    # `command ...` in backticks, and `$ slang-scope command ...` lines in code blocks
    spans = re.findall(r"`([a-z]+(?: [^`]*)?)`", text)
    spans += re.findall(r"^\$? ?slang-scope ([a-z]+.*)$", text, re.M)
    for span in spans:
        span = span.removeprefix("slang-scope ")
        words = span.split()
        if words[0] not in helps:
            continue
        used.add(words[0])
        for opt in re.findall(r"(?<![\w-])--[a-z][a-z-]*", span):
            if words[0] == "build" and opt not in ("--self-check", "--db"):
                continue  # the rest goes to slang
            assert opt in helps[words[0]], f"{doc.name}: `{span}`: {words[0]} has no {opt}"
    for name in helps:
        assert name in used, f"{doc.name} does not mention the `{name}` command"


def test_options_named_in_the_skill_guide_exist():
    helps = commands()
    text = DOCS[1].read_text()
    for opt in set(re.findall(r"`(--[a-z][a-z-]*)", text)) - {"--top"}:  # --top is slang's
        assert any(opt in h for h in helps.values()), opt


def test_python_example_in_the_readme_runs(soc, monkeypatch):
    text = DOCS[0].read_text()
    block = re.search(r"```python\n(.*?)```", text, re.S).group(1)
    monkeypatch.chdir(soc.cwd)
    monkeypatch.setenv("SLANG_SCOPE_DB", str(soc.db))
    exec(compile(block, "README.md", "exec"), {})
