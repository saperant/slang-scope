"""Selects on signals: sig[2], sig[7:4], sig.member, and the names printed for bit ranges.

The index stores bit offsets from the least significant bit of the whole signal. These
tests pin down the mapping between that and SystemVerilog select syntax for every kind of
dimension, where an off-by-one or a reversed range would silently trace the wrong bits.
"""

import pytest

from slang_scope.core import Index, QueryError

SHAPES = """
module m(
  input logic [0:7]      asc,        // ascending vector: asc[0] is the MSB
  input logic [8:1]      based,      // range that does not end at 0
  input logic [3:0][7:0] packed2,    // two packed dimensions
  input logic [0:1][7:0] packed_asc,
  input logic [7:0]      up [0:3],   // unpacked ascending
  input logic [7:0]      down [3:0], // unpacked descending
  input logic [7:0]      from2 [2:5],
  input int              number,
  input byte             bytes [4],
  output logic           o
);
  typedef struct packed { logic [3:0] f; logic g; } s_t;
  typedef struct packed { s_t inner; logic [1:0] tail; } outer_t;
  typedef union packed { logic [4:0] raw; s_t s; } u_t;
  typedef struct { logic valid; logic [7:0] data [2]; } unpacked_t;
  typedef enum logic [2:0] {A, B} e_t;
  s_t [1:0]  sa;
  s_t        su [2];
  outer_t    nested;
  u_t        un;
  unpacked_t ust;
  e_t        ev;
  logic      bit1;
  logic [7:0] q [$];
  assign o = asc[0];
endmodule
"""

# (select, expected lo, expected hi): the offsets slang's own ValuePath reports
CASES = [
    ("asc[0]", 7, 7), ("asc[7]", 0, 0), ("asc[2:5]", 2, 5), ("asc[0:7]", None, None),
    ("based[8]", 7, 7), ("based[1]", 0, 0), ("based[4:3]", 2, 3), ("based[4+:2]", 3, 4),
    ("based[4-:2]", 2, 3),
    ("packed2[2][3]", 19, 19), ("packed2[0][0]", 0, 0), ("packed2[2]", 16, 23),
    ("packed2[3:2]", 16, 31), ("packed2[1][7:4]", 12, 15),
    ("packed_asc[0][7]", 15, 15), ("packed_asc[1][0]", 0, 0), ("packed_asc[1]", 0, 7),
    ("up[0][0]", 0, 0), ("up[3][7]", 31, 31), ("up[1]", 8, 15), ("up[1:2]", 8, 23),
    ("down[0][0]", 24, 24), ("down[3][7]", 7, 7), ("down[3]", 0, 7), ("down[2:1]", 8, 23),
    ("from2[2][0]", 0, 0), ("from2[5][0]", 24, 24), ("from2[3]", 8, 15),
    ("number[5]", 5, 5), ("number[31:16]", 16, 31),
    ("bytes[1][0]", 8, 8), ("bytes[3]", 24, 31),
    ("sa[1].g", 5, 5), ("sa[0].f", 1, 4), ("sa[1]", 5, 9), ("sa[1].f[3]", 9, 9),
    ("su[1].f[2]", 8, 8), ("su[0].g", 0, 0),
    ("nested.inner.f[0]", 3, 3), ("nested.tail", 0, 1), ("nested.inner", 2, 6),
    ("un.raw[4]", 4, 4), ("un.s.g", 0, 0),
    ("ust.valid", 0, 0), ("ust.data[1][3]", 12, 12), ("ust.data[0]", 1, 8),
    ("ev[1]", 1, 1), ("bit1[0]", None, None), ("asc[bits 6:1]", 1, 6),
]


@pytest.fixture(scope="module")
def ix(tmp_path_factory):
    from conftest import Scope

    tmp = tmp_path_factory.mktemp("select")
    (tmp / "m.sv").write_text(SHAPES)
    scope = Scope(tmp, tmp / "index.db")
    scope("build", "m.sv")
    return Index(str(scope.db))


@pytest.mark.parametrize("select,lo,hi", CASES)
def test_select_gives_the_bits_slang_reports(ix, select, lo, hi):
    node, _ = ix.one_signal("m." + select)
    assert (node.lo, node.hi) == (lo, hi)


@pytest.mark.parametrize("select,lo,hi", [c for c in CASES if c[1] is not None])
def test_printed_name_reads_back_to_the_same_bits(ix, select, lo, hi):
    node, _ = ix.one_signal("m." + select)
    label = ix.label(node)
    again, _ = ix.one_signal(label)
    assert (again.lo, again.hi) == (lo, hi), label


def test_printed_names_use_source_syntax(ix):
    def name(select):
        return ix.label(ix.one_signal("m." + select)[0])

    assert name("asc[bits 7:7]") == "m.asc[0]"
    assert name("asc[bits 5:2]") == "m.asc[2:5]"
    assert name("based[bits 3:2]") == "m.based[4:3]"
    assert name("packed2[bits 23:16]") == "m.packed2[2]"
    assert name("packed2[bits 19:19]") == "m.packed2[2][3]"
    assert name("packed2[bits 31:16]") == "m.packed2[3:2]"
    assert name("up[bits 23:8]") == "m.up[1:2]"
    assert name("down[bits 23:8]") == "m.down[2:1]"
    assert name("from2[bits 15:8]") == "m.from2[3]"
    assert name("sa[bits 5:5]") == "m.sa[1].g"
    assert name("su[bits 8:8]") == "m.su[1].f[2]"
    assert name("nested[bits 6:2]") == "m.nested.inner"
    assert name("nested[bits 3:3]") == "m.nested.inner.f[0]"
    assert name("ust[bits 12:12]") == "m.ust.data[1][3]"
    # a range that is not one element, slice or member keeps raw bits, and says so
    assert name("packed2[bits 20:5]") == "m.packed2[bits 20:5]"
    assert name("nested[bits 4:1]") == "m.nested[bits 4:1]"
    # the whole signal has no suffix, however it was selected
    assert name("packed2[3:0]") == "m.packed2"
    assert name("nested[bits 6:0]") == "m.nested"


def test_every_bit_and_range_round_trips(ix):
    """Exhaustive over small signals: bits -> name -> bits is the identity."""
    for sig in ("asc", "based", "packed2", "packed_asc", "up", "down", "from2", "bytes", "sa",
                "su", "nested", "ust", "ev"):
        whole, _ = ix.one_signal("m." + sig)
        width = whole.sym.width
        for lo in range(width):
            for hi in range(lo, width):
                if lo == 0 and hi == width - 1:
                    continue
                node, _ = ix.one_signal(f"m.{sig}[bits {hi}:{lo}]")
                again, _ = ix.one_signal(ix.label(node))
                assert (again.lo, again.hi) == (lo, hi), (sig, lo, hi, ix.label(node))


@pytest.mark.parametrize("select,message", [
    ("asc[8]", "index 8 is outside asc's range [0:7]"),
    ("based[0]", "index 0 is outside based's range [8:1]"),
    ("up[4]", "outside up's range [0:3]"),
    ("packed2[1][2][3]", "it has no dimension left to index"),
    ("bit1[1]", "it has no dimension left to index"),
    ("sa[1][0]", "it is a struct here, select a member"),
    ("sa[1].nope", "has no member 'nope' here (members: f, g)"),
    ("asc.f", "it is not a struct at this point"),
    ("asc[1", "cannot read '[1' after asc"),
    ("asc[x]", "cannot read '[x]' after asc"),
])
def test_bad_selects_are_explained(ix, select, message):
    with pytest.raises(QueryError) as err:
        ix.one_signal("m." + select)
    assert message in str(err.value)


def test_select_on_absolute_path_through_generate_and_arrays(soc):
    out = soc("drivers", "soc_top.gen_chan[2].u_channel.u_fifo.mem[1][7:4]")
    assert out.startswith("soc_top.gen_chan[2].u_channel.u_fifo.mem[1][7:4]  var")
    assert "mem[wr_ptr_q] <= data_i;" in out
    # element 1 of the packed array of structs, member data
    assert soc("drivers", "soc_top.req_i[1].data").startswith("soc_top.req_i[1].data  in port")
    assert "soc_top.chan_data_o[2]" in soc("loads", "soc_top.gen_chan[2].u_channel.data_o")
