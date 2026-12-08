"""whynot, names, references from declarations, rebuild."""

import json
import os
import time

GEN = """
package p; localparam int N = 4; typedef logic [N-1:0] vec_t; endpackage
module leaf #(parameter int W = 8) (input logic [W-1:0] d, output logic [W-1:0] q);
  assign q = d;
endmodule
module top import p::*; #(parameter int En = 0, parameter int DW = 8,
                          localparam int HW = DW/2)
  (input logic [DW-1:0] d, output logic [DW-1:0] q, input p::vec_t v);
  logic [HW-1:0] half;
  vec_t vv;
  if (En) begin : gen_on
    leaf #(.W(DW)) u_on (.d(d), .q(q));
  end else begin : gen_off
    leaf #(.W(HW)) u_off (.d(d[HW-1:0]), .q(q[HW-1:0]));
    assign q[DW-1:HW] = '0;
  end
  case (DW)
    8: begin : g8 logic x; end
    16: begin : g16 logic y; end
    default: begin : gd logic z; end
  endcase
  for (genvar i = 0; i < En; i++) begin : gen_loop
    leaf u_l (.d(), .q());
  end
`ifdef FOO
  logic foo;
`elsif BAR
  logic bar;
`else
  logic neither;
`endif
`ifndef SYNTHESIS
  logic sim_only;
`endif
endmodule
module orphan; endmodule
"""


def test_whynot_names_the_generate_branch_and_the_parameter(design):
    d = design({"t.sv": GEN}, "t.sv", "--top", "top")
    for name in ("u_on", "gen_on", "top.gen_on.u_on", "top.gen_on"):
        out = d("whynot", name)
        assert "t.sv:11: generate block gen_on in top is off: it needs (En), with En = 0" in out
        assert "it would instantiate: u_on (leaf)" in out
    out = d("whynot", "g16")
    assert "generate block g16 in top is off: it needs (DW) == 16, with DW = 8" in out
    assert "block gd in top is off: it needs (DW) matches no case item" in d("whynot", "gd")
    out = d("whynot", "gen_loop")
    assert ("generate loop gen_loop in top has no iterations: for (genvar i = 0; i < En; i++)"
            ", with En = 0") in out and "u_l (leaf)" in out


def test_whynot_follows_an_overridden_parameter(design):
    d = design({"t.sv": GEN + "module wrap(input logic [7:0] d, output logic [7:0] q);\n"
                              "  top #(.En(1)) u_top (.d, .q, .v('0));\nendmodule\n"},
               "t.sv", "--top", "wrap")
    out = d("whynot", "u_off")
    assert ("generate block gen_off in top is off: it needs !(En), with En = 1 "
            "(set by the instantiation)") in out and "in wrap.u_top" in out
    # an instance that exists: the blocks around it say why it does
    out = d("whynot", "wrap.u_top.gen_on.u_on")
    assert out.startswith("wrap.u_top.gen_on.u_on exists (leaf)")
    assert "generate block gen_on in top is on: (En) holds, with En = 1" in out
    out = d("whynot", "wrap.u_top.gen_loop[0].u_l")
    assert "generate loop gen_loop in top has 1 iteration:" in out
    assert "(it is not inside a generate block)" in d("whynot", "wrap.u_top")


def test_whynot_for_modules(design):
    d = design({"t.sv": GEN + "module user(input logic a); missing u_m (.a(a)); endmodule\n"},
               "t.sv", "--top", "top", "--top", "user")
    out = d("whynot", "orphan")
    assert "module orphan is defined but nothing under the tops (top user) instantiates it" in out
    out = d("whynot", "leaf")
    assert "is elaborated: 1 instance (see `insts leaf`)" in out
    assert "generate block gen_on" in out and "generate loop gen_loop" in out
    assert "its definition is not in the build: a black box" in d("whynot", "missing")
    assert "nothing explains 'nonsense'" in d.fails("whynot", "nonsense")
    assert "is in the elaborated design: top.half" in d("whynot", "half")


def test_whynot_reads_ifdef_regions(design):
    d = design({"t.sv": GEN}, "t.sv", "--top", "top", "-DSYNTHESIS")
    out = d("whynot", "foo")
    assert "t.sv:26: logic foo;" in out
    assert "lines 26-26 need `ifdef FOO: FOO is not defined anywhere in the build" in out
    assert "is skipped" in out
    assert "need `ifdef !FOO && BAR" in d("whynot", "bar")
    # the branch that is compiled is not explained away
    assert "is in the elaborated design: top.neither" in d("whynot", "neither")
    out = d("whynot", "sim_only")
    assert "need `ifdef !SYNTHESIS: SYNTHESIS is defined on the command line" in out
    # by position
    assert "lines 26-26 need `ifdef FOO" in d("whynot", "t.sv:26")
    out = d("whynot", "t.sv:12")
    assert "generate block gen_on in top is off" in out
    assert "is not inside an `ifdef region or a generate block" in d("whynot", "t.sv:9")
    assert "no file of the build matches" in d.fails("whynot", "other.sv:3")


def test_whynot_is_careful_about_macros_defined_in_files(design):
    d = design({"t.sv": "`define HAVE_X\nmodule m(output logic y);\n`ifdef HAVE_X\n"
                        "  assign y = 1'b1;\n`else\n  logic never;\n  assign y = 1'b0;\n"
                        "`endif\nendmodule\n"})
    out = d("whynot", "never")
    assert "need `ifdef !HAVE_X: HAVE_X is defined at t.sv:1" in out
    assert "may be skipped" in out
    doc = json.loads(d("whynot", "--json", "never"))
    assert doc["results"][0]["state"] == "depends"


def test_the_index_records_generate_blocks_and_ifdef_regions(design):
    d = design({"t.sv": GEN}, "t.sv", "--top", "top")
    assert d.sql("SELECT rel, kind, count, contents FROM gen ORDER BY line") == [
        ["gen_on", "if", "0", "u_on:leaf"], ["gen_off", "else", "1", ""],
        ["g8", "case", "1", ""], ["g16", "case", "0", ""], ["gd", "default", "0", ""],
        ["gen_loop", "loop", "0", "u_l:leaf"]]
    assert d.sql("SELECT line, end_line, cond FROM ifdef ORDER BY line") == [
        ["26", "26", "FOO"], ["28", "28", "!FOO && BAR"], ["30", "30", "!FOO && !BAR"],
        ["33", "33", "!SYNTHESIS"]]


def test_else_if_generate_chains(design):
    d = design({"m.sv": """
module m #(parameter int K = 2)(output logic [1:0] y);
  if (K == 0) begin : g0 assign y = 2'd0; end
  else if (K == 1) begin : g1 assign y = 2'd1; end
  else begin : g2 assign y = 2'd2; end
endmodule
"""})
    assert d.sql("SELECT rel, cond, count FROM gen ORDER BY line") == [
        ["g0", "(K == 0)", "0"], ["g1", "!(K == 0) && (K == 1)", "0"],
        ["g2", "!(K == 0) && !(K == 1)", "1"]]


def test_refs_finds_parameters_and_types_inside_declarations(design):
    d = design({"t.sv": GEN}, "t.sv", "--top", "top")
    out = d("refs", "top.DW")
    lines = [ln.split(":")[1] + ln.split(":")[2][:6] for ln in out.splitlines() if "t.sv:" in ln]
    # the port widths (once per line), the localparam, an override in a branch that is off,
    # an assignment in the live branch, the case generate
    assert lines == ["7 use  ", "8 use  ", "12 use  ", "15 use  ", "17 use  "]
    out = d("refs", "HW")
    assert "t.sv:9: use   logic [HW-1:0] half;" in out and "t.sv:14: use" in out
    out = d("refs", "top.En")
    assert "t.sv:11: use   if (En) begin : gen_on" in out
    assert "t.sv:22: use   for (genvar i = 0; i < En; i++) begin : gen_loop" in out
    # a typedef: by its bare name and through the package
    out = d("refs", "vec_t")
    assert "t.sv:8: type" in out and "t.sv:10: type  vec_t vv;" in out
    assert out.count("t.sv:10:") == 1
    assert "t.sv:2: use" in d("refs", "p::N")
    assert d("refs", "--role", "t", "vec_t").count("type") == 2


def test_refs_lists_parameter_overrides_as_writes(soc):
    out = soc("refs", "fifo.Width")
    assert "rtl/channel.sv:33: write .Width(8)," in out
    assert "rtl/fifo.sv:8: use   input logic [Width-1:0] data_i," in out
    assert soc("refs", "--role", "w", "fifo.Depth").splitlines()[0] == \
        "rtl/channel.sv:34: write .Depth(2)"
    out = soc("refs", "NumChannels")
    assert "rtl/soc_top.sv:22: use   for (genvar i = 0; i < NumChannels; i++)" in out
    assert "rtl/soc_top.sv:11: use" in out


def test_names_forward(soc):
    out = soc("names", "soc_top.gen_chan[2].u_channel.u_fifo.count_q")
    assert out.splitlines()[0] == ("soc_top.gen_chan[2].u_channel.u_fifo.count_q  register "
                                   "logic[1:0]  declared rtl/fifo.sv:17")
    assert "hierarchical (SDC, Vivado, Genus): gen_chan[2].u_channel/u_fifo/count_q_reg[*]" in out
    assert "flattened (Design Compiler): gen_chan_2__u_channel_u_fifo_count_q_reg_*_" in out
    assert "Yosys: gen_chan[2].u_channel.u_fifo.count_q" in out
    # one bit; a wire gets no _reg; an instance
    out = soc("names", "soc_top.gen_chan[2].u_channel.u_fifo.count_q[1]")
    assert "u_fifo/count_q_reg[1]" in out and "u_fifo_count_q_reg_1_" in out
    out = soc("names", "soc_top.sum_w")
    assert "): sum_w[*]" in out and "_reg" not in out
    out = soc("names", "soc_top.gen_chan[0].u_channel")
    assert "instance of channel" in out and "flattened: gen_chan_0__u_channel" in out


def test_names_back_from_a_netlist_or_a_timing_report(soc):
    want = "soc_top.gen_chan[2].u_channel.u_fifo.count_q[1]  register"
    for name in ("gen_chan[2].u_channel/u_fifo/count_q_reg[1]",
                 "gen_chan_2__u_channel_u_fifo_count_q_reg_1_",
                 "soc_top/gen_chan[2].u_channel/u_fifo/count_q_reg[1]/D",
                 "\\gen_chan[2].u_channel.u_fifo.count_q_reg[1] "):
        out = soc("names", name)
        assert out.startswith(want), (name, out)
        assert "matched by name only" in out
    assert soc("names", "u_bridge/u_producer").startswith("soc_top.u_bridge.u_producer  instance")
    doc = json.loads(soc("names", "--json", "sum_q_reg[3]"))
    assert doc["results"][0]["rtl"] == "soc_top.sum_q[3]" and doc["results"][0]["register"]
    assert "matches no instance or signal" in soc.fails("names", "no/such_reg[0]")


def test_rebuild_runs_the_recorded_build_again(design, tmp_path):
    d = design({"m.sv": "module m(input logic a, output logic y);\n  assign y = a;\nendmodule\n",
                "files.f": "m.sv\n"}, "-f", "files.f", "--top", "m")
    assert "is up to date" in d("rebuild", "--if-stale")
    assert "STALE" not in d("status")
    time.sleep(0.01)
    (tmp_path / "m.sv").write_text("module m(input logic a, output logic y);\n  logic t;\n"
                                   "  assign t = ~a;\n  assign y = t;\nendmodule\n")
    os.utime(tmp_path / "m.sv", (time.time() + 5, time.time() + 5))
    assert "STALE" in d("status")
    assert "nothing named" in d.fails("def", "m.t")
    # a query can bring the index up to date by itself, from any directory
    code, out, err = d.run("def", "--rebuild-if-stale", "m.t")
    assert code == 0 and "m.sv:2: var m.t" in out and "rebuilt" in err
    assert "STALE" not in d("status")
    assert "indexed 1 instances" in d("rebuild")


def test_a_changed_command_file_makes_the_index_stale(design, tmp_path):
    d = design({"m.sv": "module m(output logic y); assign y = 1'b0; endmodule\n",
                "n.sv": "module n(output logic y); assign y = 1'b1; endmodule\n",
                "files.f": "m.sv\n"}, "-f", "files.f")
    assert "STALE" not in d("status")
    (tmp_path / "files.f").write_text("m.sv\nn.sv\n")
    os.utime(tmp_path / "files.f", (time.time() + 5, time.time() + 5))
    assert "STALE" in d("status") and "files.f" in d("status")
    assert "indexed 2 instances" in d("rebuild", "--if-stale")
    assert "n.sv:1: module n" in d("def", "n")


def test_a_define_on_the_command_line_does_not_make_the_index_stale(design):
    """Ibex with -DSYNTHESIS: slang keeps the defines in a buffer that is not a file."""
    d = design({"m.sv": "module m(output logic y); assign y = 1'b0; endmodule\n"},
               "m.sv", "-DSYNTHESIS")
    assert "STALE" not in d("status")
    code, _out, err = d.run("def", "m")
    assert code == 0 and "stale" not in err
