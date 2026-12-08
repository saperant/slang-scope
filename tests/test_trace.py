"""Signal tracing across the hierarchy, on the fixture design."""

import json


def test_drivers_of_register_separates_data_and_control(soc):
    out = soc("drivers", "fifo.mem")
    assert "rtl/fifo.sv:26: always_ff @(posedge clk_i or negedge rst_ni): mem[wr_ptr_q] <= data_i;" in out
    assert "    data: .data_i" in out
    # the write index and the enclosing conditions are control, not data
    ctrl = [ln for ln in out.splitlines() if ln.startswith("    ctrl:")][0].split()[1:]
    assert sorted(ctrl) == [".push_i", ".rst_ni", ".wr_ptr_q"]
    assert "4 instances share this elaboration of fifo" in out


def test_drivers_through_output_port_of_child(soc):
    out = soc("drivers", "soc_top.result_a_o")
    assert "rtl/soc_top.sv:37: port .result_o(result_a_o) of soc_top.u_consumer_a" in out
    assert "    data: soc_top.u_consumer_a.result_o" in out


def test_drivers_of_input_port_follow_the_parent_connection(soc):
    out = soc("drivers", "soc_top.gen_chan[2].u_channel.u_fifo.pop_i")
    assert "rtl/channel.sv:40: port .pop_i(pop) of soc_top.gen_chan[2].u_channel.u_fifo" in out
    assert "    data: soc_top.gen_chan[2].u_channel.pop" in out


def test_drivers_of_interface_signal_come_from_the_bound_module(soc):
    a = soc("drivers", "soc_top.bus_a.data")
    assert "rtl/producer.sv:5: assign: assign bus.data = seed_i ^ 8'h5a;" in a
    assert "    data: soc_top.u_producer.seed_i" in a
    # bus_b is driven by the producer nested in the bridge, which shares the elaboration of
    # soc_top.u_producer and reaches the interface through the bridge's own port
    b = soc("drivers", "soc_top.bus_b.data")
    assert "    data: soc_top.u_bridge.u_producer.seed_i" in b
    assert "soc_top.u_producer.seed_i" not in b


def test_loads_of_interface_signal(soc):
    out = soc("loads", "soc_top.bus_b.valid")
    assert "rtl/consumer.sv:9: always_comb: if (bus.valid) result_o = bus.data;" in out
    assert "    controls: soc_top.u_consumer_b.result_o" in out
    assert "u_consumer_a" not in out


def test_hierarchical_reference_into_shared_instance(soc):
    assert "    data: soc_top.gen_chan[3].u_channel.u_fifo.empty_o" in soc(
        "drivers", "soc_top.dbg_o")
    # seen from the referenced signal, only instance 3 feeds dbg_o
    assert "drives: soc_top.dbg_o" in soc("loads", "soc_top.gen_chan[3].u_channel.u_fifo.empty_o")
    assert "dbg_o" not in soc("loads", "soc_top.gen_chan[0].u_channel.u_fifo.empty_o")


def test_net_declaration_assignment_and_macro_process(soc):
    out = soc("drivers", "soc_top.sum_w")
    assert "rtl/soc_top.sv:41: assign: wire [7:0] sum_w = result_a_o + result_b_o;" in out
    assert "    data: .result_a_o .result_b_o" in out
    reg = soc("drivers", "soc_top.sum_q")
    assert "rtl/soc_top.sv:43: always_ff @(posedge clk_i): `FF(sum_q, sum_w, clk_i)" in reg


def test_gate_primitive(soc):
    out = soc("drivers", "soc_top.gate_o")
    assert "rtl/soc_top.sv:50: gate: and u_and (gate_o, seed_i[0], seed_i[1]);" in out
    assert "    data: .seed_i[0] .seed_i[1]" in out


def test_black_box_connections_are_reported_not_guessed(soc):
    out = soc("drivers", "soc_top.ext_o")
    assert "port .dout_o(ext_o) of soc_top.u_ext (unknown module, direction unknown)" in out
    assert ".dout_o(ext_o) of soc_top.u_ext" in soc("fanin", "soc_top.ext_o")


def test_primary_ports(soc):
    assert "(primary input)" in soc("drivers", "soc_top.seed_i")
    assert "(primary output)" in soc("loads", "soc_top.sum_o")


def test_bit_select_narrows_the_trace(soc):
    out = soc("loads", "soc_top.req_i[1].data[0]")
    assert "soc_top.gen_chan[1].u_channel.req_i" in out
    assert "gen_chan[0]" not in out and "gen_chan[2]" not in out
    assert soc("loads", "soc_top.seed_i[0]").count("port .seed_i") == 1  # not the bridge
    assert "gate" in soc("loads", "soc_top.seed_i[1]")
    assert "gate" not in soc("loads", "soc_top.seed_i[5]")


def test_clock_uses_are_separate(soc):
    plain = soc("loads", "fifo.clk_i")
    assert "(nothing reads it)" in plain
    assert "also clocks 7 assignments (add --clocks to list them)" in plain
    assert "    clocks: .wr_ptr_q" in soc("loads", "--clocks", "fifo.clk_i")


def test_fanin_crosses_interfaces_and_stops_at_registers(soc):
    out = soc("fanin", "soc_top.result_b_o", "--depth", "9")
    lines = out.splitlines()
    assert lines[1] == "  <- soc_top.u_consumer_b.result_o  (rtl/soc_top.sv:38 port)"
    assert "      <- soc_top.u_bridge.u_producer.seed_i  (rtl/producer.sv:5 assign)" in lines
    assert "    <? soc_top.bus_b.valid  (rtl/consumer.sv:9 always_comb)" in lines
    assert any("u_fifo.mem  [reg]" in ln for ln in lines)
    # nothing behind the register is listed
    assert "data_i" not in out
    deeper = soc("fanin", "soc_top.result_b_o", "--depth", "12", "--through-regs")
    assert "u_fifo.data_i" in deeper and "soc_top.req_i" in deeper


def test_fanin_depth_and_data_only(soc):
    out = soc("fanin", "soc_top.result_b_o", "--depth", "2")
    assert "soc_top.bus_b.data  [...]" in out
    assert "seed_i" not in out
    assert "bus_b.valid" in soc("fanin", "soc_top.result_b_o")
    assert "bus_b.valid" not in soc("fanin", "soc_top.result_b_o", "--data-only")


def test_fanout_reaches_primary_output_through_register(soc):
    out = soc("fanout", "soc_top.seed_i", "--through-regs", "--depth", "10")
    assert "soc_top.sum_q  [reg @(posedge clk_i)]  (rtl/soc_top.sv:43 always_ff)" in out
    assert "soc_top.sum_o  [primary output]" in out
    stopped = soc("fanout", "soc_top.seed_i", "--depth", "10")
    assert "soc_top.sum_q  [reg @(posedge clk_i)]" in stopped
    assert "soc_top.sum_o" not in stopped


def test_path(soc):
    out = soc("path", "soc_top.seed_i", "soc_top.sum_o").splitlines()
    assert out[0] == "soc_top.seed_i"
    assert out[-1].startswith("note: this is the shortest path")
    out = out[:-1]
    assert [ln.split()[1] for ln in out[1:]] == [
        "soc_top.u_producer.seed_i", "soc_top.bus_a.data", "soc_top.u_consumer_a.result_o",
        "soc_top.result_a_o", "soc_top.sum_w", "soc_top.sum_q", "soc_top.sum_o"]
    assert "soc_top.sum_q [reg]  (rtl/soc_top.sv:43 always_ff)" in out[6]


def test_path_reverse_and_missing(soc):
    out = soc("path", "soc_top.sum_o", "soc_top.seed_i")
    assert "showing the reverse direction" in out
    err = soc.fails("path", "soc_top.gate_o", "soc_top.sum_o")
    assert "no data-flow path between" in err


def test_path_search_is_bounded(soc):
    import pytest

    from slang_scope.core import Index
    from slang_scope.trace import SearchLimit, Tracer

    ix = Index(str(soc.db))
    a, _ = ix.one_signal("soc_top.seed_i")
    b, _ = ix.one_signal("soc_top.sum_o")
    with pytest.raises(SearchLimit):
        Tracer(ix).path(a, b, max_nodes=3)


def test_trace_json(soc):
    doc = json.loads(soc("drivers", "--json", "soc_top.sum_o"))
    row = doc["results"][0]
    assert row["kind"] == "assign" and row["file"] == "rtl/soc_top.sv" and row["line"] == 44
    assert row["ends"] == [{"role": "r", "signal": "soc_top.sum_q"}]


def test_unknown_signal(soc):
    err = soc.fails("drivers", "soc_top.nope")
    assert "no signal matches 'soc_top.nope'" in err
