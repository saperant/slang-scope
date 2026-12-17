"""One construct at a time, on the language zoo (tests/fixtures/zoo).

Every expectation here was checked against the source by hand; the fixture also builds
without a slang diagnostic and agrees with slang's own driver analysis (test_invariants).
"""

import pytest


def sub(out: str, head: str) -> list[str]:
    """Names on the `head:` line that follows each result row."""
    names = []
    for line in out.splitlines():
        if line.strip().startswith(head + ":"):
            names.extend(line.split(":", 1)[1].split())
    return names


def rows(out: str) -> list[str]:
    return [ln for ln in out.splitlines()[1:] if ln and not ln.startswith((" ", "(", "legend"))]


def test_builds_clean(zoo):
    assert "22 instances (15 elaborations) of top zoo_top" in zoo.build_output
    assert "slang reported 0 errors, 0 warnings" in zoo.build_output
    assert zoo("diags").strip() == "(no slang diagnostics)"


def test_tree_has_every_kind_of_instance(zoo):
    tree = zoo("tree", "--depth", "9")
    for line in (
        "  gen_pipe[2].u_reg  z_reg  [W=8 RST=8'd2]",
        "  bus  stream_if  [W=8]",
        "  lanes[0..1]  stream_if  x2  [W=8]",
        "  gen_lane[0..1].u_dst  z_dst  x2",
        "  u_lat[0..1]  z_latch  x2",
        "    u_prog  z_prog  (bind)",
        "  u_ptype  z_param_type  [N=2]",
        "  u_sb  z_scoreboard  (bind)",
    ):
        assert line in tree.splitlines(), line


def test_generate_if_and_case_take_the_live_branch(zoo):
    assert rows(zoo("drivers", "zoo_top.mixed")) == [
        "zoo_top.sv:45: assign: assign mixed = pipe_o ^ seed_i;"]
    assert rows(zoo("drivers", "zoo_top.moded")) == [
        "zoo_top.sv:52: assign: 2: begin : gen_mode assign moded = mixed << 1; end"]


def test_generate_for_with_unpacked_array_elements(zoo):
    assert rows(zoo("drivers", "zoo_top.stage[2]")) == [
        "zoo_top.sv:38: port .q(stage[g+1]) of zoo_top.gen_pipe[1].u_reg"]
    assert len(rows(zoo("drivers", "zoo_top.stage"))) == 4
    path = zoo("path", "zoo_top.cmd_i", "zoo_top.pipe_o")
    regs = [ln for ln in path.splitlines() if "[reg]" in ln]
    assert [ln.split()[1] for ln in regs] == [
        f"zoo_top.gen_pipe[{n}].u_reg.q" for n in range(3)]
    # the generate-local signal and a reference into the generate block
    assert sub(zoo("drivers", "zoo_top.first_en"), "data") == [".gen_pipe[0].en"]
    assert sub(zoo("drivers", "zoo_top.gen_pipe[1].en"), "data") == [".go_i"]


def test_package_function_and_struct_fields(zoo):
    out = zoo("drivers", "zoo_top.alu_o")
    assert sorted(sub(out, "data")) == [".cmd_i.a", ".cmd_i.b", ".cmd_i.op"]
    assert zoo("def", "alu").strip() == "zoo_pkg.sv:19: function zoo_pkg::alu  logic[7:0]"
    assert zoo("def", "OpXor").strip() == "zoo_pkg.sv:4: enum zoo_pkg::OpXor  zoo_pkg::op_e = 2'b11"
    assert "zoo_top.sv:30: read  assign alu_o = alu(cmd_i.op, cmd_i.a, cmd_i.b);" in zoo(
        "refs", "zoo_pkg::alu")
    assert "typedef addr_t  logic[3:0]  :3" in zoo("outline", "zoo_pkg")


def test_interface_instance_modports_and_function(zoo):
    assert rows(zoo("drivers", "zoo_top.bus.valid")) == ["zoo_leaf.sv:43: assign: assign s.valid = go;"]
    assert sub(zoo("drivers", "zoo_top.bus.data"), "data") == ["zoo_top.u_src.seed"]
    # a function of the interface, imported through the modport, reads interface signals
    assert sorted(sub(zoo("drivers", "zoo_top.u_dst.busy"), "data")) == [
        "zoo_top.bus.ready", "zoo_top.bus.valid"]
    # the clock comes through the interface
    got = zoo("drivers", "--clocks", "zoo_top.u_dst.got")
    assert sub(got, "data") == ["zoo_top.bus.data"]
    assert sub(got, "ctrl") == ["zoo_top.bus.fire"]
    assert sub(got, "clock") == ["zoo_top.bus.clk"]
    assert "  interface s  stream_if.dst  <= zoo_top.bus" in zoo("show", "zoo_top.u_dst")


def test_interface_array_elements_stay_apart(zoo):
    for n in (0, 1):
        assert sub(zoo("drivers", f"zoo_top.gen_lane[{n}].u_dst.got"), "data") == [
            f"zoo_top.lanes[{n}].data"]
        assert sub(zoo("drivers", f"zoo_top.lanes[{n}].data"), "data") == [
            f"zoo_top.gen_lane[{n}].u_src.seed"]
    assert "  interface s  stream_if.dst  <= zoo_top.lanes[1]" in zoo(
        "show", "zoo_top.gen_lane[1].u_dst")
    assert "zoo_top.gen_lane[0]" not in zoo("fanin", "zoo_top.lane_got[1]", "--depth", "9")


def test_generic_interface_port(zoo):
    assert "  interface tap  interface  <= zoo_top.bus" in zoo("show", "zoo_top.u_tap")
    assert sub(zoo("drivers", "zoo_top.u_tap.seen"), "data") == ["zoo_top.bus.valid"]
    assert "zoo_top.u_tap.seen" in sub(zoo("loads", "zoo_top.bus.valid"), "drives")


def test_instance_array_splits_the_bus(zoo):
    assert rows(zoo("drivers", "zoo_top.lat_q[1]")) == [
        "zoo_top.sv:72: port .q(lat_q) of zoo_top.u_lat[1]"]
    assert sub(zoo("drivers", "zoo_top.u_lat[0].d"), "data") == ["zoo_top.seed_i[0]"]
    assert sub(zoo("drivers", "zoo_top.u_lat[1].d"), "data") == ["zoo_top.seed_i[1]"]
    assert rows(zoo("drivers", "zoo_top.u_lat[1].q")) == [
        "zoo_leaf.sv:16: always_latch: always_latch if (g) q = d;"]
    # one port, one bit each: both go to the same wire
    assert sub(zoo("drivers", "zoo_top.u_lat[1].g"), "data") == ["zoo_top.go_i"]


def test_wildcard_connection(zoo):
    assert rows(zoo("drivers", "zoo_top.u_mem.we")) == ["zoo_top.sv:80: port .we(.*) of zoo_top.u_mem"]
    assert sub(zoo("drivers", "zoo_top.u_mem.waddr"), "data") == ["zoo_top.waddr"]
    assert sub(zoo("drivers", "zoo_top.rdata"), "data") == ["zoo_top.u_mem.rdata"]


def test_memory(zoo):
    out = zoo("drivers", "zoo_top.u_mem.mem")
    assert sub(out, "data") == [".wdata"] and sorted(sub(out, "ctrl")) == [".waddr", ".we"]
    assert "zoo_leaf.sv:80: initial: for (int i = 0; i < 2**AW; i++) mem[i] = '0;" in out
    assert sorted(sub(zoo("drivers", "zoo_top.u_mem.rdata"), "data")) == [".mem", ".raddr"]


def test_union_and_unpacked_struct(zoo):
    hi = zoo("drivers", "zoo_top.word.bytes.hi")
    assert hi.startswith("zoo_top.word.bytes.hi ")
    assert rows(hi) == ["zoo_top.sv:87: always_comb: word.raw = '0;",
                        "zoo_top.sv:88: always_comb: word.bytes.hi = lane_got[0];"]
    lo = zoo("drivers", "zoo_top.word.bytes.lo")
    assert sub(lo, "data") == [".lane_got[1]"]
    # the other view of the same bits
    assert sub(zoo("drivers", "zoo_top.word.raw[7:0]"), "data") == [".lane_got[1]"]
    assert rows(zoo("drivers", "zoo_top.beat.data[1]")) == [
        "zoo_top.sv:92: always_comb: beat.data[1] = `ZOO_CAT(lat_q, 6'd0);"]
    assert sub(zoo("drivers", "zoo_top.beat.valid"), "data") == [".seen"]
    assert sorted(sub(zoo("drivers", "zoo_top.word_o"), "data")) == [
        ".beat.data[0]", ".beat.data[1]", ".word"]
    assert "zoo_top.sv:92: use " in zoo("macros", "ZOO_CAT")


def test_type_parameter(zoo):
    show = zoo("show", "zoo_top.u_ptype")
    assert "  param T = logic[3:0]" in show and "  in    in_i  logic[1:0][3:0]" in show
    out = zoo("drivers", "zoo_top.u_ptype.out_o")
    assert sorted(sub(out, "data")) == [".in_i", ".out_o"]
    # a concatenation of selects maps bit for bit
    assert sub(zoo("drivers", "zoo_top.u_ptype.in_i[1]"), "data") == ["zoo_top.seed_i[7:4]"]
    assert sub(zoo("drivers", "zoo_top.u_ptype.in_i[0]"), "data") == ["zoo_top.seed_i[3:0]"]


def test_tristate_and_inout(zoo):
    pad = zoo("drivers", "zoo_top.u_tri.pad")
    assert "zoo_leaf.sv:20: assign: assign pad = oe ? d : 1'bz;" in pad
    assert sub(pad, "ctrl") == [".oe"] and ".d" in sub(pad, "data")
    # an inout goes both ways
    assert "zoo_top.sv:102: port .pad(pad_io) of zoo_top.u_tri" in pad
    assert sub(zoo("drivers", "zoo_top.pad_io"), "data") == ["zoo_top.u_tri.pad"]
    assert sub(zoo("loads", "zoo_top.pad_io"), "drives") == ["zoo_top.u_tri.pad"]
    assert "zoo_top.misc_o" in zoo("fanout", "zoo_top.pad_io")


def test_gates_and_udp(zoo):
    assert rows(zoo("drivers", "zoo_top.u_gates.t")) == ["zoo_leaf.sv:36: gate: and g_and (t, a, b);"]
    assert sub(zoo("drivers", "zoo_top.u_gates.n"), "data") == [".t"]
    assert sub(zoo("drivers", "zoo_top.u_gates.y"), "data") == [".t", ".s"]
    assert sub(zoo("drivers", "zoo_top.u_gates.m"), "data") == [".s", ".a", ".b"]
    assert sub(zoo("drivers", "zoo_top.gate_o[2]"), "data") == ["zoo_top.u_gates.m"]
    assert "4 continuous assignments / gates" in zoo("outline", "z_gates")


def test_task_output_inside_and_casez(zoo):
    assert sub(zoo("drivers", "zoo_top.sel"), "data") == [".seed_i"]
    hit = zoo("drivers", "zoo_top.hit")
    assert len(rows(hit)) == 4
    assert sorted(set(sub(hit, "ctrl"))) == [".seed_i", ".sel"]
    assert sorted(set(sub(hit, "data"))) == [".busy", ".hit", ".lane_busy"]


def test_hierarchical_references(zoo):
    assert sorted(sub(zoo("drivers", "zoo_top.misc_o"), "data")) == [
        ".first_en", ".hit", ".rd", ".seen"]


def test_escaped_identifier_implicit_net_and_delay(zoo):
    for name in ("zoo_top.esc$out", "zoo_top.\\esc$out"):
        out = zoo("drivers", name)
        assert out.startswith("zoo_top.esc$out  out port logic[7:0]")
        assert sub(out, "data") == [".delayed"]
    assert sub(zoo("drivers", "zoo_top.delayed"), "data") == [".mem_o"]
    imp = zoo("drivers", "zoo_top.implicit_w")
    assert imp.startswith("zoo_top.implicit_w  net logic") and sub(imp, "data") == [".go_i"]


def test_initial_increment_and_final(zoo):
    assert rows(zoo("drivers", "zoo_top.ticks")) == [
        "zoo_top.sv:136: initial: initial ticks = 0;",
        "zoo_top.sv:137: always @(posedge clk): always @(posedge clk) ticks++;"]
    outline = zoo("outline", "zoo_top")
    assert "  final :138-138" in outline.splitlines()
    assert "writes: \n" not in outline + "\n"


def test_concurrent_assertion_reads_through_the_interface(zoo):
    out = zoo("asserts", "zoo_top")
    assert "zoo_top.sv:139: assert @(posedge clk) in zoo_top: a_go:" in out
    assert "    reads: zoo_top.go_i zoo_top.bus.valid" in out
    assert "    disable: zoo_top.rst_n" in out
    assert any("zoo_top.sv:139: assert" in r for r in rows(zoo("loads", "zoo_top.bus.valid")))


def test_bound_scoreboard_with_queue_class_and_covergroup(zoo):
    binds = zoo("binds")
    assert "zoo_tb.sv:33: bind zoo_top  z_scoreboard u_sb  -> 1 instances: zoo_top.u_sb" in binds
    assert "zoo_tb.sv:34: bind z_mem  z_prog u_prog  -> 1 instances: zoo_top.u_mem.u_prog" in binds
    # a queue is written by its methods
    q = zoo("drivers", "zoo_top.u_sb.q")
    assert rows(q) == ["zoo_tb.sv:26: always @(posedge clk): q.push_back(got);"]
    assert sub(q, "data") == [".got"] and sub(q, "ctrl") == [".valid"]
    # the bind connects an interface signal
    assert sub(zoo("drivers", "zoo_top.u_sb.valid"), "data") == ["zoo_top.bus.fire"]
    outline = zoo("outline", "z_scoreboard")
    assert "set_inst_name" not in outline and "None" not in outline
    assert "  always @(posedge clk) :24-29  writes: q n_seen" in outline
    path = zoo("path", "zoo_top.seed_i", "zoo_top.u_sb.q")
    assert "(zoo_tb.sv:33 bind port .got(got_o) of zoo_top.u_sb)" in path
    assert "no data-flow path" in zoo.fails("path", "--no-binds", "zoo_top.seed_i", "zoo_top.u_sb.q")


def test_checker_assertion_is_seen_from_where_it_is_instantiated(zoo):
    out = zoo("asserts", "zoo_top.u_sb")
    assert "zoo_tb.sv:3: assert @(posedge clk) in zoo_top.u_sb: a_imp:" in out
    assert "    reads: zoo_top.u_sb.valid zoo_top.u_sb.got" in out


def test_program_bound_into_a_leaf(zoo):
    assert "bound by `bind z_mem` at zoo_tb.sv:34" in zoo("show", "zoo_top.u_mem.u_prog")
    assert sub(zoo("drivers", "zoo_top.u_mem.u_prog.last"), "data") == [".obs"]
    assert sub(zoo("drivers", "zoo_top.u_mem.u_prog.obs"), "data") == ["zoo_top.u_mem.rdata"]
    loads = zoo("loads", "zoo_top.u_mem.rdata")
    assert "zoo_tb.sv:34: bind port .obs(rdata) of zoo_top.u_mem.u_prog" in loads
    assert "bind port" not in zoo("loads", "--no-binds", "zoo_top.u_mem.rdata")


def test_interface_outline(zoo):
    out = zoo("outline", "stream_if")
    assert "zoo_if.sv:1: interface stream_if  lines 1-24  (3 instances)" in out
    assert "  function busy  logic  :17" in out and "  task clear    :21" in out


@pytest.mark.parametrize("src,dst,through", [
    ("zoo_top.cmd_i", "zoo_top.word_o", "zoo_top.lat_q"),
    ("zoo_top.seed_i", "zoo_top.ptype_o", "zoo_top.u_ptype.out_o"),
    ("zoo_top.go_i", "zoo_top.misc_o", None),
    ("zoo_top.addr_i", "zoo_top.esc$out", "zoo_top.u_mem.mem"),
    ("zoo_top.seed_i", "zoo_top.gate_o", "zoo_top.u_gates.t"),
])
def test_paths_across_the_zoo(zoo, src, dst, through):
    code, out, err = zoo.run("path", src, dst)
    if through is None or through in out:
        assert code == 0, err
    else:
        # the shortest path may take another way: the signal must still be in the cone
        assert through in zoo("fanin", dst, "--depth", "30", "--through-regs", "--limit", "0")
