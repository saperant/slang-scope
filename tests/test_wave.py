"""Waveforms next to the index: tests/fixtures/wave has a small design and the VCD and FST
that Icarus Verilog wrote for it (tb.sv is the testbench; see its header to make them
again)."""

from __future__ import annotations

import json

import pytest
from conftest import FIXTURES, Scope

WAVE = FIXTURES / "wave"


@pytest.fixture(scope="module")
def w(tmp_path_factory) -> Scope:
    scope = Scope(WAVE, tmp_path_factory.mktemp("wave") / "index.db")
    scope.build_output = scope("build", "wave_pkg.sv", "counter.sv", "wave_top.sv",
                               "--top", "wave_top")
    return scope


def test_attach_finds_the_scope(w):
    out = w("wave", "wave.vcd")
    assert "waveform wave.vcd (vcd, timescale 1s" in out
    assert "  wave_top is tb.dut" in out
    assert "23 of the design's 24 signals are in the dump" in out
    # attached: the next command needs no --wave
    assert "wave_top is tb.dut" in w("wave")


def test_value_over_time_and_at_a_time(w):
    w("wave", "wave.vcd")
    out = w("value", "state_q")
    assert "          25  Load (2'h1)\n          35  Run (2'h2)" in out
    assert w("value", "state_q", "--from", "30", "--to", "80").splitlines()[1:] == [
        "          25  Load (2'h1)  (in effect at 30)",
        "          35  Run (2'h2)",
        "          75  Done (2'h3)"]
    assert w("value", "wave_top.data_q", "--at", "40").startswith("wave_top.data_q = 8'h3c at 40")
    # an unpacked array is not in a VCD: it comes from the ports that drive its elements
    assert "wave_top.cnt = 8'h33 at 70  (derived from its drivers)" in w(
        "value", "wave_top.cnt", "--at", "70")
    assert "wave_top.cnt[1] = 4'h3 at 70" in w("value", "wave_top.cnt[1]", "--at", "70")
    # when a value holds
    out = w("value", "state_q", "--eq", "Idle")
    assert "           5 .. 25  (20)" in out and "          85 .. " in out
    assert "== Idle (2'h0): 2 intervals" in out
    assert "1 interval" in w("value", "wave_top.done_o", "--eq", "1")
    assert "names: Done, Idle, Load, Run" in w.fails("value", "state_q", "--eq", "Busy")


def test_why_follows_the_branch_that_ran(w):
    w("wave", "wave.vcd")
    out = w("why", "wave_top.done_o", "--at", "80")
    assert "wave_top.done_o = 1 at 80" in out
    assert "wave_top.sv:54: assign done_o = (state_q == Done);" in out
    assert "always_ff @(posedge clk_i or negedge rst_ni), set by the posedge clk_i at 75" in out
    assert "if not (!rst_ni): yes  (rst_ni = 1)" in out
    assert "wave_top.state_d = Done (2'h3) just before 75" in out
    assert "wave_top.sv:25: Run: if (cnt[0] == 4'd3) state_d = Done;" in out
    assert "case (state_q) is Run: yes  (state_q = Run (2'h2))" in out
    assert "if (cnt[0] == 4'd3): yes  (cnt[0] = 4'h3)" in out
    assert "[not taken]" not in out
    full = w("why", "wave_top.done_o", "--at", "80", "--all")
    assert "wave_top.sv:21: state_d = state_q;  [ran, but a later assignment wins]" in full
    assert "case (state_q) is Idle: no  (state_q = Run (2'h2))" in full


def test_why_explains_a_register_by_its_clock_edge(w):
    w("wave", "wave.vcd")
    out = w("why", "data_q", "--at", "80")
    assert "set by the posedge clk_i at 35" in out
    assert "if (state_q == Load): yes  (state_q = Load (2'h1))" in out
    assert "wave_top.data_i = 8'h3c just before 35" in out
    assert "(a primary input: set by the testbench)" in out
    out = w("why", "out_o", "--at", "60", "--depth", "3")
    assert "case (sel_i) is 2'd1: yes" in out
    assert "through port .cnt_o(cnt[i]) of wave_top.gen_cnt[0].u_counter" in out
    assert "counter.sv:15: cnt_q <= cnt_q + 1'b1;" in out
    doc = json.loads(w("why", "--json", "done_o", "--at", "80"))
    first = doc["results"][0]
    assert first["shown"] == "1" and first["source"] == "dump"


def test_fsm_coverage(w):
    w("wave", "wave.vcd")
    out = w("fsm", "--cover")
    assert "wave_top.state_q  4/4 states, 4/4 transitions" in out
    assert "Idle         entered x2, first at 5" in out
    doc = json.loads(w("fsm", "--cover", "--json"))
    assert doc["results"][0]["never_taken"] == []


def test_fst_reads_the_same(w):
    pytest.importorskip("pywellen")
    assert "(fst, timescale 1s" in w("wave", "wave.fst")
    assert "set by the posedge clk_i at 75" in w("why", "done_o", "--at", "80")
    w("wave", "wave.vcd")


def test_times_with_units_and_errors(w, tmp_path):
    w("wave", "wave.vcd")
    assert "at 40" in w("value", "state_q", "--at", "40s")
    assert "cannot read the time" in w.fails("value", "state_q", "--at", "soon")
    assert "no waveform at" in w.fails("wave", str(tmp_path / "none.vcd"))
    assert "no scope" in w.fails("wave", "wave.vcd", "--scope", "wave_top=tb.nothing")


def test_verilator_style_names(design, tmp_path):
    """Verilator puts the top under TOP and may write generate indexes as gen(0)."""
    d = design({"m.sv": "module m(input logic clk, input logic a, output logic y);\n"
                        "  for (genvar i = 0; i < 1; i++) begin : g\n"
                        "    logic q;\n"
                        "    always_ff @(posedge clk) q <= a;\n"
                        "  end\n"
                        "  assign y = g[0].q;\nendmodule\n"})
    (tmp_path / "v.vcd").write_text(
        "$timescale 1ps $end\n$scope module TOP $end\n$scope module m $end\n"
        "$var wire 1 ! clk $end\n$var wire 1 \" a $end\n$var wire 1 # y $end\n"
        "$scope module g(0) $end\n$var wire 1 $ q $end\n$upscope $end\n"
        "$upscope $end\n$upscope $end\n$enddefinitions $end\n"
        "#0\n0!\n1\"\n0#\nx$\n#10\n1!\n#11\n1$\n1#\n#20\n0!\n")
    out = d("wave", "v.vcd")
    assert "  m is TOP.m" in out
    assert "m.g[0].q = 1 at 15" in d("value", "m.g[0].q", "--at", "15")
    assert "set by the posedge clk at 10" in d("why", "m.g[0].q", "--at", "15")
    assert "at 15" in d("value", "m.y", "--at", "15ps")


def test_coverage_of_a_machine_with_localparam_states(design, tmp_path):
    """PicoRV32: cpu_state is a plain vector compared with localparams."""
    d = design({"m.sv": "module m(input logic clk, input logic go);\n"
                        "  localparam logic [1:0] S_A = 2'd0, S_B = 2'd1, S_C = 2'd2;\n"
                        "  logic [1:0] st;\n"
                        "  always_ff @(posedge clk) begin\n"
                        "    case (st)\n"
                        "      S_A: if (go) st <= S_B;\n"
                        "      S_B: st <= S_C;\n"
                        "      default: st <= S_A;\n"
                        "    endcase\n"
                        "  end\nendmodule\n"})
    (tmp_path / "v.vcd").write_text(
        "$timescale 1ns $end\n$scope module tb $end\n$scope module u $end\n"
        "$var wire 1 ! clk $end\n$var wire 1 \" go $end\n$var reg 2 # st [1:0] $end\n"
        "$upscope $end\n$upscope $end\n$enddefinitions $end\n"
        "#0\n0!\n1\"\nb0 #\n#10\n1!\nb1 #\n#15\n0!\n#20\n1!\nb10 #\n")
    d("wave", "v.vcd")
    out = d("fsm", "--cover")
    assert "m.st  3/3 states" in out
    assert "S_C          entered x1, first at 20" in out
    assert "never taken: S_C -> S_A" in out
    assert "case (st) is S_B: yes  (st = S_B (2'h1))" in d("why", "m.st", "--at", "20")
