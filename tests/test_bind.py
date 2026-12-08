"""Bind directives: monitors and checkers attached to the design from outside."""

import json


def test_bound_instances_are_in_the_hierarchy(bound):
    assert "indexed 16 instances" in bound.build_output
    tree = bound("tree", "--depth", "5")
    assert "      u_mon  fifo_mon  [W=4]  (bind)" in tree
    assert "      u_mon  fifo_mon  [W=8]  (bind)" in tree
    assert "    u_core_mon  core_mon  (bind)" in tree
    assert "    u_chk  missing_checker  (black box)  (bind)" in tree
    assert "    u_probe  probe_if  (bind)" in tree
    # the bind to one instance path does not leak into its sibling
    c0 = tree.split("  u_c1  core")[0]
    assert "u_core_mon" not in c0


def test_binds_command(bound):
    out = bound("binds").splitlines()
    assert out[0].startswith("monitors.sv:16: bind fifo  fifo_mon u_mon  -> 4 instances: "
                             "top.u_c0.u_fa.u_mon, top.u_c0.u_fb.u_mon, top.u_c1.u_fa.u_mon, +1")
    assert out[1] == ("monitors.sv:18: bind top.u_c1  core_mon u_core_mon  -> 1 instances: "
                      "top.u_c1.u_core_mon")
    assert out[2].startswith("monitors.sv:20: bind core  missing_checker u_chk  (black box)  "
                             "-> 2 instances")
    assert out[3].startswith("monitors.sv:22: bind core  probe_if u_probe  -> 2 instances")
    assert len(out) == 4
    # filter by bound module, by target, by instance name
    assert bound("binds", "core_mon").count("\n") == 1
    # a plain word matches as a substring: both binds to core and the one of core_mon
    assert bound("binds", "core").count("\n") == 3
    assert bound("binds", "prob*").count("\n") == 1
    assert bound("binds", "u_mon").count("\n") == 1
    assert "no bind directive matches" in bound.fails("binds", "nothing")


def test_binds_json(bound):
    doc = json.loads(bound("binds", "--json", "fifo_mon"))
    row = doc["results"][0]
    assert row["target"] == "fifo" and row["module"] == "fifo_mon" and row["line"] == 16
    assert len(row["instances"]) == 4


def test_status_counts_binds(bound):
    assert "binds: 4 directives created 9 instances" in bound("status")


def test_bind_to_instance_path_splits_the_elaboration(bound):
    # u_c0 and u_c1 are both `core`, but only u_c1 got the monitor
    assert bound.sql("SELECT count(DISTINCT body_id) FROM inst WHERE def_name='core'") == [["2"]]
    # the fifos below them are still shared
    assert bound.sql("SELECT count(*), count(DISTINCT body_id) FROM inst "
                     "WHERE def_name='fifo'") == [["4", "2"]]


def test_show_insts_refs_and_outline_name_the_bind(bound):
    show = bound("show", "top.u_c1.u_core_mon")
    assert "bound by `bind top.u_c1` at monitors.sv:18" in show
    assert "  in    fa_full  logic  <= u_fa.full" in show
    assert "monitors.sv:16: top.u_c1.u_fb.u_mon  fifo_mon  [W=8]  (bind fifo)" in bound(
        "insts", "fifo_mon")
    assert "monitors.sv:18: bind  core_mon u_core_mon in core" in bound("refs", "core_mon")
    assert "  bind u_mon  fifo_mon  [W=4]  bound at monitors.sv:16" in bound("outline", "fifo")


def test_parameter_passed_through_bind(bound):
    out = bound("show", "top.u_c0.u_fb.u_mon")
    assert "  param W = 8  (set by instantiation)" in out
    assert "  in    mem_peek  logic[7:0]  <= mem" in out


def test_design_signal_is_read_by_bound_monitor(bound):
    out = bound("loads", "top.u_c1.u_fa.full")
    assert "design.sv:14: port .full(full_a) of top.u_c1.u_fa" in out
    assert "monitors.sv:16: bind port .full(full) of top.u_c1.u_fa.u_mon" in out
    # a connection that reaches down into a child of the bind target
    assert "monitors.sv:18: bind port .fa_full(u_fa.full) of top.u_c1.u_core_mon" in out
    # the sibling instance has no core_mon
    assert "core_mon" not in bound("loads", "top.u_c0.u_fa.full")


def test_internal_signal_reached_through_bind(bound):
    out = bound("loads", "top.u_c0.u_fb.mem")
    assert "monitors.sv:16: bind port .mem_peek(mem) of top.u_c0.u_fb.u_mon" in out
    back = bound("drivers", "top.u_c0.u_fb.u_mon.mem_peek")
    assert "    data: top.u_c0.u_fb.mem" in back


def test_fanin_of_monitor_signal_goes_into_the_design(bound):
    out = bound("fanin", "top.u_c1.u_core_mon.seen", "--depth", "5")
    assert "<- top.u_c1.u_fa.full  (monitors.sv:18 bind port)" in out
    assert "<- top.u_c1.u_fa.vld  [reg]  (design.sv:9 assign)" in out
    assert "<- top.u_c1.u_fa.mem  [reg]  (design.sv:8 assign)" in out


def test_fanout_reaches_the_assertion_in_the_monitor(bound):
    out = bound("fanout", "top.u_c0.u_fa.vld", "--depth", "4")
    assert "-> top.u_c0.u_fa.u_mon.full  (monitors.sv:16 bind port)" in out
    assert "-> (assert) a_no_overflow: assert property" in out
    assert "(monitors.sv:6 assert)" in out


def test_no_binds_hides_monitors(bound):
    out = bound("fanout", "top.u_c0.u_fa.vld", "--depth", "4", "--no-binds")
    assert "u_mon" not in out and "assert" not in out
    assert "-> top.u_c0.full_a" in out
    loads = bound("loads", "top.u_c1.u_fa.full", "--no-binds")
    assert "bind" not in loads and "full_a" in loads
    assert "bind" not in bound("fanin", "top.y", "--no-binds", "--through-regs")


def test_path_from_design_into_monitor(bound):
    out = bound("path", "top.a", "top.u_c1.u_core_mon.seen")
    assert "top.u_c1.u_core_mon.fa_full" in out or "top.u_c1.u_core_mon.y" in out
    assert "bind port" in out
    err = bound.fails("path", "top.a", "top.u_c1.u_core_mon.seen", "--no-binds")
    assert "no data-flow path" in err


def test_bound_interface_and_black_box(bound):
    assert "    data: top.u_c0.clk" in bound("drivers", "top.u_c0.u_probe.clk")
    out = bound("loads", "top.u_c0.a")
    assert "bind port .a(a) of top.u_c0.u_chk (unknown module, direction unknown)" in out


def test_design_without_binds(soc):
    assert "(no bind directive took effect in this design)" in soc("binds")
    assert "binds:" not in soc("status")


def test_clock_root_through_bound_monitors(design):
    # OpenTitan: a bound black-box checker on the clock net made every clock look as if it
    # were generated inside the block, and registers of a bound monitor had no root at all
    d = design({"m.sv": "module leaf(input logic clk_i, input logic d, output logic q);\n"
                        "  always_ff @(posedge clk_i) q <= d;\nendmodule\n"
                        "module mon(input logic clk_i, input logic q);\n"
                        "  logic seen;\n  always_ff @(posedge clk_i) seen <= q;\nendmodule\n"
                        "module top(input logic clk, input logic d, output logic q);\n"
                        "  logic gclk;\n  assign gclk = clk;\n"
                        "  leaf u_leaf (.clk_i(gclk), .d, .q);\nendmodule\n"
                        "bind leaf mon u_mon (.clk_i, .q);\n"
                        "bind leaf unknown_checker u_chk (.clk_i, .q);\n"},
               "m.sv", "--top", "top")
    out = d("regs", "--roots")
    assert "top.u_leaf.q  flop x1  @(posedge clk_i)  clock: top.clk  (m.sv:2)" in out
    assert "top.u_leaf.u_mon.seen  flop x1  @(posedge clk_i)  clock: top.clk  (m.sv:6)" in out
    assert "clock roots: top.clk (2 registers, 2 bits)" in out
    assert "u_mon" not in d("regs", "--roots", "--no-binds")
    # the unknown checker is still listed as a possible driver, marked as bound
    drivers = d("drivers", "top.u_leaf.clk_i")
    assert "bind port .clk_i(clk_i) of top.u_leaf.u_chk (unknown module, direction unknown)" in drivers


DUT = ("module leaf #(parameter int W = 4) (input logic clk, input logic [W-1:0] d,\n"
       "                                    output logic [W-1:0] q);\n"
       "  logic [W-1:0] hold;\n  always_ff @(posedge clk) hold <= d;\n  assign q = hold;\n"
       "endmodule\n"
       "module mid(input logic clk, input logic [3:0] d, output logic [3:0] q);\n"
       "  logic [3:0] t;\n  leaf u_l0 (.clk, .d, .q(t));\n  leaf u_l1 (.clk, .d(t), .q);\n"
       "endmodule\n"
       "module top(input logic clk, input logic [3:0] d, output logic [3:0] q);\n"
       "  logic [3:0] w [3];\n  assign w[0] = d;\n"
       "  for (genvar i = 0; i < 2; i++) begin : g\n"
       "    mid u_mid (.clk, .d(w[i]), .q(w[i+1]));\n  end\n  assign q = w[2];\nendmodule\n")
MON = ("module mon #(parameter int W = 4) (input logic clk, input logic [W-1:0] v);\n"
       "  logic [W-1:0] prev;\n  always_ff @(posedge clk) prev <= v;\n"
       "  a_chg: assert property (@(posedge clk) v == prev |-> 1'b1);\nendmodule\n")


def test_bind_in_a_separate_top_module_with_references_below_the_target(design):
    # the OpenTitan way: a `*_bind` module holds the directives, and the connections reach
    # into the target's children by hierarchical name
    d = design({"dut.sv": DUT, "mon.sv": MON,
                "b.sv": "module dut_bind;\n"
                        "  bind mid mon #(.W(4)) u_mon (.clk, .v(u_l0.hold));\nendmodule\n"},
               "--self-check", "dut.sv", "mon.sv", "b.sv", "--top", "top", "--top", "dut_bind")
    assert "slang reported 0 errors" in d.build_output
    assert "0 drivers missing from the index, 0 in the index only" in d.build_output
    binds = d("binds")
    assert "b.sv:2: bind mid  mon u_mon  -> 2 instances: top.g[0].u_mid.u_mon, top.g[1].u_mid.u_mon" in binds
    v = d("drivers", "top.g[1].u_mid.u_mon.v")
    assert "b.sv:2: bind port .v(u_l0.hold) of top.g[1].u_mid.u_mon" in v
    assert "    data: top.g[1].u_mid.u_l0.hold" in v
    loads = d("loads", "top.g[1].u_mid.u_l0.hold")
    assert "bind port .v(u_l0.hold) of top.g[1].u_mid.u_mon" in loads
    assert "top.g[0]" not in loads
    assert "bind port" not in d("loads", "--no-binds", "top.g[1].u_mid.u_l0.hold")
    path = d("path", "top.d", "top.g[1].u_mid.u_mon.prev")
    assert "top.g[0].u_mid.u_l1.hold [reg]" in path and "top.g[1].u_mid.u_l0.hold [reg]" in path
    asserts = d("asserts", "top.g[0].u_mid")
    assert "    reads: top.g[0].u_mid.u_mon.v top.g[0].u_mid.u_mon.prev" in asserts
    assert "  u_mon  mon  [W=4]  (bind)" in d("tree", "top.g[0].u_mid")


def test_bind_without_its_holder_module_elaborated_does_nothing(design):
    d = design({"dut.sv": DUT, "mon.sv": MON,
                "b.sv": "module dut_bind;\n  bind mid mon u_mon (.clk, .v(t));\nendmodule\n"},
               "dut.sv", "mon.sv", "b.sv", "--top", "top")
    assert "(no bind directive took effect in this design)" in d("binds")
    assert "u_mon" not in d("tree", "--depth", "9")


def test_bind_with_an_instance_list_and_wildcard_ports(design):
    d = design({"dut.sv": DUT,
                "mon.sv": "module pmon(input logic clk, input logic [3:0] d, input logic [3:0] q);\n"
                          "  a: assert property (@(posedge clk) d == q |-> 1'b1);\nendmodule\n"
                          "bind mid: top.g[1].u_mid pmon u_pm (.*);\n"},
               "dut.sv", "mon.sv", "--top", "top")
    assert "slang reported 0 errors" in d.build_output
    binds = d("binds")
    assert "-> 1 instances: top.g[1].u_mid.u_pm" in binds
    assert "u_pm" not in d("tree", "top.g[0].u_mid")
    q = d("drivers", "top.g[1].u_mid.u_pm.q")
    assert "bind port .q(.*) of top.g[1].u_mid.u_pm" in q and "    data: top.g[1].u_mid.q" in q
    # the two mids no longer elaborate alike
    assert "2 instances, 2 distinct elaborations" in d("insts", "mid")


def test_bind_to_a_leaf_with_two_parameter_sets(design):
    d = design({"m.sv": "module leaf #(parameter int W = 4) (input logic clk, input logic [W-1:0] d,"
                        " output logic [W-1:0] q);\n  always_ff @(posedge clk) q <= d;\nendmodule\n"
                        "module top(input logic clk, input logic [7:0] d, output logic [7:0] q,\n"
                        "           output logic [3:0] r);\n"
                        "  leaf #(.W(8)) u_a (.clk, .d, .q);\n"
                        "  leaf u_b (.clk, .d(d[3:0]), .q(r));\nendmodule\n"
                        "module mon #(parameter int W = 1) (input logic clk, input logic [W-1:0] v);\n"
                        "  logic [W-1:0] prev;\n  always_ff @(posedge clk) prev <= v;\nendmodule\n"
                        "bind leaf mon #(.W(W)) u_mon (.clk, .v(q));\n"}, "m.sv", "--top", "top")
    assert "slang reported 0 errors" in d.build_output
    assert "  param W = 8  (set by instantiation)" in d("show", "top.u_a.u_mon")
    assert "  param W = 4  (set by instantiation)" in d("show", "top.u_b.u_mon")
    assert d("drivers", "top.u_a.u_mon.prev").startswith("top.u_a.u_mon.prev  var logic[7:0]")
    regs = d("regs", "--roots")
    assert "top.u_b.u_mon.prev  flop x4  @(posedge clk)  clock: top.clk" in regs
    # the bound monitor does not change what the design itself computes
    assert d("fanin", "--no-binds", "top.q") == d("fanin", "top.q")


def test_bound_interface_with_modport_and_assertion(design):
    d = design({"m.sv": "interface probe_if (input logic clk, input logic [3:0] v);\n"
                        "  logic [3:0] last;\n  always_ff @(posedge clk) last <= v;\n"
                        "  a: assert property (@(posedge clk) last == $past(v));\nendinterface\n"
                        "module top(input logic clk, input logic [3:0] d, output logic [3:0] q);\n"
                        "  always_ff @(posedge clk) q <= d;\nendmodule\n"
                        "bind top probe_if u_probe (.clk, .v(q));\n"}, "m.sv", "--top", "top")
    assert "slang reported 0 errors" in d.build_output
    assert "  u_probe  probe_if  (bind)" in d("tree")
    assert "    data: top.q" in d("drivers", "top.u_probe.v")
    assert "top.u_probe.last" in d("fanout", "top.d", "--through-regs")
    assert "top.u_probe.last" not in d("fanout", "top.d", "--through-regs", "--no-binds")
    assert "m.sv:4: assert @(posedge clk) in top.u_probe" in d("asserts")
