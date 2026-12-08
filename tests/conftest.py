"""Shared helpers: build an index for a fixture or for sources given inline, then query it."""

from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path

import pytest

from slang_scope import cli

FIXTURES = Path(__file__).parent / "fixtures"


class Scope:
    """An index plus the directory its sources live in. Calling it runs one command."""

    def __init__(self, cwd: Path, db: Path):
        self.cwd, self.db = cwd, db
        self.build_output = ""

    def run(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        old = os.getcwd()
        os.chdir(self.cwd)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                if args[0] == "build":
                    code = cli.run(["build", "--db", str(self.db), *args[1:]])
                else:
                    code = cli.run([args[0], "--db", str(self.db), *args[1:]])
        finally:
            os.chdir(old)
        return code, out.getvalue(), err.getvalue()

    def __call__(self, *args: str) -> str:
        code, out, err = self.run(*args)
        assert code == 0, f"{' '.join(args)} failed: {err}"
        return out

    def fails(self, *args: str) -> str:
        code, out, err = self.run(*args)
        assert code == 1, f"{' '.join(args)} should have failed, printed: {out}"
        return err

    def sql(self, statement: str) -> list[list[str]]:
        rows = self("sql", "--limit", "0", statement).splitlines()[1:]
        return [r.split("|") for r in rows]


@pytest.fixture(scope="session")
def soc(tmp_path_factory) -> Scope:
    """The multi-file fixture design in tests/fixtures/soc."""
    scope = Scope(FIXTURES / "soc", tmp_path_factory.mktemp("soc") / "index.db")
    scope.build_output = scope("build", "-f", "files.f", "--top", "soc_top")
    return scope


@pytest.fixture(scope="session")
def bound(tmp_path_factory) -> Scope:
    """A small design with monitors attached by bind directives (tests/fixtures/bind)."""
    scope = Scope(FIXTURES / "bind", tmp_path_factory.mktemp("bind") / "index.db")
    scope.build_output = scope("build", "design.sv", "monitors.sv", "--top", "top")
    return scope


@pytest.fixture(scope="session")
def cdc(tmp_path_factory) -> Scope:
    """Two clock domains with every kind of crossing, a state machine and one of each
    finding of `check` (tests/fixtures/cdc)."""
    scope = Scope(FIXTURES / "cdc", tmp_path_factory.mktemp("cdc") / "index.db")
    scope.build_output = scope("build", "--self-check", "cdc_top.sv", "--top", "cdc_top")
    return scope


ZOO_FILES = ["zoo_pkg.sv", "zoo_if.sv", "zoo_leaf.sv", "zoo_top.sv", "zoo_tb.sv"]


@pytest.fixture(scope="session")
def zoo(tmp_path_factory) -> Scope:
    """One of every construct we know how to index (tests/fixtures/zoo), self-checked."""
    scope = Scope(FIXTURES / "zoo", tmp_path_factory.mktemp("zoo") / "index.db")
    scope.build_output = scope("build", "--self-check", *ZOO_FILES, "--top", "zoo_top")
    return scope


@pytest.fixture
def design(tmp_path):
    """Build an index from inline sources: design({"a.sv": "..."}, "--top", "a")."""

    def make(files: dict[str, str], *args: str) -> Scope:
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        scope = Scope(tmp_path, tmp_path / "index.db")
        sources = [n for n in files if n.endswith((".sv", ".v"))]
        scope.build_output = scope("build", *(args or sources))
        return scope

    return make
