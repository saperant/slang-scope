"""Index contents and the structural queries, on the fixture design."""

import json


def test_build_reports_what_it_indexed(soc):
    assert "indexed 17 instances (7 elaborations) of top soc_top" in soc.build_output
    assert "0 errors" in soc.build_output


def test_status(soc):
    out = soc("status")
    assert "tops: soc_top" in out
    assert "instances 17" in out
    assert "black boxes (unknown modules): 1 instantiation sites: ext_ip x1" in out
    assert "not elaborated (outside every top): 1 definitions, e.g. unused" in out
    assert "STALE" not in out


def test_identical_instances_share_one_body(soc):
    # four channels and four fifos, but one elaboration of each
    assert soc.sql("SELECT count(*), count(DISTINCT body_id) FROM inst WHERE def_name='fifo'") \
        == [["4", "1"]]
    assert soc.sql("SELECT n_inst FROM body WHERE def_name='channel'") == [["4"]]


def test_tree_folds_identical_generate_siblings(soc):
    out = soc("tree")
    assert "  gen_chan[0..3].u_channel  channel  x4" in out
    assert "    u_fifo  fifo  [Width=8 Depth=2]" in out
    assert "  u_ext  ext_ip  (black box)" in out
    # nested instance below a module that only forwards an interface
    assert "  u_bridge  bridge\n    u_producer  producer" in out


def test_tree_depth_reports_what_is_below(soc):
    out = soc("tree", "--depth", "0")
    assert out.strip() == "soc_top  soc_top  (+16 below)"


def test_tree_of_subinstance(soc):
    assert soc("tree", "soc_top.u_bridge").splitlines() == [
        "soc_top.u_bridge  bridge", "  u_producer  producer"]


def test_def_finds_modules_symbols_and_macros(soc):
    assert "rtl/fifo.sv:1: module fifo  lines 1-36  (4 instances, 1 elaborations)" in soc(
        "def", "fifo")
    assert "rtl/fifo.sv:3: param fifo.Depth  int = 2" in soc("def", "Depth")
    assert "rtl/soc_pkg.sv:6: enum soc_pkg::StRun  soc_pkg::state_e = 2'b1" in soc("def", "StRun")
    assert "rtl/soc_pkg.sv:13: typedef soc_pkg::req_t" in soc("def", "req_t")
    assert "rtl/soc_pkg.sv:15: function soc_pkg::incr" in soc("def", "incr")
    assert "rtl/include/defs.svh:3: macro `DATA_W 8" in soc("def", "DATA_W")
    assert "rtl/unused.sv:1: module unused  lines 1-3  (not elaborated)" in soc("def", "unused")


def test_def_wildcard(soc):
    out = soc("def", "wr_*")
    assert "fifo.wr_ptr_q" in out


def test_def_unknown_name_suggests(soc):
    err = soc.fails("def", "wr_ptr")
    assert "nothing named 'wr_ptr'" in err and "wr_ptr_q" in err


def test_refs_with_roles(soc):
    out = soc("refs", "fifo.count_q")
    assert "rtl/fifo.sv:23: write count_q <= '0;" in out
    # a line that writes and reads is shown once, with both roles
    assert "rtl/fifo.sv:30: write+read count_q <= count_q + push_i - pop_i;" in out
    assert "rtl/fifo.sv:35: read  assign empty_o = (count_q == '0);" in out
    only_writes = soc("refs", "--role", "w", "fifo.count_q")
    assert "read" not in only_writes and only_writes.count("write") == 2


def test_refs_of_enum_value_typedef_function_and_module(soc):
    assert "rtl/channel.sv:19: ctrl  StRun: begin" in soc("refs", "soc_pkg::StRun")
    assert "rtl/channel.sv:6: type  input req_t req_i," in soc("refs", "soc_pkg::req_t")
    assert "rtl/channel.sv:39: port  .data_i (incr(req_i.data))," in soc("refs", "soc_pkg::incr")
    assert "rtl/channel.sv:35: inst  fifo u_fifo in channel  [Width=8 Depth=2]" in soc(
        "refs", "fifo")
    # one line for the generate loop, not one per iteration
    assert soc("refs", "channel").strip() == (
        "rtl/soc_top.sv:23: inst  channel gen_chan[0].u_channel in soc_top "
        "(+3 more from this line)")


def test_refs_through_interface_port(soc):
    out = soc("refs", "bus_if.data")
    assert "rtl/producer.sv:5: write assign bus.data = seed_i ^ 8'h5a;" in out
    assert "rtl/consumer.sv:9: read  if (bus.valid) result_o = bus.data;" in out


def test_insts_lists_paths_and_parameters(soc):
    out = soc("insts", "fifo")
    assert out.startswith("4 instances, 1 distinct elaborations")
    assert "rtl/channel.sv:35: soc_top.gen_chan[2].u_channel.u_fifo  fifo  [Width=8 Depth=2]" in out
    assert "soc_top.u_ext  ext_ip  (black box)" in soc("insts", "ext_ip")
    assert "defined but never instantiated" in soc.fails("insts", "unused")


def test_show_instance(soc):
    out = soc("show", "soc_top.gen_chan[1].u_channel.u_fifo")
    assert "module fifo  defined at rtl/fifo.sv:1" in out
    assert "shares its elaboration with 3 other instances" in out
    assert "instantiated at rtl/channel.sv:35" in out
    assert "  param Depth = 2  (set by instantiation)" in out
    assert "  in    data_i  logic[7:0]  <= incr(req_i.data)" in out
    assert "  out   empty_o  logic  <= empty" in out


def test_show_instance_with_interface_port(soc):
    out = soc("show", "soc_top.u_bridge.u_producer")
    assert "  interface bus  bus_if.master  <= soc_top.bus_b" in out


def test_show_signal(soc):
    out = soc("show", "soc_top.bus_b.data")
    assert "soc_top.bus_b.data  var logic[7:0]  in bus_if, declared rtl/bus_if.sv:6" in out
    assert "drivers: 1, loads: 1" in out


def test_outline_module_package_and_file(soc):
    out = soc("outline", "channel")
    assert "rtl/channel.sv:1: module channel  lines 1-46  (4 instances)" in out
    assert "  in req_i  soc_pkg::req_t" in out
    assert "  always_comb :14-25  writes: state_d pop" in out
    assert "  always_ff @(posedge clk_i or negedge rst_ni) :27-30  writes: state_q" in out
    assert "  inst u_fifo  fifo  [Width=8 Depth=2]  :35" in out
    pkg = soc("outline", "soc_pkg")
    assert "  enum StDone = 2'b10  soc_pkg::state_e  :7" in pkg
    assert "  localparam NumChannels = 32'd4" in pkg
    assert soc("outline", "rtl/fifo.sv") == soc("outline", "fifo")
    assert "was not elaborated" in soc("outline", "unused")


def test_macros_and_includes(soc):
    out = soc("macros", "FF")
    assert "rtl/include/defs.svh:4: define `FF(q, d, clk) always_ff @(posedge clk) q <= d;" in out
    assert "rtl/soc_top.sv:43: use    `FF(sum_q, sum_w, clk_i)" in out
    assert "rtl/soc_top.sv:1: includes defs.svh" in soc("includes", "defs.svh")


def test_files(soc):
    out = soc("files")
    assert "rtl/fifo.sv  fifo" in out and "rtl/include/defs.svh" in out
    assert soc("files", "*pkg*").strip() == "rtl/soc_pkg.sv  soc_pkg"


def test_limit_says_how_much_was_cut(soc):
    out = soc("refs", "--limit", "2", "fifo.count_q")
    assert out.count("\n") == 3
    assert "... +1 more (raise --limit or narrow the query)" in out


def test_json_output(soc):
    doc = json.loads(soc("insts", "--json", "--limit", "1", "fifo"))
    assert doc["truncated"] == 3
    row = doc["results"][0]
    assert row["path"] == "soc_top.gen_chan[0].u_channel.u_fifo"
    assert row["params"] == {"Width": "8", "Depth": "2"}
    assert row["file"] == "rtl/channel.sv" and row["line"] == 35


def test_sql_and_schema(soc):
    assert soc.sql("SELECT name FROM def WHERE kind='interface'") == [["bus_if"]]
    assert "CREATE TABLE access" in soc("schema")
    assert "SQL error" in soc.fails("sql", "SELECT nope FROM inst")
    # the index is opened read-only
    assert "SQL error" in soc.fails("sql", "DELETE FROM inst")


def test_ambiguous_signal_lists_candidates(soc):
    err = soc.fails("drivers", "seed_i")
    assert "'seed_i' is ambiguous" in err
    assert "soc_top.u_producer.seed_i" in err and "soc_top.seed_i" in err


def test_missing_index_is_explained(tmp_path):
    from conftest import Scope

    err = Scope(tmp_path, tmp_path / "none.db").fails("status")
    assert "no index at" in err and "slang-scope build" in err


def test_stale_index_is_reported(design, tmp_path):
    d = design({"a.sv": "module a(input logic x, output logic y); assign y = x; endmodule\n"})
    assert "STALE" not in d("status")
    (tmp_path / "a.sv").write_text("module a(input logic x, output logic y);\n"
                                   "  assign y = ~x;\nendmodule\n")
    assert "STALE: sources changed since the build" in d("status")
    code, _, err = d.run("drivers", "a.y")
    assert code == 0 and "index is stale" in err
