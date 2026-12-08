"""diff: what changed between two indexes of a design."""

import json
import shutil

import pytest
from conftest import FIXTURES, Scope


@pytest.fixture
def two(tmp_path):
    """A copy of the soc fixture with an index of it as it is (base.db); edit(file, old,
    new) changes a source, and diff() rebuilds and compares with the base."""
    work = tmp_path / "soc"
    shutil.copytree(FIXTURES / "soc", work)
    scope = Scope(work, tmp_path / "new.db")
    base = tmp_path / "base.db"
    Scope(work, base)("build", "-f", "files.f", "--top", "soc_top")

    def edit(name: str, old: str, new: str) -> None:
        path = work / "rtl" / name
        text = path.read_text()
        assert old in text, old
        path.write_text(text.replace(old, new))

    def diff(*args: str) -> str:
        scope("build", "-f", "files.f", "--top", "soc_top")
        return scope("diff", str(base), *args)

    scope.edit, scope.diff, scope.base = edit, diff, base
    return scope


def test_no_difference_and_moved_lines(two):
    assert "(no structural difference" in two.diff()
    # comments and blank lines move every line of the file: still nothing
    two.edit("fifo.sv", "module fifo", "// a comment\n\n\nmodule fifo")
    two.edit("channel.sv", "  logic   pop;", "  logic   pop;   // trailing\n\n")
    assert "(no structural difference" in two.diff()


def test_a_parameter_override_and_what_follows_from_it(two):
    two.edit("channel.sv", ".Depth(2)", ".Depth(4)")
    out = two.diff()
    assert ("~param    soc_top.gen_chan[0].u_channel.u_fifo.Depth  2 -> 4  "
            "(and 3 more instances)") in out
    assert "u_fifo.count_q  var logic[1:0] -> var logic[2:0]" in out
    assert "u_fifo.mem  var logic[7:0]$[0:1] -> var logic[7:0]$[0:3]" in out
    # four instances, one elaboration, one line
    assert sum(ln.startswith("~param") for ln in out.splitlines()) == 1
    assert "changes: 1 ~param, 4 ~signal" in out


def test_a_changed_condition_shows_up_as_a_driver_change(two):
    two.edit("channel.sv", "if (empty) state_d = StDone;",
             "if (empty && req_i.valid) state_d = StDone;")
    out = two.diff()
    assert "~drivers  soc_top.gen_chan[0].u_channel.state_d  4 -> 4 drivers" in out
    assert "- always_comb = StDone if empty state_q" in out
    assert "+ always_comb = StDone if empty req_i state_q" in out
    assert "changes: 1 ~drivers" in out


def test_added_and_removed_instances_ports_and_signals(two):
    two.edit("soc_top.sv", "  assign sum_o = sum_q;",
             "  logic extra;\n  assign extra = seed_i[2];\n  assign sum_o = sum_q;\n"
             "  consumer u_consumer_c (.bus(bus_a), .result_o());")
    two.edit("soc_top.sv", "  bridge   u_bridge   (.bus(bus_b), .seed_i(chan_data_o[0]));", "")
    two.edit("fifo.sv", "  output logic             empty_o",
             "  output logic             empty_o,\n  output logic full_o")
    two.edit("fifo.sv", "  assign empty_o = (count_q == '0);",
             "  assign empty_o = (count_q == '0);\n  assign full_o = count_q[PtrW];")
    out = two.diff()
    assert "+inst     soc_top.u_consumer_c  consumer" in out
    assert "-inst     soc_top.u_bridge  bridge  (+1 below)" in out
    assert "u_bridge.u_producer" not in out  # goes with the instance above it
    assert "+signal   soc_top.extra  var logic" in out
    assert "+port     soc_top.gen_chan[0].u_channel.u_fifo.full_o  out logic" in out
    assert "+conn     soc_top.gen_chan[0].u_channel.u_fifo.full_o  (unconnected)" in out
    # the interface lost the bridge that drove it
    assert "~drivers  soc_top.bus_b" not in out  # an interface body is unchanged in itself
    doc = json.loads(two("diff", "--json", "--limit", "0", str(two.base)))
    assert {r["change"] for r in doc["results"]} >= {"+inst", "-inst", "+port", "+signal"}


def test_a_changed_connection_and_a_new_module(two):
    two.edit("soc_top.sv", ".seed_i(chan_data_o[0])", ".seed_i(chan_data_o[1])")
    (two.cwd / "rtl" / "extra.sv").write_text("module extra_m; endmodule\n")
    (two.cwd / "files.f").write_text((two.cwd / "files.f").read_text() + "rtl/extra.sv\n")
    out = two.diff()
    assert "~conn     soc_top.u_bridge.seed_i  chan_data_o[0] -> chan_data_o[1]" in out
    assert "+module   module extra_m  (rtl/extra.sv:1)" in out


def test_diff_below_one_instance(two):
    two.edit("channel.sv", ".Depth(2)", ".Depth(4)")
    two.edit("soc_top.sv", "  assign sum_o = sum_q;", "  assign sum_o = ~sum_q;")
    out = two.diff("soc_top.gen_chan[1].u_channel")
    assert "~param    soc_top.gen_chan[1].u_channel.u_fifo.Depth  2 -> 4" in out
    assert "sum_o" not in out and "more instances" not in out
    assert "no instance at 'soc_top.nope' in either index" in two.fails(
        "diff", str(two.base), "soc_top.nope")


def test_diff_needs_an_index(two):
    two.diff()
    assert "cannot open the older index" in two.fails("diff", str(two.cwd / "missing.db"))
