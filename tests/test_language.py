"""Language constructs that have to end up in the data flow: one small design each."""

ASSERTIONS = """
module m(input logic clk, input logic rst_n, input logic a, input logic b,
         input logic [3:0] v, output logic y);
  default clocking cb @(posedge clk); endclocking
  a1: assert property (@(posedge clk) disable iff (!rst_n) a |-> ##1 b);
  c1: cover property (a ##1 b);
  as2: assume property (@(negedge clk) $onehot0(v));
  property p_x(logic q); @(posedge clk) q |=> b; endproperty
  a3: assert property (p_x(a));
  a4: assert final (a == b);
  always_comb begin
    y = a;
    a5: assert (v != 4'hf) else $error("bad");
  end
endmodule
"""


def test_assertions_read_signals(design):
    d = design({"m.sv": ASSERTIONS})
    assert d.sql("SELECT value FROM meta WHERE key='index_warnings'") == [[""]]
    a = d("loads", "m.a")
    for line in ("m.sv:5: assert @(posedge clk): a1: assert property",
                 "m.sv:6: cover: c1: cover property (a ##1 b);",
                 "m.sv:9: assert: a3: assert property (p_x(a));",
                 "m.sv:10: assert: a4: assert final (a == b);"):
        assert line in a
    # through a sequence, an implication, a named property and a system function
    b = d("loads", "m.b")
    assert "c1: cover" in b and "a1: assert" in b and "a3: assert" in b
    v = d("loads", "m.v")
    assert "m.sv:7: assume @(negedge clk): as2: assume property" in v
    assert "m.sv:13: assert: a5: assert (v != 4'hf)" in v


def test_assertion_clock_and_disable_are_not_data(design):
    d = design({"m.sv": ASSERTIONS})
    assert "a1: assert" in d("loads", "m.rst_n")
    assert d("refs", "--role", "c", "m.rst_n").count("\n") == 1
    assert "a1: assert" not in d("loads", "m.clk")
    clk = d("loads", "--clocks", "m.clk")
    assert "a1: assert" in clk and "as2: assume" in clk


def test_assertions_in_outline_and_cone(design):
    d = design({"m.sv": ASSERTIONS})
    out = d("outline", "m")
    assert "  assert @(posedge clk) :5-5\n" in out
    assert "  cover :6-6\n" in out
    assert "  assume @(negedge clk) :7-7\n" in out
    cone = d("fanout", "m.a")
    assert "-> (cover) c1: cover property (a ##1 b);  (m.sv:6 cover)" in cone
    assert "-> m.y  [primary output]" in cone
    # an assertion is not a driver of anything
    assert "assert" not in d("drivers", "m.y")


def test_block_local_variable_keeps_the_chain(design):
    d = design({"m.sv": "module m(input logic a, input logic b, output logic y);\n"
                        "  always_comb begin\n    automatic logic t;\n"
                        "    logic u = a | b;\n    t = a & b;\n    y = t ^ u;\n  end\n"
                        "endmodule\n"})
    out = d("fanin", "m.y")
    assert "<- m.t  (m.sv:6 always_comb)" in out
    assert "<- m.a  [primary input]  (m.sv:5 always_comb)" in out
    assert "<- m.u  (m.sv:6 always_comb)" in out
    assert "m.y" in d("path", "m.b", "m.y")


def test_loop_variable_is_not_a_signal(design):
    d = design({"m.sv": "module m(input logic [3:0] v, output logic [3:0] y, output logic z);\n"
                        "  always_comb begin\n    z = 1'b0;\n"
                        "    for (int i = 0; i < 4; i++) begin\n"
                        "      y[i] = v[3 - i];\n      if (v[i]) z = 1'b1;\n    end\n"
                        "    foreach (v[k]) if (v[k]) z = 1'b1;\n  end\nendmodule\n"})
    y = d("drivers", "m.y")
    assert "    data: .v" in y and ".i" not in y
    z = d("drivers", "m.z")
    assert "    ctrl: .v" in z and ".i" not in z and ".k" not in z
    assert d.sql("SELECT count(*) FROM sym WHERE name IN ('i','k')") == [["0"]]


def test_task_output_argument_is_driven_by_the_call(design):
    d = design({"m.sv": "module m(input logic a, input logic b, input logic en,\n"
                        "         output logic w, output logic x);\n"
                        "  task automatic tk(input logic i, output logic o); o = i ^ en;"
                        " endtask\n"
                        "  always_comb tk(a, w);\n"
                        "  always_comb begin x = 1'b0; if (b) tk(a, x); end\nendmodule\n"})
    w = d("drivers", "m.w")
    data = [ln for ln in w.splitlines() if "data:" in ln][0].split()[1:]
    assert sorted(data) == [".a", ".en"]
    x = d("drivers", "m.x")
    assert "    ctrl: .b" in x
    assert "always_comb" in d("loads", "m.en")


def test_function_body_reads_reach_the_caller(design):
    d = design({"m.sv": "module m(input logic a, input logic key, input logic k2,\n"
                        "         output logic z);\n"
                        "  function automatic logic inner(logic x); return x ^ k2; endfunction\n"
                        "  function automatic logic f(logic x);\n"
                        "    logic tmp;\n    tmp = inner(x);\n    return tmp ^ key;\n"
                        "  endfunction\n  assign z = f(a);\nendmodule\n"})
    z = d("drivers", "m.z")
    data = [ln for ln in z.splitlines() if "data:" in ln][0].split()[1:]
    assert sorted(data) == [".a", ".k2", ".key"]
    assert "m.sv:7: read  return tmp ^ key;" in d("refs", "m.key")
    assert "m.sv:9: read  assign z = f(a);" in d("refs", "m.f")
    # function locals and arguments are not signals
    assert d.sql("SELECT count(*) FROM sym WHERE name IN ('tmp','x')") == [["0"]]


def test_net_alias_ties_nets_both_ways(design):
    d = design({"m.sv": "module m(input logic [7:0] a, output wire [7:0] w, output wire [7:0] v);\n"
                        "  wire [7:0] x, y, z;\n  alias x = y = z;\n  assign z = a;\n"
                        "  assign w = x;\n  assign v = y;\nendmodule\n"})
    x = d("drivers", "m.x")
    assert "m.sv:3: alias: alias x = y = z;" in x and "    data: .y .z" in x
    assert "m.w" in d("path", "m.a", "m.w") and "m.v" in d("path", "m.a", "m.v")
    assert "1 continuous assignments / gates" not in d("outline", "m")


def test_tran_gates_are_bidirectional(design):
    d = design({"m.sv": "module m(inout wire p, inout wire q, inout wire r, input logic en);\n"
                        "  tran t0 (p, q);\n  tranif1 t1 (q, r, en);\nendmodule\n"})
    assert "    data: .q" in d("drivers", "m.p")
    q = d("drivers", "m.q")
    assert "m.sv:2: gate: tran t0 (p, q);" in q and "m.sv:3: gate: tranif1 t1 (q, r, en);" in q
    r = d("drivers", "m.r")
    assert "    data: .q" in r and "    ctrl: .en" in r
    assert "m.r" in d("fanout", "m.p") and "m.p" in d("fanout", "m.r")


def test_clock_and_disable_inside_a_named_property(design):
    d = design({"m.sv": "module m(input logic clk, input logic rst, input logic a, input logic b);\n"
                        "  sequence s1; @(posedge clk) a ##1 b; endsequence\n"
                        "  property p1(x); @(posedge clk) disable iff (rst) x |=> s1.triggered;"
                        " endproperty\n"
                        "  ap: assert property (p1(a));\n  cp: cover property (s1);\nendmodule\n"})
    out = d("asserts")
    assert "    reads: m.a m.b\n    disable: m.rst" in out
    assert "m.clk" not in out.replace("@(posedge clk)", "")
    assert "assert" in d("loads", "m.clk", "--clocks")
    assert "assert" not in d("loads", "m.clk")


def test_nested_module_defparam_and_nested_interface(design):
    d = design({"m.sv": "interface inner_if; logic x; endinterface\n"
                        "interface outer_if; inner_if in (); logic [3:0] v; endinterface\n"
                        "module dp #(parameter int W = 2) (input logic [W-1:0] d,"
                        " output logic [W-1:0] q);\n  assign q = d;\nendmodule\n"
                        "module m(input logic [7:0] a, output logic [3:0] dq, output logic y,\n"
                        "         output logic [3:0] o);\n"
                        "  module inner (input logic i, output logic o); assign o = ~i; endmodule\n"
                        "  inner u_in (.i(a[0]), .o(y));\n"
                        "  dp u_dp (.d(a[3:0]), .q(dq));\n  defparam u_dp.W = 4;\n"
                        "  outer_if oif ();\n  assign oif.in.x = a[7];\n  assign oif.v = a[6:3];\n"
                        "  assign o = oif.v & {4{oif.in.x}};\nendmodule\n"}, "--self-check", "m.sv")
    assert "0 drivers missing from the index, 0 in the index only" in d.build_output
    assert "slang reported 0 errors" in d.build_output
    tree = d("tree")
    assert "  u_in  inner" in tree and "    in  inner_if" in tree
    assert "  param W = 4" in d("show", "m.u_dp")  # set by the defparam
    assert "m.a[0]" in d("fanin", "m.y")
    o = d("drivers", "m.o")
    assert "m.oif.v" in o and "m.oif.in.x" in o
    assert "m.a[7]" in d("fanin", "m.o") and "m.a[6:3]" in d("fanin", "m.o")


def test_testbench_statements_do_not_break_the_index(design):
    d = design({"m.sv": "class pc #(type T = int); static function T id(T x); return x;"
                        " endfunction endclass\n"
                        "import \"DPI-C\" function int c_add(input int a, input int b);\n"
                        "module m(input logic clk, input logic rst, input logic [7:0] a,\n"
                        "         output logic [7:0] y, output logic [7:0] z);\n"
                        "  logic [7:0] mem [4];\n  event ev;\n  int cnt;\n"
                        "  always @(posedge clk) begin\n"
                        "    y <= pc#(logic [7:0])::id(a) + 8'(c_add(1, 2));\n    -> ev;\n  end\n"
                        "  always @(ev) z = y;\n"
                        "  initial begin\n    fork\n      begin #1 mem[0] = a; end\n"
                        "      begin wait (rst) mem[1] = y; end\n    join_none\n"
                        "    force z = 8'h3;\n    release z;\n"
                        "    repeat (3) @(posedge clk);\n    foreach (mem[i]) mem[i] = '0;\n"
                        "    while (cnt < 3) #1 cnt++;\n    disable fork;\n  end\nendmodule\n"},
               "--self-check", "m.sv")
    assert "slang reported 0 errors" in d.build_output
    assert "0 drivers missing from the index" in d.build_output
    assert d.sql("SELECT value FROM meta WHERE key='index_warnings'") == [[""]]
    assert "    data: .a" in d("drivers", "m.y")
    mem = d("drivers", "m.mem")
    assert "m.sv:15:" in mem and "m.sv:16:" in mem and "m.sv:21:" in mem
    assert "m.sv:18: initial: force z = 8'h3;" in d("drivers", "m.z")
    assert "m.sv:12: always @(ev): always @(ev) z = y;" in d("drivers", "m.z")
