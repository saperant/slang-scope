"""One test per failure that showed up while running the tool on real open source designs.

Each test rebuilds the situation with a few lines of its own, so nothing here depends on the
project where the problem was first seen (named in the docstring for context).
"""

LEAF = "module leaf(input logic a, output logic b);\n  assign b = a;\nendmodule\n"


def test_missing_source_file_does_not_abort_the_build(design, tmp_path):
    """CVA6: the file list names files of a git submodule that was not checked out."""
    (tmp_path / "files.f").write_text("leaf.sv\nsubmodule/not_checked_out.sv\n")
    d = design({"leaf.sv": LEAF}, "-f", "files.f")
    assert "inputs could not be loaded; the index covers the rest" in d.build_output
    status = d("status")
    assert "INCOMPLETE: slang could not load 1 inputs" in status
    assert "not_checked_out.sv" in status
    assert "leaf.sv:2: assign" in d("drivers", "leaf.b")


def test_build_fails_cleanly_when_nothing_can_be_read(tmp_path):
    from conftest import Scope

    code, out, err = Scope(tmp_path, tmp_path / "i.db").run("build", "nope.sv")
    assert code == 1 and "no source file could be read" in err
    assert not (tmp_path / "i.db").exists()


def test_many_errors_do_not_stop_elaboration(design):
    """OpenTitan: slang stops visiting the design after 64 errors by default. Everything
    after that point lost its shared elaborations (39 671 bodies for 39 671 instances)."""
    files = {"leaf.sv": LEAF}
    insts = []
    for n in range(80):
        files[f"m{n}.sv"] = (
            f"module m{n}(input logic a, output logic b);\n"
            f"  logic t;\n  assign t = undeclared_{n};\n"
            "  leaf u_leaf0(.a(a), .b(b));\n  leaf u_leaf1(.a(t), .b());\nendmodule\n")
        insts.append(f"  m{n} u{n}(.a(a), .b(b[{n}]));")
    files["top.sv"] = ("module top(input logic a, output logic [79:0] b);\n"
                       + "\n".join(insts) + "\nendmodule\n")
    d = design(files, *files, "--top", "top")
    assert d.sql("SELECT count(*) FROM diag WHERE severity='error'") == [["80"]]
    assert d.sql("SELECT count(*), count(DISTINCT body_id) FROM inst WHERE def_name='leaf'") \
        == [["160", "1"]]
    # the last module is as well covered as the first
    assert "port .b(b) of top.u79.u_leaf0" in d("drivers", "top.u79.b")


def test_caller_can_still_set_the_error_limit(design):
    d = design({"leaf.sv": LEAF}, "leaf.sv", "--error-limit", "5")
    assert d.sql("SELECT value FROM meta WHERE key='args'") == [["leaf.sv --error-limit 5"]]


def test_mixed_timescale_is_not_an_error(design):
    """OpenTitan: 842 MissingTimeScale errors, one per module without a `timescale."""
    d = design({
        "a.sv": "`timescale 1ns/1ps\nmodule a(input logic x, output logic y);\n"
                "  b u_b(.x(x), .y(y));\nendmodule\n",
        "b.sv": "`resetall\nmodule b(input logic x, output logic y);\n  assign y = x;\nendmodule\n",
    }, "a.sv", "b.sv", "--top", "a")
    assert d.sql("SELECT count(*) FROM diag WHERE severity='error'") == [["0"]]


def test_packages_are_indexed(design):
    """OpenTitan: `def tl_h2d_t` found nothing. Visiting a package calls the handler for the
    package itself first, and that handler skipped it."""
    d = design({"p.sv": "package p;\n  typedef logic [3:0] nibble_t;\n"
                        "  localparam int N = 3;\nendpackage\n"
                        "module m(input p::nibble_t a, output p::nibble_t b);\n"
                        "  assign b = a + p::N;\nendmodule\n"})
    assert "p.sv:2: typedef p::nibble_t  logic[3:0]" in d("def", "nibble_t")
    assert "p.sv:3: localparam p::N  int = 3" in d("def", "p::N")
    assert "p.sv:6: read  assign b = a + p::N;" in d("refs", "p::N")
    assert "p.sv:5: type" in d("refs", "p::nibble_t")


def test_enum_values_are_indexed(design):
    """OpenTitan: no enum value was in the index: slang exposes them in the enclosing scope
    as transparent members, not as enum value symbols."""
    d = design({"m.sv": "module m(input logic c, output logic [1:0] s);\n"
                        "  typedef enum logic [1:0] {Idle, Busy} st_e;\n"
                        "  st_e st;\n  assign st = c ? Busy : Idle;\n  assign s = st;\n"
                        "endmodule\n"})
    assert "m.sv:2: enum m.Busy  m.st_e = 2'b1" in d("def", "Busy")
    assert "m.sv:4: read" in d("refs", "m.Busy")


def test_parameter_in_condition_is_not_a_control_signal(design):
    """PicoRV32: `if (CATCH_MISALIGN && resetn)` listed the parameter as a control signal."""
    d = design({"m.sv": "module m #(parameter bit EN = 1)(input logic clk, input logic rst,\n"
                        "    input logic d, output logic q);\n"
                        "  always @(posedge clk) begin\n"
                        "    if (EN && !rst) q <= d;\n  end\nendmodule\n"})
    out = d("drivers", "m.q")
    assert "    ctrl: .rst\n" in out
    assert "EN" not in out.split("ctrl:")[1]
    # the use is still a reference of the parameter
    assert "m.sv:4: ctrl" in d("refs", "m.EN")


def test_error_severity_warnings_count_as_errors_everywhere(design):
    """pulp-platform AXI: the build said 1 467 errors while `status` listed 91 601, because
    diagnostics that are errors by default (index-oob) were counted in only one of them."""
    d = design({"m.sv": "module m(input logic [3:0] a, output logic y);\n"
                        "  assign y = a[7];\nendmodule\n"})
    assert "slang reported 1 errors" in d.build_output
    assert d.sql("SELECT severity, code FROM diag") == [["error", "index-oob"]]
    assert "diags: 1 errors" in d("status").replace("slang diagnostics", "diags")


def test_long_lists_are_cut_in_build_and_status_output(design):
    """pulp-platform AXI: 94 top modules and a 12 000 character argument list flooded the
    output of `build` and `status`."""
    files = {f"t{n:02}.sv": f"module t{n:02}(input logic a, output logic b);\n"
                            "  assign b = a;\nendmodule\n" for n in range(20)}
    d = design(files)
    assert "of top t00 t01 t02 t03 t04 t05 (+14 more)" in d.build_output
    status = d("status")
    assert "tops: t00 t01 t02 t03 t04 t05 t06 t07 (+12 more" in status
    long_args = [f"-DMACRO_NUMBER_{n}=1" for n in range(40)]
    d2 = design(files, *files, *long_args)
    args_line = [ln for ln in d2("status").splitlines() if ln.startswith("args:")][0]
    assert len(args_line) < 360 and "chars)" in args_line


def test_black_box_shows_up_in_cone(design):
    """pulp-platform AXI: a fan-in that ended at an unknown module just stopped, with nothing
    to say that the trail went into a black box."""
    d = design({"m.sv": "module m(input logic a, output logic y);\n  logic t;\n"
                        "  mystery u_x(.i(a), .o(t));\n  assign y = t;\nendmodule\n"})
    out = d("fanin", "m.y")
    assert "<- m.t  (m.sv:4 assign)" in out
    assert ".o(t) of m.u_x (unknown module, direction unknown)" in out
    assert "black boxes (unknown modules): 1 instantiation sites: mystery x1" in d("status")


def test_path_between_unrelated_signals_is_fast_with_interfaces_absent(design):
    """CVA6: `path` took 80 s. Every step ran cross-instance lookups that could not use an
    index, although the design had no interface port or hierarchical reference at all."""
    stages = "\n".join(f"  logic s{n};\n  assign s{n} = s{n - 1};" for n in range(1, 300))
    d = design({"m.sv": "module m(input logic a, input logic c, output logic y, output logic z);\n"
                        f"  logic s0;\n  assign s0 = a;\n{stages}\n  assign y = s299;\n"
                        "  assign z = c;\nendmodule\n"})
    from slang_scope.core import Index
    from slang_scope.trace import Tracer

    tr = Tracer(Index(str(d.db)))
    assert not tr.has_foreign("access") and not tr.has_foreign("ctrl")
    out = d("path", "m.a", "m.y", "--limit", "0")
    assert out.count("->") == 301
    assert "no data-flow path" in d.fails("path", "m.c", "m.y")


def test_conditions_are_stored_once_per_context(design):
    """OpenTitan: 1.7 of 2.0 million access rows repeated the enclosing conditions for every
    assignment of the generated register files."""
    arms = "\n".join(f"      8'd{n}: q[{n}] <= d;" for n in range(64))
    d = design({"m.sv": "module m(input logic clk, input logic en, input logic [7:0] sel,\n"
                        "    input logic d, output logic [63:0] q);\n"
                        "  always_ff @(posedge clk) begin\n    if (en) begin\n"
                        f"      case (sel)\n{arms}\n        default: ;\n      endcase\n"
                        "    end\n  end\nendmodule\n"})
    assert d.sql("SELECT count(*) FROM flow") == [["64"]]
    # the if and the case hold the conditions; each item is one arm level that adds none
    assert d.sql("SELECT kind, count(*) FROM ctx GROUP BY kind ORDER BY kind") == [
        ["arm", "64"], ["arm_default", "1"], ["case", "1"], ["if", "1"]]
    assert d.sql("SELECT count(*) FROM ctrl") == [["2"]]
    out = d("drivers", "m.q[5]")
    assert out.count("always_ff") == 1 and "q[5] <= d;" in out
    assert "    ctrl: .sel .en" in out
    assert d("loads", "--limit", "0", "m.en").count("controls: .q") == 64


def test_interface_port_forwarded_through_shared_elaborations(design):
    """pulp-platform AXI: *_intf wrappers pass an interface on to an inner module. Two
    wrappers with the same parameters share one elaboration but bind different interfaces."""
    d = design({"m.sv": """
interface bus; logic v; modport src(output v); modport dst(input v); endinterface
module drv(bus.src b, input logic x); assign b.v = x; endmodule
module wrap(bus.src b, input logic x); drv u_drv(.b(b), .x(x)); endmodule
module top(input logic p, input logic q, output logic r, output logic s);
  bus b0(); bus b1();
  wrap w0(.b(b0), .x(p));
  wrap w1(.b(b1), .x(q));
  assign r = b0.v;
  assign s = b1.v;
endmodule
"""}, "m.sv", "--top", "top")
    assert d.sql("SELECT count(DISTINCT body_id) FROM inst WHERE def_name='drv'") == [["1"]]
    r = d("fanin", "top.r")
    assert "top.w0.u_drv.x" in r and "top.p  [primary input]" in r and "w1" not in r
    s = d("fanin", "top.s")
    assert "top.w1.u_drv.x" in s and "top.q  [primary input]" in s and "w0" not in s


# ---- found by an agent that used the tool on OpenTitan with only the usage guide ----

STRUCT_PORTS = """
package p;
  typedef struct packed { logic de; logic [3:0] d; } hw_t;
  typedef struct packed { hw_t tx; hw_t rx; } hw2reg_t;
  typedef struct packed { logic [3:0] tx_q; logic [3:0] rx_q; } reg2hw_t;
endpackage
module regs(input logic clk, input p::hw2reg_t hw2reg, output p::reg2hw_t reg2hw);
  always_ff @(posedge clk) begin
    if (hw2reg.tx.de) reg2hw.tx_q <= hw2reg.tx.d;
    if (hw2reg.rx.de) reg2hw.rx_q <= hw2reg.rx.d;
  end
endmodule
module core(input logic [3:0] a, input logic [3:0] b, input p::reg2hw_t reg2hw,
            output p::hw2reg_t hw2reg, output logic [3:0] tx_o, output logic [3:0] rx_o);
  assign hw2reg.tx.d = a;
  assign hw2reg.tx.de = 1'b1;
  assign hw2reg.rx.d = b;
  assign hw2reg.rx.de = 1'b1;
  assign tx_o = reg2hw.tx_q;
  assign rx_o = reg2hw.rx_q;
endmodule
module top(input logic clk, input logic [3:0] a, input logic [3:0] b,
           output logic [3:0] tx_o, output logic [3:0] rx_o);
  p::hw2reg_t hw2reg;
  p::reg2hw_t reg2hw;
  core u_core(.a, .b, .reg2hw, .hw2reg, .tx_o, .rx_o);
  regs u_regs(.clk, .hw2reg, .reg2hw);
endmodule
"""


def test_struct_fields_stay_apart_across_ports(design):
    """OpenTitan: `path` from the UART rx pin to the parity error interrupt went through the
    tx watermark register. A bit range widened to the whole struct at every port, so any
    field of hw2reg / reg2hw appeared connected to any other."""
    d = design({"m.sv": STRUCT_PORTS}, "m.sv", "--top", "top")
    good = d("path", "top.a", "top.tx_o")
    assert "top.u_regs.reg2hw.tx_q [reg]" in good
    assert "rx" not in good and "[widened]" not in good
    assert "no data-flow path" in d.fails("path", "top.a", "top.rx_o")
    assert "no data-flow path" in d.fails("path", "top.b", "top.tx_o")
    cone = d("fanin", "top.rx_o", "--through-regs", "--depth", "12")
    assert "top.b  [primary input]" in cone
    assert "top.a" not in cone.replace("top.a ", "top.a\n").split("legend")[0].split()
    out = d("fanout", "top.a", "--through-regs", "--depth", "12")
    assert "top.tx_o  [primary output]" in out and "rx_o" not in out


def test_struct_members_are_named_and_can_be_queried(design):
    """OpenTitan: output said reg2hw[121]; finding the field meant counting struct bits."""
    d = design({"m.sv": STRUCT_PORTS}, "m.sv", "--top", "top")
    assert "data: top.u_core.hw2reg.rx.d" in d("drivers", "top.hw2reg.rx.d")
    out = d("drivers", "top.u_core.hw2reg.rx.d")
    assert out.startswith("top.u_core.hw2reg.rx.d  out port p::hw2reg_t")
    assert "assign hw2reg.rx.d = b;" in out and "tx" not in out
    # module-relative form, and a bit select still works
    assert "assign hw2reg.tx.d = a;" in d("drivers", "core.hw2reg.tx.d")
    assert "assign hw2reg.tx.de = 1'b1;" in d("drivers", "top.u_core.hw2reg[bits 9:9]")
    err = d.fails("drivers", "top.u_core.hw2reg[9]")
    assert "it is a struct here, select a member" in err
    err = d.fails("drivers", "top.u_core.hw2reg.nope")
    assert "has no member 'nope'" in err and "members: tx, rx" in err
    # the shape of each struct type is stored once, not per signal
    assert d.sql("SELECT count(*) FROM type WHERE kind='s'") == [["3"]]


def test_slices_and_concatenations_map_bit_for_bit(design):
    d = design({"m.sv": """
module leaf(input logic [7:0] d, output logic [7:0] q);
  assign q[3:0] = d[3:0];
  assign q[7:4] = ~d[7:4];
endmodule
module top(input logic [15:0] bus, input logic [3:0] x, input logic [3:0] y,
           output logic [15:0] o, output logic [3:0] hi, output logic [3:0] lo);
  leaf u_slice(.d(bus[15:8]), .q(o[15:8]));
  leaf u_cat(.d({x, y}), .q({hi, lo}));
  assign o[7:0] = '0;
endmodule
"""}, "m.sv", "--top", "top")
    assert d.sql("SELECT expr, off FROM conn c JOIN conn_sym s ON s.conn_id=c.id "
                 "WHERE expr LIKE '{x%' ORDER BY off") == [["{x, y}", "0"], ["{x, y}", "4"]]
    # top.bus[9] is bit 1 of the port, which only reaches q[3:0], i.e. o[11:8]
    out = d("fanout", "top.bus[9]")
    assert "top.u_slice.d[1]" in out and "top.o[11:8]" in out and "o[15:12]" not in out
    back = d("fanin", "top.o[13]")
    assert "top.u_slice.q[5]" in back and "top.bus[15:12]" in back and "bus[11:8]" not in back
    # concatenation: x is the upper half of d, y the lower half
    assert "top.hi  [primary output]" in d("fanout", "top.x")
    assert "top.lo" not in d("fanout", "top.x")
    assert "top.y  [primary input]" in d("fanin", "top.lo")
    assert "top.x" not in d("fanin", "top.lo").split("legend")[0].replace("top.x", "", 0) \
        .split("\n", 1)[1]


def test_expression_connection_is_marked_widened(design):
    d = design({"m.sv": """
module leaf(input logic [3:0] d, output logic [3:0] q);
  assign q[0] = d[0];
  assign q[3:1] = d[3:1];
endmodule
module top(input logic [3:0] a, input logic [3:0] b, output logic [3:0] o);
  leaf u(.d(a + b), .q(o));
endmodule
"""}, "m.sv", "--top", "top")
    out = d("drivers", "top.u.d[0]")
    assert "port .d(a + b) of top.u  [widened]" in out
    assert "note: [widened] the connection is an expression" in out
    path = d("path", "top.a[3]", "top.o[0]")
    assert "[widened]" in path and "warning: this path crosses a [widened] step" in path
    # the whole port through the same connection loses nothing
    assert "[widened]" not in d("drivers", "top.u.d")


def test_ternary_select_is_control(design):
    """OpenTitan: the select of a clock mux (`assign clk_o = sel_i ? a : b`) showed as data."""
    d = design({"m.sv": "module m(input logic s, input logic a, input logic b,\n"
                        "         output logic y, output wire z);\n"
                        "  assign y = s ? a : b;\n  wire w = s ? b : a;\n  assign z = w;\n"
                        "endmodule\n"})
    for sig in ("m.y", "m.w"):
        out = d("drivers", sig)
        data = [ln for ln in out.splitlines() if "data:" in ln][0].split()[1:]
        assert sorted(data) == [".a", ".b"]
        assert "    ctrl: .s" in out
    assert "?> m.y" in d("fanout", "m.s")
    assert "<? m.s" in d("fanin", "m.y") and "m.s " not in d("fanin", "m.y", "--data-only")


def test_insts_tells_elaborations_from_parameter_sets(design):
    """OpenTitan: `insts prim_fifo_sync` said 121 distinct elaborations; there were 72
    parameter sets, the rest differed only in what the instance refers to outside itself."""
    d = design({"m.sv": """
interface bus; logic v; endinterface
module leaf #(parameter int W = 1)(bus b, output logic [W-1:0] q);
  assign q = {W{b.v}};
endmodule
module top(output logic [1:0] x, output logic [1:0] y, output logic [2:0] z);
  bus b0(); bus b1();
  leaf #(.W(2)) u0(.b(b0), .q(x));
  leaf #(.W(2)) u1(.b(b1), .q(y));
  leaf #(.W(3)) u2(.b(b0), .q(z));
  assign b0.v = 1'b0;
  assign b1.v = 1'b1;
endmodule
"""}, "m.sv", "--top", "top")
    n_bodies = int(d.sql("SELECT count(DISTINCT body_id) FROM inst WHERE def_name='leaf'")[0][0])
    head = d("insts", "leaf").splitlines()[0]
    assert head.startswith(f"3 instances, {n_bodies} distinct elaborations")
    if n_bodies != 2:
        assert "2 distinct parameter sets" in head


def test_cone_keeps_register_marks_and_repeated_signals(design):
    """OpenTitan: with --through-regs the [reg] marks vanished, and a signal that had been
    printed once was dropped everywhere else, hiding real edges."""
    d = design({"m.sv": "module m(input logic clk, input logic a, input logic b,\n"
                        "         output logic y);\n  logic q, t, u;\n"
                        "  always_ff @(posedge clk) q <= a;\n"
                        "  assign t = q & b;\n  assign u = q | b;\n  assign y = t ^ u;\n"
                        "endmodule\n"})
    out = d("fanin", "m.y", "--through-regs")
    assert "<- m.q  [reg]  (m.sv:5 assign)" in out
    assert "<- m.a  [primary input]" in out
    assert "<- m.q  [shown above]  (m.sv:6 assign)" in out
    assert "<- m.b  [shown above]  (m.sv:6 assign)" in out
    stopped = d("fanin", "m.y")
    assert "<- m.q  [reg]" in stopped and "m.a" not in stopped
    fwd = d("fanout", "m.a", "--through-regs")
    assert "-> m.q  [reg @(posedge clk)]" in fwd and "m.y  [primary output]" in fwd


def test_path_avoid(design):
    d = design({"m.sv": "module m(input logic a, output logic y);\n  logic s, l1, l2;\n"
                        "  assign s = a;\n  assign l1 = a;\n  assign l2 = l1;\n"
                        "  assign y = s | l2;\nendmodule\n"})
    short = d("path", "m.a", "m.y")
    assert "-> m.s " in short and "l1" not in short
    other = d("path", "m.a", "m.y", "--avoid", "m.s")
    assert "-> m.l1 " in other and "-> m.l2 " in other and "m.s " not in other
    assert "no data-flow path" in d.fails("path", "m.a", "m.y", "--avoid", "m.s",
                                          "--avoid", "m.l2")


def test_refs_says_that_only_elaborated_code_is_listed(design):
    """OpenTitan: `refs PutFullData` silently left out uses in generate branches that were
    off and in modules outside the top."""
    d = design({"m.sv": "package p; localparam int K = 3; endpackage\n"
                        "module m #(parameter bit ON = 0)(input logic [3:0] a,\n"
                        "    output logic [3:0] y);\n"
                        "  if (ON) begin : g_on assign y = a + p::K; end\n"
                        "  else begin : g_off assign y = a - p::K; end\nendmodule\n"})
    out = d("refs", "p::K")
    # the branch that is off is found by name, as a plain use
    assert "m.sv:5: read" in out and "m.sv:4: use" in out
    assert "note: uses in modules outside the tops" in out
    # a plain signal has no such blind spot worth a note
    assert "note:" not in d("refs", "m.a")


def test_status_prints_diagnostic_counts_once(design):
    d = design({"m.sv": "module m(input logic [3:0] a, output logic y);\n"
                        "  assign y = a[7];\nendmodule\n"})
    assert d("status").count("1 errors") == 1 and "diag error" not in d("status")


# ---------------------------------------------------------------- driver completeness
# Found by `build --self-check` (the index compared with slang's own driver analysis) on
# PicoRV32, CVA6, AXI and OpenTitan.


def test_branch_under_a_constant_false_parameter_is_not_a_driver(design):
    # PicoRV32: `if (ENABLE_X) reg <= ...` with the parameter off looked like a second driver
    d = design({"m.sv": "module m #(parameter bit En = 0, parameter int N = 2)\n"
                        "  (input logic clk, input logic a, input logic b, output logic q,\n"
                        "   output logic r);\n"
                        "  always_ff @(posedge clk) begin\n    q <= a;\n"
                        "    if (En) q <= b;\n"
                        "    if (N > 1) r <= a; else r <= b;\n  end\nendmodule\n"},
               "--self-check", "m.sv")
    assert "0 drivers missing from the index, 0 in the index only" in d.build_output
    q = d("drivers", "m.q")
    assert "m.sv:5: always_ff" in q and "m.sv:6" not in q
    r = d("drivers", "m.r")
    assert "data: .a" in r and ".b" not in r and "ctrl" not in r
    assert "2 if-branches left out: their condition is constant" in d("status")
    assert "no references" in d.fails("refs", "m.b")


def test_condition_made_false_by_a_parameter_operand(design):
    # CVA6 cva6_ptw: `if ((x || y) && Cfg.RVH)` with RVH = 0 is dead code for slang
    d = design({"m.sv": "package p; typedef struct packed { bit RVH; bit S; } cfg_t; endpackage\n"
                        "module m #(parameter p::cfg_t C = '{RVH: 1'b0, S: 1'b1})\n"
                        "  (input logic a, input logic b, input logic s, output logic y,\n"
                        "   output logic z, output logic w);\n"
                        "  always_comb begin\n    y = a;\n"
                        "    if ((s || a) && C.RVH) y = b;\n"
                        "    z = a;\n    if (s || !C.RVH) z = b;\n"
                        "    w = a;\n    if (s && C.S) w = b;\n  end\nendmodule\n"},
               "--self-check", "m.sv")
    assert "0 drivers missing from the index, 0 in the index only" in d.build_output
    assert "m.sv:7" not in d("drivers", "m.y")
    z = d("drivers", "m.z")
    assert "m.sv:9: always_comb" in z and "ctrl" not in z  # always taken: s decides nothing
    w = d("drivers", "m.w")
    assert "m.sv:11: always_comb" in w and "    ctrl: .s" in w


def test_increment_and_compound_assignment_are_writes(design):
    # CVA6: counters written only by `cnt++` had no driver
    d = design({"m.sv": "module m(input logic clk, input logic [3:0] a, output int n,\n"
                        "         output logic [3:0] acc);\n"
                        "  always @(posedge clk) begin\n    n++;\n    acc += a;\n"
                        "    if (a[0]) --n;\n  end\nendmodule\n"}, "--self-check", "m.sv")
    assert "0 drivers missing from the index, 0 in the index only" in d.build_output
    n = d("drivers", "m.n")
    assert "m.sv:4: always @(posedge clk): n++;" in n and "m.sv:6" in n
    assert "    data: .n" in n and "    ctrl: .a[0]" in n
    acc = d("drivers", "m.acc")
    assert sorted(acc.split("data:")[1].split()[:2]) == [".a", ".acc"]


def test_task_and_function_side_effects_are_writes(design):
    # CVA6 instr_tracer: module variables written inside a task
    d = design({"m.sv": "module m(input logic clk, input logic [7:0] a, output logic [7:0] y);\n"
                        "  logic [7:0] shadow;\n  int calls;\n"
                        "  task automatic record(input logic [7:0] v);\n"
                        "    shadow = v;\n    calls++;\n  endtask\n"
                        "  function automatic logic [7:0] bump(logic [7:0] v);\n"
                        "    calls = calls + 1;\n    return v + 8'd1;\n  endfunction\n"
                        "  always @(posedge clk) record(a);\n"
                        "  assign y = bump(shadow);\nendmodule\n"}, "--self-check", "m.sv")
    assert "0 drivers missing from the index" in d.build_output
    shadow = d("drivers", "m.shadow")
    assert "m.sv:5: task: shadow = v;" in shadow
    calls = d("drivers", "m.calls")
    assert "m.sv:6: task: calls++;" in calls and "m.sv:9: function: calls = calls + 1;" in calls
    assert "  task record" in d("outline", "m")


def test_automatic_variables_and_initializers(design):
    # CVA6: `automatic logic x = expr;` inside always_comb, and variable initializers
    d = design({"m.sv": "module m(input logic [3:0] a, input logic [3:0] b, output logic [3:0] y);\n"
                        "  logic [3:0] init_v = 4'd3;\n"
                        "  always_comb begin\n    automatic logic [3:0] t = a & b;\n"
                        "    y = t | init_v;\n  end\nendmodule\n"}, "--self-check", "m.sv")
    assert "0 drivers missing from the index, 0 in the index only" in d.build_output
    assert sorted(d("drivers", "m.t").split("data:")[1].split()[:2]) == [".a", ".b"]
    assert "m.sv:2" in d("drivers", "m.init_v")
    assert "m.a" in d("fanin", "m.y")


def test_same_name_in_two_unnamed_blocks(design):
    # AXI axi_sim_mem: two `automatic logic x` in sibling unnamed blocks got one name, so a
    # printed name did not lead back to the signal it came from
    d = design({"m.sv": "module m(input logic a, input logic b, output logic y, output logic z);\n"
                        "  always_comb begin\n    automatic logic t;\n    t = a;\n    y = t;\n  end\n"
                        "  always_comb begin\n    automatic logic t;\n    t = b;\n    z = t;\n  end\n"
                        "endmodule\n"})
    names = sorted(r[0] for r in d.sql("SELECT rel FROM sym WHERE name='t'"))
    assert len(names) == 2 and len(set(names)) == 2
    y = d("fanin", "m.y")
    z = d("fanin", "m.z")
    assert "m.a" in y and "m.b" not in y
    assert "m.b" in z and "m.a" not in z
    for name in names:
        assert d("drivers", f"m.{name}").startswith(f"m.{name} ")


def test_queue_methods_write_the_queue(design):
    d = design({"m.sv": "module m(input logic clk, input logic [7:0] a, input logic en);\n"
                        "  logic [7:0] q [$];\n  logic [7:0] last;\n"
                        "  always @(posedge clk) begin\n    if (en) q.push_back(a);\n"
                        "    else last = q.pop_front();\n  end\nendmodule\n"})
    q = d("drivers", "m.q")
    assert "m.sv:5: always @(posedge clk): if (en) q.push_back(a);" in q
    assert "    data: .a" in q and "    ctrl: .en" in q
    assert "m.q" in d("fanin", "m.last")


def test_union_members_are_named_by_the_tightest_fit(design):
    d = design({"m.sv": "typedef union packed { logic [15:0] raw;\n"
                        "  struct packed { logic [7:0] hi; logic [7:0] lo; } b; } u_t;\n"
                        "module m(input logic [7:0] a, output u_t u);\n"
                        "  always_comb begin u = '0; u.b.hi = a; end\nendmodule\n"})
    assert d("drivers", "m.u.b.hi").startswith("m.u.b.hi ")
    assert d("drivers", "m.u.raw[15:8]").startswith("m.u.b.hi ")
    assert d("drivers", "m.u.raw").startswith("m.u ")


def test_slang_diagnostics_do_not_flood_the_terminal(tmp_path):
    # OpenTitan: thousands of diagnostic lines on stderr drowned the one-line build summary
    import subprocess
    import sys

    (tmp_path / "m.sv").write_text("module m(input logic a, output logic y);\n"
                                   "  assign y = nope1 & nope2;\n  assign q = 1;\n"
                                   "  sub u (.x(a));\nendmodule\n")
    r = subprocess.run([sys.executable, "-m", "slang_scope.cli", "build", "--db",
                        str(tmp_path / "i.db"), "m.sv", "--top", "m"],
                       cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0
    assert r.stderr == ""
    assert r.stdout.count("\n") <= 4 and "slang reported" in r.stdout
    assert "nope1" not in r.stdout


def test_build_says_when_nothing_was_elaborated(design):
    d = design({"m.sv": "module m(input a, output y); assign y = a; endmodule\n"},
               "m.sv", "--top", "nope")
    assert "indexed 0 instances" in d.build_output
    assert "warning: nothing was elaborated" in d.build_output
    assert "usable despite" not in d.build_output
    assert "'nope' is not a valid top-level module" in d("diags")
    assert "no signal matches" in d.fails("drivers", "m.y")
    # the declarations are still there
    assert "m.sv:1: module m" in d("def", "m")


def test_syntax_errors_leave_the_rest_usable(design):
    d = design({"m.sv": "module broken (input a, output y\n  assign y = a\nendmodule\n"
                        "module ok(input a, output y); assign y = a; endmodule\n"})
    assert "the index is usable despite the errors" in d.build_output
    assert "    data: .a" in d("drivers", "ok.y")
    assert d("diags", "--errors").count("error") >= 1


def test_package_only_and_empty_inputs(design):
    d = design({"p.sv": "package only_pkg; localparam int X = 1; endpackage\n", "e.sv": ""})
    assert "indexed 0 instances" in d.build_output
    assert "p.sv:1: localparam only_pkg::X  int = 1" in d("def", "X")
    assert d.run("tree")[0] == 0 and d.run("status")[0] == 0 and d.run("regs")[0] == 0


# ---------------------------------------------------------------- second agent trial
# An agent with only SKILL.md answered seven questions on OpenTitan correctly; these are
# the places where the tool made that harder than it had to be.


CTL = ("module m(input logic clk, input logic en, input logic [3:0] d, input logic [1:0] sel,\n"
       "         output logic [3:0] q, output logic [3:0] y);\n"
       "  logic [3:0] t;\n  always_ff @(posedge clk) if (en) t <= d;\n"
       "  assign q = t;\n  logic [3:0] arr [4];\n  always_comb begin arr = '{default: '0}; arr[sel] = d; end\n"
       "  assign y = arr[0];\n"
       "endmodule\n")


def test_path_marks_control_steps_and_can_leave_them_out(design):
    d = design({"m.sv": CTL})
    out = d("path", "m.en", "m.q")
    assert "  ?> m.t [reg]  (m.sv:4 always_ff)" in out
    assert "  -> m.q  (m.sv:5 assign)" in out
    assert "note: 1 steps marked ?> are control dependencies" in out
    err = d.fails("path", "--data-only", "m.en", "m.q")
    assert "no data-only path" in err and "try without --data-only" in err
    data = d("path", "--data-only", "m.d", "m.q")
    assert "?>" not in data and "  -> m.t [reg]" in data
    # an index is control too
    assert "  ?> m.arr" in d("path", "m.sel", "m.y")
    assert "no data-only path" in d.fails("path", "--data-only", "m.sel", "m.y")
    import json
    steps = json.loads(d("path", "--json", "m.en", "m.q"))["results"]
    assert [s.get("role") for s in steps] == [None, "control", "data"]


def test_cone_says_when_it_was_cut_and_limit_zero_means_all(design):
    n = 500
    body = "".join(f"  assign w[{i + 1}] = w[{i}] ^ a;\n" for i in range(n))
    d = design({"m.sv": f"module m(input logic a, output logic y);\n  logic w [{n + 1}];\n"
                        f"  assign w[0] = a;\n{body}  assign y = w[{n}];\nendmodule\n"})
    # --limit 0 used to keep a budget of 400 signals and end branches in [node limit]
    full = d("fanin", "m.y", "--depth", "2000", "--limit", "0")
    assert "[node limit]" not in full and "NOT complete" not in full
    assert "m.w[0]" in full and full.count("\n") > n


def test_binds_by_instance_path(bound):
    out = bound("binds", "top.u_c1")
    assert "top.u_c1.u_core_mon" in out and "top.u_c1.u_fa.u_mon" in out
    assert "top.u_c0" not in out
    one = bound("binds", "top.u_c1.u_fa")
    assert "-> 1 instances: top.u_c1.u_fa.u_mon" in one and "u_core_mon" not in one
    assert "full path of an instance" in bound.fails("binds", "top.nope")


def test_single_member_struct_is_named_down_to_the_member(design):
    # OpenTitan reg2hw.ctrl.tx.q: the tool said reg2hw.ctrl.tx, the source says .q
    d = design({"m.sv": "typedef struct packed { logic q; } bit_t;\n"
                        "typedef struct packed { bit_t tx; bit_t rx; logic [3:0] n; } ctrl_t;\n"
                        "module m(input ctrl_t c, output logic a, output logic [3:0] b);\n"
                        "  assign a = c.tx.q;\n  assign b = c.n;\nendmodule\n"})
    assert "    data: .c.tx.q" in d("drivers", "m.a")
    assert d("loads", "m.c.tx").startswith("m.c.tx.q ")
    assert d("loads", "m.c.tx.q").startswith("m.c.tx.q ")
    assert "    data: .c.n" in d("drivers", "m.b")
    assert d("loads", "m.c").startswith("m.c ")


def test_path_messages_name_the_selected_part(design):
    d = design({"m.sv": "typedef struct packed { logic a; logic b; } s_t;\n"
                        "module m(input s_t s, output logic y);\n  assign y = s.a;\nendmodule\n"})
    assert "between m.s.b and m.y" in d.fails("path", "m.s.b", "m.y")
