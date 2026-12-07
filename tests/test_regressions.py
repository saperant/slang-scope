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
    assert d.sql("SELECT count(*) FROM ctx") == [["2"]]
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
