"""cdc, check and fsm: clock and reset domain crossings, structural findings, state machines."""

import json

from slang_scope import Design


def rows(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln and not ln.startswith(("note:", "legend:"))]


def test_cdc_lists_each_crossing_with_how_it_is_made(cdc):
    out = cdc("cdc")
    kinds = {ln.split()[0]: ln for ln in rows(out) if "<-" in ln}
    # a two-flop synchronizer in its own module, and one written as a shift register
    assert "[sync]" in kinds["cdc_top.u_sync.meta_q"]
    assert "<- cdc_top.req_a_q via .d_i" in kinds["cdc_top.u_sync.meta_q"]
    assert "[sync]" in kinds["cdc_top.u_sh.sh_q"]
    # one flop and nothing behind it
    assert "[1-flop]" in kinds["cdc_top.one_q"]
    # two signals of the other domain meet in an AND; data behind an enable
    assert "[logic]" in kinds["cdc_top.flag_q"]
    assert "[logic]" in kinds["cdc_top.b_q"] and "<- cdc_top.a_q" in kinds["cdc_top.b_q"]
    # the second flop of a synchronizer is in its own domain: not a crossing
    assert "cdc_top.u_sync.q_o" not in kinds
    assert "clock cdc_top.clk_a -> cdc_top.clk_b" in kinds["cdc_top.one_q"]
    assert "cdc_top.clk_a -> cdc_top.clk_b: 5 registers (2 logic, 1 1-flop, 2 sync)" in out


def test_cdc_follows_a_crossing_through_combinational_logic(cdc):
    """st_q is loaded from st_d, which a case computes from the synchronized request."""
    out = cdc("cdc")
    line = next(ln for ln in out.splitlines() if ln.startswith("cdc_top.st_q "))
    assert "<- cdc_top.u_sync.q_o via .st_d  [logic]" in line
    assert "clock cdc_top.clk_b -> cdc_top.clk_a" in line


def test_a_gated_clock_is_its_own_domain_and_the_output_says_so(cdc):
    out = cdc("cdc")
    assert "cdc_top.norst_q  <- cdc_top.b_q  [1-flop]  clock cdc_top.clk_b -> cdc_top.gclk" in out
    assert "a gated or divided clock is its own domain" in out


def test_cdc_unsynced_and_scope(cdc):
    out = cdc("cdc", "--unsynced")
    assert "[sync]" not in "\n".join(rows(out)) and "cdc_top.one_q" in out
    # below one instance only
    sub = rows(cdc("cdc", "cdc_top.u_sync"))
    assert [ln.split()[0] for ln in sub if "<-" in ln] == ["cdc_top.u_sync.meta_q"]
    assert "no instance or module matches" in cdc.fails("cdc", "nope")


def test_cdc_reports_nothing_in_a_single_clock_design(soc):
    assert "(no clock domain crossing here" in soc("cdc")


def test_reset_domain_crossings(cdc):
    out = cdc("cdc", "--resets")
    # b_q is reset by rst_bn; b2_q copies it and has no reset
    assert ("cdc_top.b2_q  <- cdc_top.b_q  [reset]  reset cdc_top.rst_bn -> "
            "(no asynchronous reset)") in out
    # two different resets
    assert "cdc_top.b_q  <- cdc_top.a_q  [reset]  reset cdc_top.rst_an -> cdc_top.rst_bn" in out
    # same reset on both sides: nothing to report
    assert not any(ln.startswith("cdc_top.u_sync.q_o") for ln in out.splitlines())


def test_cdc_json_and_python(cdc, monkeypatch):
    doc = json.loads(cdc("cdc", "--json", "--limit", "0"))
    one = next(r for r in doc["results"] if r["signal"] == "cdc_top.one_q")
    assert one["kind"] == "1-flop" and one["source"] == "cdc_top.req_a_q"
    assert one["src_domain"] == "cdc_top.clk_a" and one["dst_domain"] == "cdc_top.clk_b"
    monkeypatch.chdir(cdc.cwd)
    d = Design.open(str(cdc.db))
    got = {c.signal.path: c for c in d.crossings()}
    assert got["cdc_top.u_sh.sh_q"].kind == "sync"
    assert got["cdc_top.flag_q"].source.path == "cdc_top.req_a_q"
    assert {c.kind for c in d.crossings(resets=True)} == {"reset"}
    assert [c.signal.path for c in d.crossings("cdc_top.u_sh")] == ["cdc_top.u_sh.sh_q"]


def test_check_finds_one_of_each(cdc):
    out = cdc("check", "--limit", "0")
    assert "loop: cdc_top.l1: combinational loop through 2 signals\n    also: cdc_top.l2" in out
    assert ("multidriven: cdc_top.multi: assigned by 2 processes: always at cdc_top.sv:41, "
            "always at cdc_top.sv:42") in out
    assert "cdc_top.sv:19: undriven: cdc_top.nodrv: read but never driven" in out
    assert "floating: cdc_top.u_float.d_i: input d_i of sync2 is not connected" in out
    assert "noreset: cdc_top.one_q: flop x1 is never assigned a constant" in out
    assert "unread: cdc_top.dangling: driven but never read" in out
    assert "found: 1 loop, 1 multidriven, 1 undriven, 1 floating" in out


def test_check_does_not_cry_wolf(cdc):
    out = cdc("check", "--limit", "0")
    # y = 0; if (c) y = y | m; in one always_comb is an order of statements, not a loop
    assert "selfy" not in out
    # a flop with a reset value, and a memory
    assert "noreset: cdc_top.a_q" not in out and "noreset: cdc_top.mem" not in out
    # an output that the parent leaves open is not a floating input
    assert "u_float.q_o" not in out
    # read through a port, driven in another module
    assert "undriven: cdc_top.req_b" not in out


def test_check_only_and_json(cdc):
    out = cdc("check", "--only", "loop", "--only", "floating")
    assert [ln.split()[1] for ln in rows(out) if ln.startswith("cdc_top.sv")] == [
        "loop:", "floating:"]
    doc = json.loads(cdc("check", "--json", "--only", "multidriven"))
    assert [r["signal"] for r in doc["results"]] == ["cdc_top.multi"]


def test_check_caps_a_noisy_category_so_the_others_stay_visible(design):
    flops = "\n".join(f"  logic q{n}; always_ff @(posedge clk) q{n} <= d;" for n in range(30))
    d = design({"m.sv": "module m(input logic clk, input logic d, output logic y);\n"
                        f"{flops}\n  logic w;\n  assign y = w;\nendmodule\n"})
    out = d("check")
    assert "... +20 more noreset (`check --only noreset` lists them)" in out
    assert "undriven: m.w: read but never driven" in out
    assert len(rows(d("check", "--only", "noreset", "--limit", "0"))) == 31  # 30 + summary


def test_check_on_clean_designs(soc, zoo, bound):
    for scope in (soc, zoo, bound):
        out = scope("check", "--limit", "0")
        for category in ("loop:", "multidriven:", "undriven:", "floating:"):
            assert category not in out, out
    # a tri-state pad connects both ways through an inout port: a bus, not a loop
    assert "pad_io" not in zoo("check", "--only", "loop")


def test_a_loop_through_two_modules_is_found_and_a_flop_breaks_it(design):
    d = design({"m.sv": """
module inv(input logic a, output logic y); assign y = ~a; endmodule
module reg1(input logic clk, input logic a, output logic y);
  always_ff @(posedge clk) y <= a;
endmodule
module m(input logic clk, input logic en, output logic o, output logic p);
  logic a, b, c, e;
  inv u1 (.a(a), .y(b));
  assign a = b & en;
  reg1 u2 (.clk, .a(c), .y(e));
  assign c = ~e;
  assign o = a; assign p = c;
endmodule
"""})
    out = d("check", "--only", "loop")
    assert "loop: m.a: combinational loop through" in out
    assert "m.u1.a" in out and "m.u1.y" in out
    assert "m.c" not in out and "found: 1 loop" in out


def test_findings_are_reported_once_per_elaboration(design):
    d = design({"m.sv": """
module leaf(input logic a, output logic y); logic nd; assign y = a & nd; endmodule
module m(input logic [2:0] a, output logic [2:0] y);
  for (genvar i = 0; i < 3; i++) begin : g leaf u (.a(a[i]), .y(y[i])); end
endmodule
"""})
    out = d("check")
    assert out.count("undriven:") == 1
    assert "undriven: m.g[0].u.nd: read but never driven  (x3 instances)" in out


def test_fsm_of_a_two_process_machine(soc):
    out = soc("fsm")
    head, *body = rows(out)
    assert head == ("rtl/channel.sv:10: soc_top.gen_chan[0].u_channel.state_q  fsm, 3 states "
                    "(soc_pkg::state_e), next state in state_d, reset to StIdle  (x4 instances)")
    assert [" ".join(ln.split()) for ln in body] == [
        "StIdle -> StRun if req_i.valid (rtl/channel.sv:18)",
        "StRun -> StDone if empty (rtl/channel.sv:21)",
        "StDone (default) -> StIdle (rtl/channel.sv:23)",
    ]


def test_fsm_conditions_else_branches_and_nested_ifs(cdc):
    out = [" ".join(ln.split()) for ln in rows(cdc("fsm"))]
    assert out[0].startswith("cdc_top.sv:16: cdc_top.st_q fsm, 3 states (cdc_top.st_e)")
    assert out[1:] == [
        "Idle -> Send if en (cdc_top.sv:51)",
        "Send -> Wait if req_b && din[0] (cdc_top.sv:52)",
        "Send -> Idle if !(req_b && din[0]) && din[7] (cdc_top.sv:52)",
        "Wait -> Idle (cdc_top.sv:53)",
    ]


def test_fsm_with_localparam_states_in_one_process(design):
    """PicoRV32 style: no enum, one clocked process, a synchronous reset, case (1'b1)."""
    d = design({"m.sv": """
module m(input logic clk, input logic resetn, input logic go, s0, s1, output logic [1:0] st);
  localparam A = 2'd0, B = 2'd1, C = 2'd2;
  always @(posedge clk) begin
    case (st)
      A: (* parallel_case *) case (1'b1)
           s0: st <= B;
           s1: st <= C;
         endcase
      B: st <= A;
      C: if (go) st <= A;
    endcase
    if (!resetn) st <= A;
  end
endmodule
"""})
    out = [" ".join(ln.split()) for ln in rows(d("fsm"))]
    assert out == [
        "m.sv:2: m.st fsm, reset to A (if !resetn)",
        "A -> B if s0 (m.sv:7)",
        "A -> C if s1 (m.sv:8)",
        "B -> A (m.sv:10)",
        "C -> A if go (m.sv:11)",
    ]


def test_fsm_notes_states_that_are_never_entered(design):
    d = design({"m.sv": """
module m(input logic clk, input logic rst_n, input logic go, output logic busy);
  typedef enum logic [1:0] {Idle, Run, Done, Spare} st_e;
  st_e q, d;
  always_comb begin
    d = q;
    unique case (q)
      Idle: if (go) d = Run;
      Run:  d = Done;
      Done: d = Idle;
      default: d = Idle;
    endcase
  end
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) q <= Idle; else q <= d;
  assign busy = q != Idle;
endmodule
"""})
    out = d("fsm")
    assert "never entered: Spare" in out
    assert "Spare (default) -> Idle" in out


def test_a_registered_copy_of_a_state_is_not_a_machine(design):
    d = design({"m.sv": """
module m(input logic clk, input logic [7:0] a, output logic [7:0] cnt);
  typedef enum logic {X, Y} e_t;
  e_t in_q, copy_q;
  always_ff @(posedge clk) begin in_q <= e_t'(a[0]); copy_q <= in_q; cnt <= cnt + 8'd1; end
endmodule
"""})
    assert "(no state machine found here" in d("fsm")


def test_fsm_json_and_python(soc, monkeypatch):
    doc = json.loads(soc("fsm", "--json"))
    m = doc["results"][0]
    assert m["states"] == ["StIdle", "StRun", "StDone"] and m["reset"] == "StIdle"
    assert m["next"] == "state_d" and m["instances"] == 4
    assert m["transitions"][0] == {"from": "StIdle", "to": "StRun", "if": "req_i.valid",
                                   "file": "rtl/channel.sv", "line": 18}
    monkeypatch.chdir(soc.cwd)
    d = Design.open(str(soc.db))
    (sm,) = d.state_machines("soc_top.gen_chan[2].u_channel")
    assert sm.signal.path == "soc_top.gen_chan[2].u_channel.state_q"
    assert sm.next.name == "state_d" and sm.reset == "StIdle" and sm.instances == 1
    assert sm.transitions[1][:3] == ("StRun", "StDone", "empty")
    fs = d.findings("soc_top", only=["unread"])
    assert [(f.category, f.path) for f in fs] == [("unread", "soc_top.chan_state")]


def test_the_index_keeps_branch_and_constant_facts(soc):
    """What fsm and check read: which case item a flow is under, and constant right-hand
    sides."""
    assert soc.sql("SELECT DISTINCT f.value FROM flow f JOIN access a ON a.flow_id=f.id "
                   "JOIN sym s ON s.id=a.sym_id WHERE s.name='state_d' AND f.value NOT NULL "
                   "ORDER BY 1") == [["StDone"], ["StIdle"], ["StRun"]]
    kinds = soc.sql("SELECT c.kind, c.text FROM ctx c JOIN body b ON b.id=c.body_id "
                    "WHERE b.def_name='channel' ORDER BY c.id")
    assert ["case", "state_q"] in kinds and ["item", "StIdle"] in kinds
    assert ["default", ""] in kinds and ["else", ""] in kinds
