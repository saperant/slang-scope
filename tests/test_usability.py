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
