"""The ctx table's evaluable trees, evaluated, against slang's own constant evaluation.

For random 4-state values of the signals, each condition is evaluated twice: from the tree
the index holds for `if (E)`, with exprtree.evaluate, and by slang, as
`localparam type T = type(E); localparam T r = E;` in a module where the signals are
localparams of the same types with those values.
"""

from __future__ import annotations

import json
import random
import sqlite3

import pyslang
import pytest

from slang_scope import cli
from slang_scope.exprtree import Bits, case_item, evaluate

PRELUDE = "typedef struct packed { logic [2:0] hi; logic f; logic [3:0] lo; } st_t;"
DECLS = [  # (declaration, name, width, signed, unpacked count)
    ("logic [7:0] a", "a", 8, False, None),
    ("logic signed [7:0] b", "b", 8, True, None),
    ("logic [3:0] i", "i", 4, False, None),
    ("logic d", "d", 1, False, None),
    ("logic [0:7] u", "u", 8, False, None),
    ("logic [15:0] m [4]", "m", 16, False, 4),
    ("st_t s", "s", 8, False, None),
    ("st_t [1:0] sa", "sa", 16, False, None),
]

EXPRS = [
    "a == 8'd5", "a != b", "a === 8'b1x0z_0000", "a !== 8'hzz", "a ==? 8'b1xxx_0101",
    "a !=? 8'bz0z0_zzzz", "a < b", "b < -8'sd3", "b >= 8'sd0", "$signed(a) > b",
    "a <= {4'd0, i}", "a > 3", "a + b", "a - b", "a * i", "a / i", "a % i", "b / 8'sd3",
    "b % -8'sd3", "i ** 2", "a & b", "a | {i, i}", "a ^ b", "a ~^ b", "~a", "!a", "-b", "+i",
    "&a", "|a", "^a", "~&i", "~|i", "~^a", "a && d", "a || d", "!d && i", "d -> a[0]",
    "d <-> a[1]", "a << i", "a >> i", "b >>> i", "b <<< 2", "a[i]", "a[i +: 3]", "a[i -: 2]",
    "u[i]", "m[i[1:0]]", "m[i]", "m[i[1:0]][7:4] == a[3:0]", "{a, i}", "{2{i}}", "{a, 4'hx}",
    "d ? a : b", "d ? i : 4'b10x1", "a inside {[1:4], 8'd8, 8'b1???_????}", "b inside {[-3:3]}",
    "(a == 8'd5 || b < 0) && !(i > 4'd9) || ^{a, d}", "a[7:4] + i == u[0:3]",
    "i > a[3:0] ? b[3:0] : u[4:7]", "s.hi == a[2:0]", "s.f || s.lo[i[1:0]]",
    "sa[i[0]].lo + s.lo", "sa[i[0]].hi[i[1:0]]", "sa[1].f ^ sa[0].f",
]


def lit(name: str, w: int, signed: bool, rnd: random.Random) -> str:
    # i is an index: slang's constant evaluation refuses an unknown one (a simulator reads x;
    # test_unknown_index holds that)
    unknowns = name != "i" and rnd.random() < 0.3
    bits = "".join(rnd.choice("0101010101xz" if unknowns else "01") for _ in range(w))
    return f"{w}'{'s' if signed else ''}b{bits}"


@pytest.fixture(scope="module")
def trees(tmp_path_factory):
    d = tmp_path_factory.mktemp("exprtree")
    ports = ";\n  ".join(x[0] for x in DECLS)
    ifs = "\n    ".join(f"if ({e}) y{n} = 1;" for n, e in enumerate(EXPRS))
    ys = " ".join(f"logic y{n};" for n in range(len(EXPRS)))
    (d / "m.sv").write_text(f"""module m;
  {PRELUDE}
  {ports};
  {ys}
  always_comb begin
    {ifs}
  end
endmodule
""")
    db = d / "index.db"
    assert cli.run(["build", "--db", str(db), str(d / "m.sv"), "--top", "m"]) == 0
    con = sqlite3.connect(db)
    names = dict(con.execute("SELECT id, name FROM sym"))
    rows = con.execute("SELECT expr, text FROM ctx WHERE kind='if' ORDER BY id").fetchall()
    assert len(rows) == len(EXPRS), [r[1] for r in rows]
    return names, [json.loads(r[0]) for r in rows]


def slang_values(values: dict[str, str]) -> list[str]:
    decl = []
    for full, name, _w, _s, count in DECLS:
        typ = full[:full.rindex(" " + name)]
        if count:
            decl.append(f"localparam {typ} {name} [{count}] = '{{{', '.join(values[name])}}};")
        else:
            decl.append(f"localparam {typ} {name} = {values[name]};")
    for n, e in enumerate(EXPRS):
        decl.append(f"localparam type T{n} = type({e}); localparam T{n} r{n} = {e};")
    src = "module c;\n" + PRELUDE + "\n" + "\n".join(decl) + "\nendmodule\n"
    tree = pyslang.syntax.SyntaxTree.fromText(src)  # kept: the compilation refers to it
    comp = pyslang.ast.Compilation()
    comp.addSyntaxTree(tree)
    body = comp.getRoot().topInstances[0].body
    errors = [d for d in [*tree.diagnostics, *comp.getAllDiagnostics()] if d.isError()]
    assert not errors, pyslang.DiagnosticEngine.reportAll(tree.sourceManager, errors)
    out = []
    for n in range(len(EXPRS)):
        v = body.find(f"r{n}").value.value
        text = v.toString(pyslang.LiteralBase.Binary, False)
        if text.startswith("-"):  # slang writes a negative signed value with a sign
            text = format(-int(text[1:], 2) & ((1 << v.bitWidth) - 1), "b")
        out.append(text.rjust(v.bitWidth, "0"))
    return out


def test_trees_evaluate_as_slang_does(trees):
    names, ts = trees
    rnd = random.Random(1)
    for _trial in range(150):
        values: dict[str, object] = {}
        for _full, name, w, signed, count in DECLS:
            if count:
                values[name] = [lit(name, w, signed, rnd) for _ in range(count)]
            else:
                values[name] = lit(name, w, signed, rnd)
        want = slang_values(values)

        def value(ref, values=values):
            v = values[names[ref[0]]]
            if isinstance(v, list):  # an unpacked array: element 0 at bit 0
                return "".join(x.split("b", 1)[1] for x in reversed(v))
            return v.split("b", 1)[1]

        for n, tree in enumerate(ts):
            got = str(evaluate(tree, value))
            assert got == want[n], f"{EXPRS[n]} with {values}: tree {got}, slang {want[n]}"


def test_case_items():
    def const(bits):
        return {"op": "const", "w": len(bits), "signed": False, "bits": bits}

    def case(mode, sel, *items):
        return {"op": "case", "mode": mode, "sel": const(sel),
                "items": [[const(b) for b in it] for it in items], "default": True}

    def pick(t):
        return case_item(t, lambda ref: None)
    assert pick(case("case", "0101", ["0001"], ["0101", "1111"])) == 1
    assert pick(case("case", "01x1", ["0101"], ["01x1"])) == 1  # case matches x exactly
    assert pick(case("case", "0101", ["0001"])) == -1
    assert pick(case("casez", "0111", ["0z1z"])) == 0  # z in an item: any bit
    assert pick(case("casez", "0z11", ["0001"], ["0111"])) == 1  # z in the selector too
    assert pick(case("casez", "0x11", ["0111"], ["0x11"])) == 1  # casez: x is a value
    assert pick(case("casex", "0x11", ["0111"])) == 0
    assert pick(case("inside", "0101", ["0x0x"])) == 0
    assert pick(case("inside", "0x01", ["0101"])) is None  # an x selector leaves it open


def test_bits():
    assert str(Bits.parse("1x", 4)) == "001x"
    assert str(Bits.parse("x1", 4)) == "xxx1"
    assert str(Bits.parse(5, 4)) == "0101"
    assert Bits.parse("1010", 4).int(signed=True) == -6
    assert str(Bits.parse("1z01", 4).resize(6, True)) == "111z01"
    assert str(Bits.parse("0101", 4).slice(2, 4)) == "xx01"


def test_unknown_index(trees):
    names, ts = trees
    vals = {"a": "10110110", "i": "0x10", "m": "0" * 64, "u": "0" * 8}
    for expr in ("a[i]", "a[i +: 3]", "m[i]"):
        tree = ts[EXPRS.index(expr)]
        got = evaluate(tree, lambda ref: vals.get(names[ref[0]]))
        assert set(str(got)) == {"x"}, expr


def test_flows_know_their_case_arm(tmp_path):
    """A decoder's flows sit under arm levels, a state machine's under item levels, and the
    case tree picks the arm whose flows run."""
    (tmp_path / "d.sv").write_text("""module d(input logic clk, input logic [1:0] addr,
    input logic [7:0] a, output logic [7:0] q, output logic [7:0] r);
  typedef enum logic [1:0] {IDLE, RUN, DONE} st_e;
  st_e s;
  always_ff @(posedge clk) begin
    case (addr)
      2'd0: q <= a;
      2'd1, 2'd2: q <= ~a;
      default: q <= 0;
    endcase
    casez (a)
      8'b1???_????: r <= 1;
      8'b01??_????: r <= 2;
    endcase
    case (s)
      IDLE: s <= RUN;
      RUN: s <= DONE;
      default: s <= IDLE;
    endcase
  end
endmodule
""")
    db = tmp_path / "index.db"
    assert cli.run(["build", "--db", str(db), str(tmp_path / "d.sv"), "--top", "d"]) == 0
    con = sqlite3.connect(db)
    names = {v: k for k, v in con.execute("SELECT id, name FROM sym")}
    rows = con.execute("SELECT c.text, c.kind, c.expr, a.kind, a.expr, f.line FROM flow f "
                       "JOIN ctx a ON a.id=f.ctx_id JOIN ctx c ON c.id=a.parent "
                       "ORDER BY f.line").fetchall()
    kinds = [(text, arm) for text, _ck, _ce, arm, _ae, _ln in rows]
    assert kinds == [("addr", "arm"), ("addr", "arm"), ("addr", "arm_default"),
                     ("a", "arm"), ("a", "arm"),
                     ("s", "item"), ("s", "item"), ("s", "default")]

    def taken(sel_name, value):
        """The lines whose flows run when the selector has this value."""
        out = []
        for text, _ck, case_expr, _arm, arm_expr, line in rows:
            if text != sel_name:
                continue
            tree = json.loads(case_expr)
            pick = case_item(tree, lambda ref: value if ref[0] == names[sel_name] else None)
            mine = json.loads(arm_expr)["item"] if arm_expr else -1
            if pick == mine:
                out.append(line)
        return out
    assert taken("addr", 2) == [8]
    assert taken("addr", 3) == [9]
    assert taken("a", 0b0110_0000) == [13]
    assert taken("a", 0b0010_0000) == []  # no item, no default
    assert taken("s", 1) == [17]
    assert taken("s", 3) == [18]
