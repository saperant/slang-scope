"""Things that make the tool easier to use: machine-readable status and errors, close
names for a typo, staleness by contents, and the commands added for that."""

from __future__ import annotations

import json
import os
import time


def test_status_json_has_the_facts(soc):
    doc = json.loads(soc("status", "--json"))
    st = doc["status"]
    assert st["tops"] == ["soc_top"]
    assert st["counts"]["inst"] == 17
    assert st["black_boxes"] == {"ext_ip": 1}
    assert st["not_elaborated"] == ["unused"]
    assert st["stale"] == []
    assert any(line.startswith("tops: soc_top") for line in doc["head"])


def test_fsm_by_module_counts_every_instance(soc):
    assert "(x4 instances)" in soc("fsm", "channel")
    doc = json.loads(soc("fsm", "--json", "channel"))
    assert doc["results"][0]["instances"] == 4


def test_errors_in_json_mode_are_json(soc):
    code, out, _ = soc.run("drivers", "--json", "seed_i")
    doc = json.loads(out)
    assert code == 1 and "ambiguous" in doc["error"]
    assert {c["path"] for c in doc["candidates"]} >= {"soc_top.seed_i",
                                                     "soc_top.u_bridge.seed_i"}
    code, out, _ = soc.run("show", "--json", "soc_top.u_brige")
    doc = json.loads(out)
    assert code == 1 and doc["suggestions"][0] == "soc_top.u_bridge"


def test_a_typo_in_an_instance_path_gets_close_names(soc):
    assert "did you mean: soc_top.u_bridge" in soc.fails("show", "soc_top.u_brige")
    assert "soc_top.u_bridge" in soc.fails("tree", "soc_top.u_brige")
    assert "did you mean: channel" in soc.fails("regs", "chanel")
    assert "soc_top.u_bridge.seed_i" in soc.fails("drivers", "soc_top.u_bridge.sed_i")


def test_diags_says_when_there_is_nothing(soc):
    assert soc("diags", "--errors").strip() == "(no slang errors)"


def test_a_touched_file_with_the_same_contents_is_not_stale(design, tmp_path):
    d = design({"m.sv": "module m(input logic a, output logic y);\n  assign y = a;\nendmodule\n",
                "files.f": "m.sv\n"}, "-f", "files.f", "--top", "m")
    later = time.time() + 5
    os.utime(tmp_path / "m.sv", (later, later))
    os.utime(tmp_path / "files.f", (later, later))
    assert "STALE" not in d("status")
    assert "is up to date" in d("rebuild", "--if-stale")
    (tmp_path / "m.sv").write_text("module m(input logic a, output logic y);\n  assign y = ~a;\n"
                                   "endmodule\n".replace("~a", "!a"))
    os.utime(tmp_path / "m.sv", (later + 5, later + 5))
    assert "STALE" in d("status")
    code, out, _ = d.run("def", "--json", "m")
    assert code == 0 and json.loads(out)["stale"]


def test_at_tells_what_a_line_is(soc):
    out = soc("at", "rtl/fifo.sv:26")
    assert out.startswith("rtl/fifo.sv:26: mem[wr_ptr_q] <= data_i;")
    assert "in module fifo (lines 1-36), 4 instances in 1 elaboration" in out
    assert "always_ff @(posedge clk_i or negedge rst_ni)" in out
    assert "writes .mem; reads .data_i; index .wr_ptr_q" in out
    assert "under else of if (!rst_ni), if (push_i)" in out
    assert "writes .state_d; value StIdle\n    under case (state_q): default" in soc(
        "at", "channel.sv:23")
    assert "instantiates u_consumer_b (consumer)" in soc("at", "rtl/soc_top.sv:38")
    assert "declares .mem  var logic[7:0]$[0:1]" in soc("at", "rtl/fifo.sv:15")
    assert "nothing under the tops (soc_top) instantiates it" in soc("at", "rtl/unused.sv:2")
    # show takes a line too, and a trace command points at `at`
    assert soc("show", "rtl/fifo.sv:26") == out
    assert "slang-scope at rtl/fifo.sv:26" in soc.fails("drivers", "rtl/fifo.sv:26")
    doc = json.loads(soc("at", "--json", "rtl/fifo.sv:26"))
    assert doc["module"] == "fifo" and doc["instances"] == 4
    assert doc["results"][1]["writes"] == [".mem"]
    assert "not FILE:LINE" in soc.fails("at", "fifo")


def test_check_and_cdc_baseline_and_fail(cdc, tmp_path):
    base = tmp_path / "check.base"
    code, out, _ = cdc.run("check", "--fail", "--write-baseline", str(base))
    assert code == 3 and "wrote" in out
    keys = [ln for ln in base.read_text().splitlines() if not ln.startswith("#")]
    assert keys and all(" " in k for k in keys)
    code, out, _ = cdc.run("check", "--fail", "--baseline", str(base))
    assert code == 0 and "(nothing found" in out and f"{len(keys)} findings left out" in out
    # a wildcard line accepts a whole category; what it does not cover still fails
    base.write_text("unread *\n# a comment\nloop top.gone\n")
    code, out, _ = cdc.run("check", "--fail", "--baseline", str(base))
    assert code == 3 and "unread:" not in out
    assert "1 line matches nothing any more, e.g. loop top.gone" in out

    cbase = tmp_path / "cdc.base"
    code, out, _ = cdc.run("cdc", "--fail", "--write-baseline", str(cbase))
    assert code == 3
    assert any(" <- " in ln for ln in cbase.read_text().splitlines())
    code, out, _ = cdc.run("cdc", "--fail", "--baseline", str(cbase))
    assert code == 0 and "no clock domain crossing" in out
    doc = json.loads(cdc("cdc", "--json"))
    assert all(" <- " in r["key"] for r in doc["results"])
    assert "cannot read the baseline" in cdc.fails("check", "--baseline", str(tmp_path / "no"))


def test_diff_against_a_git_revision(design, tmp_path):
    import subprocess

    def git(*args):
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                       cwd=tmp_path, check=True, capture_output=True)

    leaf = "module leaf #(parameter int W = 2)(input logic [W-1:0] a, output logic [W-1:0] y);\n" \
           "  assign y = a;\nendmodule\n"
    top = "module top(input logic [{w}:0] a, output logic [{w}:0] y);\n" \
          "  leaf #(.W({n})) u_leaf (.a, .y);\nendmodule\n"
    d = design({"leaf.sv": leaf, "top.sv": top.format(w=1, n=2), "files.f": "leaf.sv\ntop.sv\n"},
               "-f", "files.f", "--top", "top")
    git("init", "-q")
    git("add", "leaf.sv", "top.sv", "files.f")
    git("commit", "-qm", "base")
    assert "give the older index or --against" in d.fails("diff", "--against", "HEAD", "a", "b")
    (tmp_path / "top.sv").write_text(top.format(w=3, n=4))
    d("rebuild")
    out = d("diff", "--against", "HEAD")
    assert out.startswith("from HEAD (")
    assert "~param    top.u_leaf.W  2 -> 4" in out
    # the base index is kept for the next time, and the worktree is gone
    assert len(list(tmp_path.glob("base-*.db"))) == 1
    assert d("diff", "--against", "HEAD") == out
    listed = subprocess.run(["git", "worktree", "list"], cwd=tmp_path, capture_output=True,
                            text=True).stdout
    assert len(listed.splitlines()) == 1
    assert "is not a git revision" in d.fails("diff", "--against", "no-such-branch")
    assert "needs the older index" in d.fails("diff")


def test_tree_and_fsm_as_diagrams(soc, cdc):
    dot = soc("tree", "--format", "dot")
    assert dot.startswith("digraph tree {") and dot.rstrip().endswith("}")
    assert '[label="u_fifo\\nfifo\\nWidth=8 Depth=2"]' in dot
    assert '(black box)"' in dot and "style=dashed" in dot
    mer = soc("tree", "--format", "mermaid")
    assert mer.startswith("flowchart LR") and '["gen_chan[0..3].u_channel<br/>channel x4"]' in mer
    assert mer.count("-->") == mer.count('"]') - 1  # one edge per node but the top
    fsm = soc("fsm", "--format", "dot")
    assert 'label="StIdle", peripheries=2' in fsm and '-> m0_1 [label="req_i.valid"]' in fsm
    st = cdc("fsm", "--format", "mermaid")
    assert st.startswith("stateDiagram-v2") and "[*] --> Idle" in st
    assert "Idle --> Send : en" in st and "Wait --> Idle\n" in st + "\n"


def test_batch_runs_many_queries(soc, tmp_path):
    cmds = tmp_path / "q.txt"
    cmds.write_text("drivers soc_top.sum_q\n# a comment\n\nshow soc_top.u_brige\n"
                    "tree --depth 1 --limit 2\nbuild x.sv\n")
    code, out, _ = soc.run("batch", str(cmds))
    assert code == 2  # the highest status: build is a usage error here
    parts = out.split("## ")[1:]
    assert [p.splitlines()[0] for p in parts] == [
        "drivers soc_top.sum_q", "show soc_top.u_brige", "tree --depth 1 --limit 2",
        "build x.sv"]
    assert "rtl/soc_top.sv:43: always_ff" in parts[0]
    assert "did you mean: soc_top.u_bridge" in parts[1]
    assert "... +7 more" in parts[2]
    assert "cannot run inside a batch" in parts[3]
    cmds.write_text("def fifo\nshow nope\n")
    code, out, _ = soc.run("batch", "--json", str(cmds))
    doc = json.loads(out)
    assert code == 1 and [d["exit"] for d in doc] == [0, 1]
    assert doc[0]["result"]["results"][0]["name"] == "fifo"
    assert doc[1]["result"]["error"] == "nothing named 'nope'"


def test_completion(soc, capsys):
    from slang_scope import cli

    def complete(*words):
        soc.run("status")  # nothing: only to be sure the index exists
        old = os.getcwd()
        os.chdir(soc.cwd)
        try:
            cli.run(["__complete", *words])
        finally:
            os.chdir(old)
        return capsys.readouterr().out.splitlines()

    db = str(soc.db)
    assert complete("dri") == ["drivers "]
    assert "--depth " in complete("fanin", "--d")
    assert complete("drivers", "--db", db, "soc_top.u_bridge.s") == ["soc_top.u_bridge.seed_i "]
    got = complete("drivers", "--db", db, "soc_top.u_b")
    assert "soc_top.u_bridge" in got and "soc_top.u_bridge." in got
    assert complete("at", "--db", db, "rtl/fi") == ["rtl/fifo.sv:"]
    assert "soc_pkg " in complete("refs", "--db", db, "soc_p")
    for shell in ("bash", "zsh"):
        cli.run(["completion", shell])
        assert "slang-scope __complete" in capsys.readouterr().out
