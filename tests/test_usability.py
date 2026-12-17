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
