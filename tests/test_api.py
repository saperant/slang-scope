"""The Python interface, and the graph export for networkx."""

import json
import os

import networkx as nx
import pytest
from conftest import FIXTURES

from slang_scope import Design
from slang_scope.api import QueryError, SearchLimit


def open_in(scope):
    """Open an index from its source directory, so that file names are relative to it."""
    old = os.getcwd()
    os.chdir(scope.cwd)
    try:
        return Design.open(str(scope.db))
    finally:
        os.chdir(old)


@pytest.fixture(scope="module")
def d(soc):
    return open_in(soc)


@pytest.fixture(scope="module")
def bd(bound):
    return open_in(bound)


def test_build_and_open(tmp_path, monkeypatch):
    monkeypatch.chdir(FIXTURES / "soc")
    built = Design.build(["-f", "files.f", "--top", "soc_top"], str(tmp_path / "i.db"),
                         check=True)
    assert [t.path for t in built.tops] == ["soc_top"]
    assert built.info["tops"] == "soc_top" and "0 drivers missing" in built.info["selfcheck"]
    assert built.stale_files == []
    assert Design.open(str(tmp_path / "i.db")).tops == built.tops


def test_hierarchy(d):
    top = d.tops[0]
    assert top.parent is None and top.depth == 0 and top.module == "soc_top"
    names = [c.name for c in top.children]
    assert names[:4] == ["gen_chan[0].u_channel", "gen_chan[1].u_channel",
                         "gen_chan[2].u_channel", "gen_chan[3].u_channel"]
    assert "u_ext" in names
    fifo = d.instance("soc_top.gen_chan[2].u_channel.u_fifo")
    assert fifo.parent.path == "soc_top.gen_chan[2].u_channel"
    assert fifo.parent.parent == top
    assert fifo.depth == 2 and fifo.name == "u_fifo"
    assert (fifo.file, fifo.line) == ("rtl/channel.sv", 35)
    assert len(list(top.walk())) == 17
    assert [i.path for i in d.instances("fifo")] == [
        f"soc_top.gen_chan[{n}].u_channel.u_fifo" for n in range(4)]
    with pytest.raises(QueryError):
        d.instance("soc_top.nope")


def test_parameters_and_elaborations(d):
    fifo = d.instance("soc_top.gen_chan[0].u_channel.u_fifo")
    assert fifo.params == {"Width": "8", "Depth": "2"}
    assert fifo.overridden_params == {"Width": "8", "Depth": "2"}
    assert fifo.localparams == {"PtrW": "1"}
    assert d.tops[0].params == {"FifoDepth": "8"} and d.tops[0].overridden_params == {}
    other = d.instance("soc_top.gen_chan[3].u_channel.u_fifo")
    assert fifo.elaboration == other.elaboration and fifo != other


def test_ports_signals_and_connections(d):
    fifo = d.instance("soc_top.gen_chan[1].u_channel.u_fifo")
    assert [(p.name, p.direction, p.width) for p in fifo.ports] == [
        ("clk_i", "in", 1), ("rst_ni", "in", 1), ("push_i", "in", 1), ("data_i", "in", 8),
        ("pop_i", "in", 1), ("data_o", "out", 8), ("empty_o", "out", 1)]
    assert {s.name for s in fifo.signals} >= {"mem", "wr_ptr_q", "rd_ptr_q", "count_q"}
    assert fifo.connections["data_i"] == "incr(req_i.data)"
    assert fifo.connections["clk_i"] == "clk_i"
    mem = fifo.signal("mem")
    assert mem.kind == "var" and not mem.is_port and mem.width == 16
    assert (mem.file, mem.line) == ("rtl/fifo.sv", 15)
    assert mem.instance == fifo and mem.is_register


def test_interface_ports(d):
    prod = d.instance("soc_top.u_bridge.u_producer")
    assert prod.interface_ports == {"bus": ("soc_top.bus_b", "master")}


def test_black_box_and_modules(d):
    ext = d.instance("soc_top.u_ext")
    assert ext.is_black_box and ext.ports == [] and ext.definition is None
    assert ext.connections == {"clk_i": "clk_i", "din_i": "sum_q", "dout_o": "ext_o"}
    m = d.module("fifo")
    assert (m.kind, m.file, m.line, m.end_line) == ("module", "rtl/fifo.sv", 1, 36)
    assert (m.instance_count, m.elaboration_count) == (4, 1)
    assert d.module("unused").instance_count == 0
    assert {x.name for x in d.modules} >= {"soc_pkg", "bus_if", "soc_top"}


def test_signal_selects(d):
    req = d.signal("soc_top.req_i")
    assert req.width == 36 and req.bits is None and req.is_primary_input
    part = req.select("[1].data")
    assert part.path == "soc_top.req_i[1].data" and part.width == 8 and part.bits == (9, 16)
    assert part.whole == req and part.base_path == "soc_top.req_i"
    assert d.signal("soc_top.req_i[1].data") == part
    with pytest.raises(QueryError):
        req.select("[7]")


def test_drivers_and_loads(d):
    steps = d.signal("fifo.mem").drivers()
    assert len(steps) == 1
    s = steps[0]
    assert (s.kind, s.file, s.line) == ("always_ff", "rtl/fifo.sv", 26)
    assert s.text == "mem[wr_ptr_q] <= data_i;"
    assert s.registered and s.clock == "posedge clk_i or negedge rst_ni"
    assert [x.name for x in s.data] == ["data_i"]
    assert sorted(x.name for x in s.control) == ["push_i", "rst_ni", "wr_ptr_q"]
    assert s.clocks == [] and not s.is_port and not s.widened
    assert s.instance.module == "fifo"
    with_clock = d.signal("fifo.mem").drivers(clocks=True)[0]
    assert [x.name for x in with_clock.clocks] == ["clk_i", "rst_ni"]

    port = d.signal("soc_top.result_a_o").drivers()[0]
    assert port.is_port and port.kind == "port"
    assert port.detail == ".result_o(result_a_o) of soc_top.u_consumer_a"
    assert [x.path for x in port.signals] == ["soc_top.u_consumer_a.result_o"]

    loads = d.signal("soc_top.bus_a.data").loads()
    assert [(x.kind, x.file) for x in loads] == [("always_comb", "rtl/consumer.sv")]
    assert loads[0].ends[0] == ("data", d.signal("soc_top.u_consumer_a.result_o"))
    bb = d.signal("soc_top.ext_o").drivers()[0]
    assert bb.kind == "blackbox" and bb.signals == []


def test_cones(d):
    items = list(d.signal("soc_top.result_b_o").fanin(depth=9))
    assert items[0].depth == 1 and items[0].signal.path == "soc_top.u_consumer_b.result_o"
    assert items[0].state == "expanded" and items[0].role == "data"
    states = {i.state for i in items}
    assert {"expanded", "reg", "const"} <= states
    regs = {i.signal.name for i in items if i.state == "reg"}
    assert "mem" in regs
    assert any(i.role == "control" and i.signal.path == "soc_top.bus_b.valid" for i in items)
    data_only = list(d.signal("soc_top.result_b_o").fanin(depth=9, data_only=True))
    assert all(i.role == "data" for i in data_only)
    out = [i for i in d.signal("soc_top.seed_i").fanout(depth=10, through_regs=True)]
    assert any(i.state == "output" and i.signal.path == "soc_top.sum_o" for i in out)
    assert any(i.state == "regthru" and i.signal.path == "soc_top.sum_q" for i in out)


def test_path(d):
    chain = d.path("soc_top.seed_i", "soc_top.sum_o")
    assert [s.path for s, _ in chain] == [
        "soc_top.seed_i", "soc_top.u_producer.seed_i", "soc_top.bus_a.data",
        "soc_top.u_consumer_a.result_o", "soc_top.result_a_o", "soc_top.sum_w",
        "soc_top.sum_q", "soc_top.sum_o"]
    assert chain[0][1] is None and chain[6][1].registered
    assert d.path("soc_top.gate_o", "soc_top.sum_o") is None
    # seed_i reaches sum_o only through bus_a
    assert d.path("soc_top.seed_i", "soc_top.sum_o",
                  avoid=[d.signal("soc_top.bus_a.data")]) is None
    longer = d.path("soc_top.req_i", "soc_top.sum_o", avoid=[d.signal("soc_top.bus_a.data")])
    assert "soc_top.bus_b.data" in [s.path for s, _ in longer]
    with pytest.raises(SearchLimit):
        d.tracer().path(d.signal("soc_top.seed_i")._n, d.signal("soc_top.sum_o")._n,
                        max_nodes=2)


def test_signals_by_pattern_and_sql(d):
    assert {s.path.rsplit(".", 1)[1] for s in d.signals("*_ptr_q")} == {"wr_ptr_q", "rd_ptr_q"}
    assert d.sql("SELECT count(*) FROM inst WHERE def_name=?", ("fifo",)) == [(4,)]


def test_binds_and_assertions(bd):
    bound = bd.binds()
    assert len(bound) == 9
    mon = bd.instance("top.u_c1.u_core_mon")
    assert mon.bind == "top.u_c1" and (mon.file, mon.line) == ("monitors.sv", 18)
    assert bd.instance("top.u_c1.u_fa").bind is None
    asserts = bd.assertions()
    assert {a.kind for a in asserts} == {"assert", "cover"}
    assert len(asserts) == 8  # two per fifo_mon instance
    a = bd.assertions("top.u_c0.u_fa")[0]
    assert a.kind == "assert" and a.clock == "posedge clk" and a.line == 6
    assert [s.path for s in a.signals] == ["top.u_c0.u_fa.u_mon.push",
                                           "top.u_c0.u_fa.u_mon.full"]
    assert [s.path for s in a.disable] == ["top.u_c0.u_fa.u_mon.rst_n"]
    assert bd.instance("top.u_c0.u_fa.u_mon").assertions[0] == a

    full = bd.signal("top.u_c1.u_fa.full")
    assert [s.bound for s in full.loads()] == [False, True, True]
    assert len(full.loads(binds=False)) == 1


def test_graph_matches_the_trace_commands(d):
    g = d.graph()
    assert isinstance(g, nx.MultiDiGraph)
    assert g.nodes["soc_top.sum_q"]["register"] is True
    assert g.nodes["soc_top.sum_w"]["register"] is False
    n = g.nodes["soc_top.gen_chan[0].u_channel.u_fifo.mem"]
    assert (n["module"], n["kind"], n["width"], n["file"], n["line"]) == (
        "fifo", "var", 16, "rtl/fifo.sv", 15)
    assert g.nodes["soc_top.seed_i"]["direction"] == "in"
    # the shortest path in the graph is the one `path` reports
    data = nx.subgraph_view(g, filter_edge=lambda u, v, k: g[u][v][k]["role"] != "clock")
    assert nx.shortest_path(data, "soc_top.seed_i", "soc_top.sum_o") == [
        s.path for s, _ in d.path("soc_top.seed_i", "soc_top.sum_o")]
    assert not nx.has_path(g, "soc_top.gate_o", "soc_top.sum_o")
    # every edge agrees with loads() of its source
    for u, v, attrs in g.edges(data=True):
        ends = {(s.whole.path, r) for step in d.signal(u).loads() for r, s in step.ends}
        assert (v, attrs["role"]) in ends, (u, v, attrs)
    # and every load is an edge
    for inst in d.tops[0].walk():
        for sig in inst.signals:
            for step in sig.loads():
                for _role, other in step.ends:
                    assert g.has_edge(sig.path, other.whole.path)


def test_graph_of_a_subtree_keeps_its_boundary(d):
    g = d.graph("soc_top.u_bridge")
    inside = [n for n in g if n.startswith("soc_top.u_bridge.")]
    outside = [n for n in g if not n.startswith("soc_top.u_bridge.")]
    assert "soc_top.u_bridge.u_producer.seed_i" in inside
    # the interface it drives and the signal that feeds it are on the boundary
    assert "soc_top.bus_b.data" in outside and "soc_top.chan_data_o" in outside
    assert g.has_edge("soc_top.chan_data_o", "soc_top.u_bridge.seed_i")
    assert g.has_edge("soc_top.u_bridge.u_producer.seed_i", "soc_top.bus_b.data")
    assert len(g) < len(d.graph())


def test_graph_options(d, bd):
    assert "soc_top.clk_i" not in d.graph("soc_top.u_bridge")
    clocked = d.graph(clocks=True)
    assert any(a["role"] == "clock" for _, _, a in clocked.edges(data=True))
    assert not any(a["role"] == "clock" for _, _, a in d.graph().edges(data=True))
    with_bits = d.graph(bits=True)
    assert "soc_top.chan_data_o[2]" in with_bits and "soc_top.chan_data_o[2]" not in d.graph()
    assert any("u_mon" in n for n in bd.graph())
    assert not any("u_mon" in n or "u_core_mon" in n for n in bd.graph(binds=False))


def test_node_link_data_and_cli_export(d, soc):
    data = d.node_link("soc_top.u_bridge")
    g = nx.node_link_graph(data, edges="links")
    ref = d.graph("soc_top.u_bridge")
    assert set(g.nodes) == set(ref.nodes) and g.number_of_edges() == ref.number_of_edges()
    cli = json.loads(soc("graph", "--format", "json", "soc_top.u_bridge"))
    assert {n["id"] for n in cli["nodes"]} == set(ref.nodes)
    lines = soc("graph", "soc_top.u_bridge").splitlines()
    assert len(lines) == ref.number_of_edges()
    assert ("soc_top.u_bridge.u_producer.seed_i\tsoc_top.bus_b.data\tdata\tassign\t"
            "rtl/producer.sv:5") in lines
    assert "no instance at" in soc.fails("graph", "fifo")


def test_asserts_command(bound, soc):
    out = bound("asserts", "top.u_c1.u_fb")
    assert out.count("\n    reads:") == 2
    assert ("monitors.sv:6: assert @(posedge clk) in top.u_c1.u_fb.u_mon: a_no_overflow: "
            "assert property") in out
    assert "    reads: top.u_c1.u_fb.u_mon.push top.u_c1.u_fb.u_mon.full" in out
    assert "    disable: top.u_c1.u_fb.u_mon.rst_n" in out
    assert "(no assertions here)" in soc("asserts")
    doc = json.loads(bound("asserts", "--json", "--limit", "0"))
    assert len(doc["results"]) == 8 and doc["results"][0]["kind"] == "assert"


def test_registers_with_clock_and_reset(d):
    regs = d.registers("soc_top.gen_chan[0].u_channel")
    assert [(r.signal.name, r.kind, r.signal.width) for r in regs] == [
        ("state_q", "flop", 2), ("wr_ptr_q", "flop", 1), ("rd_ptr_q", "flop", 1),
        ("count_q", "flop", 2), ("mem", "flop", 16)]
    r = regs[1]
    assert r.event == "posedge clk_i or negedge rst_ni"
    assert [s.path for s in r.clocks] == ["soc_top.gen_chan[0].u_channel.u_fifo.clk_i"]
    assert [s.path for s in r.async_resets] == ["soc_top.gen_chan[0].u_channel.u_fifo.rst_ni"]
    assert (r.file, r.line) == ("rtl/fifo.sv", 21)
    assert r.clocks[0].source().path == "soc_top.clk_i"
    assert r.async_resets[0].source().path == "soc_top.rst_ni"
    top = [r for r in d.registers() if r.signal.path == "soc_top.sum_q"][0]
    assert top.async_resets == () and [s.path for s in top.clocks] == ["soc_top.clk_i"]
    assert len(d.registers()) == 21
    assert d.instance("soc_top.u_bridge").registers == []
    # every register is a signal that says so itself
    assert all(r.signal.is_register for r in d.registers())


def test_source_stops_at_logic(d):
    assert d.signal("soc_top.u_consumer_a.result_o").source().path == "soc_top.u_consumer_a.result_o"
    assert d.signal("soc_top.sum_o").source().path == "soc_top.sum_q"
    assert d.signal("soc_top.clk_i").source().path == "soc_top.clk_i"


def test_regs_command(soc, zoo):
    out = soc("regs", "fifo", "--roots")
    assert ("soc_top.gen_chan[0].u_channel.u_fifo.count_q  flop x2  @(posedge clk_i or negedge "
            "rst_ni)  clock: soc_top.clk_i  async reset: soc_top.rst_ni  (rtl/fifo.sv:23)") in out
    assert "note: 4 instances match; showing those below soc_top.gen_chan[0].u_channel.u_fifo" in out
    assert "clock roots: soc_top.clk_i (4 registers, 20 bits)" in out
    assert "async reset roots: soc_top.rst_ni (4 registers, 20 bits)" in out
    assert "(no registers here)" in soc("regs", "soc_top.u_bridge")
    z = zoo("regs", "--roots", "--limit", "0")
    assert "zoo_top.u_lat[1].q  latch x1  (zoo_leaf.sv:16)" in z
    # the clock reaches these through an interface
    assert "zoo_top.gen_lane[1].u_dst.got  flop x8  @(posedge s.clk)  clock: zoo_top.clk  (zoo_leaf.sv:49)" in z
    assert "clock roots: zoo_top.clk (10 registers, 241 bits)" in z
    assert "u_sb" not in zoo("regs", "--no-binds", "--limit", "0")
    doc = json.loads(zoo("regs", "--json", "--limit", "0"))
    assert {r["kind"] for r in doc["results"]} == {"flop", "latch"}
