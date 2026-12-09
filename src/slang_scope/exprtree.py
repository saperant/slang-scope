"""Expressions as evaluable trees: the `expr` column of the ctx table.

A condition's text says what it is to a reader; the tree says it to a program that has the
signals' values (a simulation trace, a model) and wants the result. Every node carries what
slang's elaboration decided: `w` the width in bits and `signed`, after SystemVerilog's
sizing rules. slang has already put explicit `convert` nodes where operands are extended,
so an evaluator computes each node at its own width and needs no sizing rules of its own.
Parameters, enum values and constant functions are folded into constants.

Nodes (JSON objects, `op` says which):

  const    value: hex digits, or bits: a string of 0 1 x z (most significant first)
  signal   ref: [sym_id, fkind, fa, fb], the target encoding of the access table;
           lo / hi: the bit range read (null: the whole signal); name: as written
  select   of: node, index: node; the bits [off, off + w) of `of`, where
           off = (index - base) * scale; bits outside `of` are x (an index out of the
           declared range [left, right], in whole or in part)
  convert  of: node; resized to w: extended by the operand's own signedness, or truncated
  concat   parts: nodes, most significant first
  repeat   count: int, of: node
  ?:       cond, a, b
  inside   of: node, set: nodes and {"op": "range", "lo": node, "hi": node}
  unknown  text: the source; anything the tree does not model (a call to a function with
           signal arguments, a dynamic struct member, streaming, ...): its value is x
  unary    op is one of: + - ~ ! &r |r ^r ~&r ~|r ~^r (r: a reduction), with a: node
  binary   op is one of: + - * / % ** & | ^ ~^ == != === !== ==? !=? < <= > >= && || -> <->
           << >> <<< >>>, with a, b: nodes
"""

from __future__ import annotations

import pyslang
from pyslang import ast

EK = ast.ExpressionKind
SK = ast.SymbolKind
MAX_NODES = 4000

UNARY = {
    "Plus": "+", "Minus": "-", "BitwiseNot": "~", "LogicalNot": "!",
    "BitwiseAnd": "&r", "BitwiseOr": "|r", "BitwiseXor": "^r",
    "BitwiseNand": "~&r", "BitwiseNor": "~|r", "BitwiseXnor": "~^r",
}
BINARY = {
    "Add": "+", "Subtract": "-", "Multiply": "*", "Divide": "/", "Mod": "%", "Power": "**",
    "BinaryAnd": "&", "BinaryOr": "|", "BinaryXor": "^", "BinaryXnor": "~^",
    "Equality": "==", "Inequality": "!=", "CaseEquality": "===", "CaseInequality": "!==",
    "WildcardEquality": "==?", "WildcardInequality": "!=?",
    "GreaterThanEqual": ">=", "GreaterThan": ">", "LessThanEqual": "<=", "LessThan": "<",
    "LogicalAnd": "&&", "LogicalOr": "||", "LogicalImplication": "->",
    "LogicalEquivalence": "<->",
    "LogicalShiftLeft": "<<", "LogicalShiftRight": ">>", "ArithmeticShiftLeft": "<<<",
    "ArithmeticShiftRight": ">>>",
}
CASE_MODE = {"Normal": "case", "WildcardXOrZ": "casex", "WildcardJustZ": "casez",
             "Inside": "inside"}


class Builder:
    """Turns expressions of one body into trees; `target` classifies a symbol as the
    indexer does (a signal of the body, of a child, through an interface port, ...)."""

    def __init__(self, ectx, target, text):
        self.ectx = ectx
        self.target = target
        self.text = text
        self.n = 0

    # ---- entry points ------------------------------------------------------------------

    def tree(self, e) -> dict:
        self.n = 0
        return self._node(e)

    def all_of(self, exprs) -> dict:
        """Several conditions that must all hold (`if (a &&& b)`)."""
        self.n = 0
        return self._all(exprs)

    def _all(self, exprs) -> dict:
        nodes = [self._node(e) for e in exprs]
        out = nodes[0]
        for nd in nodes[1:]:
            out = {"op": "&&", "w": 1, "signed": False, "a": out, "b": nd}
        return out

    def case(self, st) -> dict:
        self.n = 0
        mode = CASE_MODE.get(getattr(st.condition, "name", ""), "case")
        return {"op": "case", "mode": mode, "sel": self._node(st.expr),
                "items": [[self._node(e) for e in item.expressions] for item in st.items],
                "default": st.defaultCase is not None}

    # ---- nodes -------------------------------------------------------------------------

    def _base(self, e, op: str) -> dict:
        t = e.type
        return {"op": op, "w": t.bitstreamWidth, "signed": bool(t.isSigned)}

    def _unknown(self, e) -> dict:
        nd = self._base(e, "unknown")
        nd["text"] = self.text(e) or e.kind.name
        return nd

    def _const(self, e, cv) -> dict | None:
        v = getattr(cv, "value", None)
        if not isinstance(v, pyslang.SVInt):
            return None
        nd = self._base(e, "const")
        w = v.bitWidth
        if v.hasUnknown:
            bits = v.toString(pyslang.LiteralBase.Binary, False)
            nd["bits"] = bits.rjust(w, "0")
        else:
            text = v.toString(pyslang.LiteralBase.Hex, False).lower()
            if text.startswith("-"):  # a negative signed value: its two's complement bits
                text = format(-int(text[1:], 16) & ((1 << w) - 1), "x")
            nd["value"] = text
        if w != nd["w"]:
            nd["w"] = w
        return nd

    def _fold(self, e) -> dict | None:
        c = e.constant
        if c is None:
            try:
                c = e.eval(self.ectx)
            except Exception:
                c = None
        return self._const(e, c) if c is not None else None

    def _node(self, e) -> dict:
        self.n += 1
        if self.n > MAX_NODES:
            return self._unknown(e)
        try:
            return self._build(e)
        except Exception:
            return self._unknown(e)

    def _signal(self, e, sym, lo=None, hi=None) -> dict | None:
        t = self.target(sym)
        if t is None:
            return None
        nd = self._base(e, "signal")
        nd.update(ref=list(t), lo=lo, hi=hi, name=self.text(e) or sym.name)
        return nd

    def _build(self, e) -> dict:
        k = e.kind
        c = e.constant
        if c is not None and k not in (EK.NamedValue, EK.HierarchicalValue):
            nd = self._const(e, c)
            if nd is not None:
                return nd
        if k in (EK.IntegerLiteral, EK.UnbasedUnsizedIntegerLiteral):
            return self._fold(e) or self._unknown(e)
        if k in (EK.NamedValue, EK.HierarchicalValue):
            nd = self._signal(e, e.symbol)
            return nd or self._fold(e) or self._unknown(e)
        if k in (EK.ElementSelect, EK.RangeSelect, EK.MemberAccess):
            return self._select(e)
        if k == EK.Conversion:
            nd = self._base(e, "convert")
            nd["of"] = self._node(e.operand)
            return nd
        if k == EK.UnaryOp:
            op = UNARY.get(e.op.name)
            if op is None:
                return self._unknown(e)
            nd = self._base(e, op)
            nd["a"] = self._node(e.operand)
            return nd
        if k == EK.BinaryOp:
            op = BINARY.get(e.op.name)
            if op is None:
                return self._unknown(e)
            nd = self._base(e, op)
            nd["a"] = self._node(e.left)
            nd["b"] = self._node(e.right)
            return nd
        if k == EK.ConditionalOp:
            conds = [x.expr for x in e.conditions]
            if any(getattr(x, "pattern", None) is not None for x in e.conditions):
                return self._unknown(e)
            nd = self._base(e, "?:")
            nd["cond"] = self._all(conds)
            nd["a"] = self._node(e.left)
            nd["b"] = self._node(e.right)
            return nd
        if k == EK.Concatenation:
            nd = self._base(e, "concat")
            nd["parts"] = [self._node(o) for o in e.operands if o.type.bitstreamWidth]
            return nd
        if k == EK.Replication:
            count = self._fold(e.count)
            if count is None or "value" not in count:
                return self._unknown(e)
            nd = self._base(e, "repeat")
            nd["count"] = int(count["value"], 16)
            nd["of"] = self._node(e.concat)
            return nd
        if k == EK.Call and e.isSystemCall and e.subroutineName in ("$signed", "$unsigned") \
                and len(e.arguments) == 1:
            nd = self._base(e, "convert")  # the same bits, read with the other signedness
            nd["of"] = self._node(e.arguments[0])
            return nd
        if k == EK.Inside:
            nd = self._base(e, "inside")
            nd["of"] = self._node(e.left)
            nd["set"] = [self._range_item(r) for r in e.rangeList]
            return nd
        return self._fold(e) or self._unknown(e)

    def _range_item(self, r) -> dict:
        if r.kind == EK.ValueRange:
            return {"op": "range", "lo": self._node(r.left), "hi": self._node(r.right)}
        return self._node(r)

    def _select(self, e) -> dict:
        try:
            vp = ast.ValuePath(e, self.ectx)
            root = vp.rootSymbol
            static = vp.isFullyStatic
        except Exception:
            root, static = None, False
        if root is not None and static:
            lo, hi = vp.lspBounds
            nd = self._signal(e, root, lo, hi)
            if nd is not None:
                return nd
            return self._fold(e) or self._unknown(e)
        k = e.kind
        if k == EK.ElementSelect:
            return self._dynamic(e, e.value, self._node(e.selector), None)
        if k == EK.RangeSelect:
            kind = e.selectionKind.name
            if kind in ("IndexedUp", "IndexedDown"):
                width = self._int(e.right)
                if width is None:
                    return self._unknown(e)
                return self._dynamic(e, e.value, self._node(e.left),
                                     width - 1 if kind == "IndexedDown" else 0)
            # a constant range of something dynamic (m[i][7:4]): its lowest element is the
            # right bound of a packed range, the left of an unpacked one
            left, right = self._int(e.left), self._int(e.right)
            if left is None or right is None:
                return self._unknown(e)
            packed = e.value.type.canonicalType.kind != SK.FixedSizeUnpackedArrayType
            low = right if packed else left
            return self._dynamic(e, e.value, self._int_node(low), None)
        if k == EK.MemberAccess:
            ct = e.value.type.canonicalType
            packed = (ct.isStruct and not ct.isUnpackedStruct) or ct.isPackedUnion
            off = getattr(e.member, "bitOffset", None)
            if not packed or off is None:  # a member of an unpacked struct: not modelled
                return self._fold(e) or self._unknown(e)
            nd = self._base(e, "select")
            width = e.value.type.bitstreamWidth
            nd.update(of=self._node(e.value), index=self._int_node(off), base=0, scale=1,
                      left=width - 1, right=0)
            return nd
        return self._fold(e) or self._unknown(e)

    def _int(self, e) -> int | None:
        c = self._fold(e)
        if c is None or "value" not in c:
            return None
        v = int(c["value"], 16)
        if c.get("signed") and c["w"] and v >> (c["w"] - 1) & 1:
            v -= 1 << c["w"]
        return v

    @staticmethod
    def _int_node(v: int) -> dict:
        return {"op": "const", "w": 32, "signed": True, "value": format(v & 0xFFFFFFFF, "x")}

    def _dynamic(self, e, base, index: dict, back: int | None) -> dict:
        """A select whose index is a signal (`a[i]`, `mem[i]`, `a[i +: 4]`, `a[i -: 4]`), or
        a constant select of something dynamic. index: the tree of the index.

        back: for `-:` the number of elements below the index that the select starts at.
        """
        bt = base.type.canonicalType
        if bt.kind not in (SK.PackedArrayType, SK.FixedSizeUnpackedArrayType) and not (
                bt.isIntegral and bt.bitstreamWidth > 1):
            return self._unknown(e)
        if bt.kind in (SK.PackedArrayType, SK.FixedSizeUnpackedArrayType):
            left, right = bt.range.left, bt.range.right
            ew = bt.elementType.bitstreamWidth
            packed = bt.kind == SK.PackedArrayType
        else:  # int, an enum: a vector [w-1:0]
            left, right, ew, packed = bt.bitstreamWidth - 1, 0, 1, True
        if packed:
            base_ix, scale = right, (ew if left >= right else -ew)
        else:
            base_ix, scale = left, (ew if left <= right else -ew)
        nd = self._base(e, "select")
        nd.update(of=self._node(base), index=index, base=base_ix, scale=scale,
                  left=left, right=right)
        if back:
            # a[i -: n] starts n-1 elements below i (in the direction of bit 0)
            nd["base"] = base_ix + (back if scale > 0 else -back)
        if (scale < 0) and e.kind == EK.RangeSelect:
            return self._unknown(e)  # an indexed part select of an ascending range
        return nd


# ---- evaluation ------------------------------------------------------------------------
#
# A value is a Bits: `v` the bits that are 1, `x` and `z` the bits that are x and z (a bit is
# in at most one of v, x, z), all of width `w`. The rules are IEEE 1800's for 4-state
# values; the tests hold them against slang's own constant evaluation.


class Bits:
    __slots__ = ("w", "v", "x", "z")

    def __init__(self, w: int, v: int = 0, x: int = 0, z: int = 0):
        m = (1 << w) - 1
        self.w, self.x, self.z = w, x & m, z & m & ~x
        self.v = v & m & ~(self.x | self.z)

    @classmethod
    def parse(cls, value, w: int) -> Bits:
        """From an int, or a string of 0 1 x z (most significant first) such as a trace has."""
        if isinstance(value, Bits):
            return value.resize(w, False)
        if isinstance(value, int):
            return cls(w, value)
        s = str(value).lower()
        v = x = z = 0
        for c in s:
            v, x, z = v << 1, x << 1, z << 1
            if c == "1":
                v |= 1
            elif c in "z?":
                z |= 1
            elif c != "0":
                x |= 1
        if len(s) < w and s and s[0] in "xz?":  # extended as Verilog does
            ext = ((1 << w) - 1) & ~((1 << len(s)) - 1)
            if s[0] == "x":
                x |= ext
            else:
                z |= ext
        return cls(w, v, x, z)

    @classmethod
    def all_x(cls, w: int) -> Bits:
        return cls(w, 0, (1 << w) - 1)

    @property
    def unknown(self) -> int:
        return self.x | self.z

    @property
    def known(self) -> bool:
        return not (self.x or self.z)

    def __str__(self) -> str:
        out = []
        for i in reversed(range(self.w)):
            b = 1 << i
            out.append("x" if self.x & b else "z" if self.z & b else "1" if self.v & b else "0")
        return "".join(out)

    def __repr__(self) -> str:
        return f"Bits({self.w}'b{self})"

    def __eq__(self, other) -> bool:
        return isinstance(other, Bits) and (self.w, self.v, self.x, self.z) == (
            other.w, other.v, other.x, other.z)

    def __hash__(self) -> int:
        return hash((self.w, self.v, self.x, self.z))

    def int(self, signed: bool = False) -> int:
        if signed and self.w and self.v >> (self.w - 1) & 1:
            return self.v - (1 << self.w)
        return self.v

    def truth(self) -> int | None:
        """1 when some bit is 1, 0 when every bit is 0, None (x) otherwise."""
        if self.v:
            return 1
        return None if self.unknown else 0

    def resize(self, w: int, signed: bool) -> Bits:
        if w <= self.w:
            return Bits(w, self.v, self.x, self.z)
        ext = ((1 << w) - 1) & ~((1 << self.w) - 1)
        top = 1 << (self.w - 1) if self.w else 0
        v, x, z = self.v, self.x, self.z
        if signed and self.w:
            if self.x & top:
                x |= ext
            elif self.z & top:
                z |= ext
            elif self.v & top:
                v |= ext
        return Bits(w, v, x, z)

    def slice(self, lo: int, w: int) -> Bits:
        """Bits [lo, lo + w); those outside the value are x."""
        out = Bits(w, self.v >> lo if lo >= 0 else self.v << -lo,
                   self.x >> lo if lo >= 0 else self.x << -lo,
                   self.z >> lo if lo >= 0 else self.z << -lo)
        outside = 0
        for i in range(w):
            if not 0 <= lo + i < self.w:
                outside |= 1 << i
        if outside:
            out = Bits(w, out.v & ~outside, out.x | outside, out.z & ~outside)
        return out


def _bit(t: int | None) -> Bits:
    return Bits.all_x(1) if t is None else Bits(1, t)


def evaluate(tree: dict, value) -> Bits:
    """The value of a tree. value(ref) gives a signal's whole value (an int, a 0/1/x/z
    string or a Bits; None when unknown) for a node's `ref`."""
    return _Eval(value).ev(tree)


def case_item(tree: dict, value) -> int | None:
    """Which item of a case tree is taken: its index, -1 for the default (or for no item
    of a case without one), None when the selector or an item is unknown in a way that
    leaves the choice open."""
    return _Eval(value).case(tree)


class _Eval:
    def __init__(self, value):
        self.value = value

    def ev(self, n: dict) -> Bits:
        w = n.get("w") or 1
        op = n["op"]
        if op in _UNARY_ARITH and "b" not in n:
            return getattr(self, "op_" + _UNARY_ARITH[op])(n, w)
        f = getattr(self, "op_" + _NAMES.get(op, op), None)
        if f is not None:
            return f(n, w)
        if op in _ARITH:
            return self.arith(n, w)
        if op in _CMP:
            return self.compare(n)
        return Bits.all_x(w)

    def op_const(self, n, w):
        if "bits" in n:
            return Bits.parse(n["bits"], w)
        return Bits(w, int(n["value"], 16))

    def op_signal(self, n, w):
        val = self.value(tuple(n["ref"]))
        if val is None:
            return Bits.all_x(w)
        if n.get("lo") is None:
            return Bits.parse(val, w) if not isinstance(val, Bits) else val.resize(w, False)
        whole = val if isinstance(val, Bits) else Bits.parse(val, n["hi"] + 1)
        return whole.slice(n["lo"], n["hi"] - n["lo"] + 1).resize(w, False)

    def op_unknown(self, n, w):
        return Bits.all_x(w)

    def op_convert(self, n, w):
        a = self.ev(n["of"])
        return a.resize(w, bool(n["of"].get("signed")))

    def op_select(self, n, w):
        base = self.ev(n["of"])
        ix = self.ev(n["index"])
        if not ix.known:
            return Bits.all_x(w)
        # bits outside the value (an index out of range, in part or whole) read as x
        i = ix.int(bool(n["index"].get("signed")))
        return base.slice((i - n["base"]) * n["scale"], w)

    def op_concat(self, n, w):
        v = x = z = 0
        for p in n["parts"]:
            b = self.ev(p)
            v, x, z = v << b.w | b.v, x << b.w | b.x, z << b.w | b.z
        return Bits(w, v, x, z)

    def op_repeat(self, n, w):
        b = self.ev(n["of"])
        v = x = z = 0
        for _ in range(n["count"]):
            v, x, z = v << b.w | b.v, x << b.w | b.x, z << b.w | b.z
        return Bits(w, v, x, z)

    def op_cond(self, n, w):
        c = self.ev(n["cond"]).truth()
        if c == 1:
            return self.ev(n["a"]).resize(w, False)
        if c == 0:
            return self.ev(n["b"]).resize(w, False)
        a, b = self.ev(n["a"]).resize(w, False), self.ev(n["b"]).resize(w, False)
        m = (1 << w) - 1
        same = ~(a.v ^ b.v) & ~a.unknown & ~b.unknown & m
        return Bits(w, a.v & same, m & ~same)

    def op_inside(self, n, w):
        a = self.ev(n["of"])
        unknown = False
        for item in n["set"]:
            if item["op"] == "range":
                ge = self._rel(a, self.ev(item["lo"]), ">=", n["of"], item["lo"])
                le = self._rel(a, self.ev(item["hi"]), "<=", n["of"], item["hi"])
                t = _and(ge, le)
            else:
                t = _wild_eq(a, self.ev(item).resize(a.w, False))
            if t == 1:
                return Bits(w, 1)
            unknown |= t is None
        return Bits.all_x(w) if unknown else Bits(w, 0)

    def op_not(self, n, w):
        t = self.ev(n["a"]).truth()
        return _bit(None if t is None else 1 - t)

    def op_land(self, n, w):
        return _bit(_and(self.ev(n["a"]).truth(), self.ev(n["b"]).truth()))

    def op_lor(self, n, w):
        return _bit(_or(self.ev(n["a"]).truth(), self.ev(n["b"]).truth()))

    def op_impl(self, n, w):
        a = self.ev(n["a"]).truth()
        return _bit(_or(None if a is None else 1 - a, self.ev(n["b"]).truth()))

    def op_equiv(self, n, w):
        a, b = self.ev(n["a"]).truth(), self.ev(n["b"]).truth()
        return _bit(None if a is None or b is None else int(a == b))

    def op_bnot(self, n, w):
        a = self.ev(n["a"])
        m = (1 << w) - 1
        return Bits(w, ~a.v & ~a.unknown & m, a.unknown)

    def op_band(self, n, w):
        a, b = self.ev(n["a"]), self.ev(n["b"])
        zero = (~a.v & ~a.unknown) | (~b.v & ~b.unknown)
        one = a.v & b.v
        return Bits(w, one, ~(zero | one))

    def op_bor(self, n, w):
        a, b = self.ev(n["a"]), self.ev(n["b"])
        one = a.v | b.v
        zero = (~a.v & ~a.unknown) & (~b.v & ~b.unknown)
        return Bits(w, one, ~(zero | one))

    def op_bxor(self, n, w, invert=False):
        a, b = self.ev(n["a"]), self.ev(n["b"])
        unk = a.unknown | b.unknown
        v = a.v ^ b.v
        if invert:
            v = ~v
        return Bits(w, v & ~unk, unk)

    def op_bxnor(self, n, w):
        return self.op_bxor(n, w, True)

    def _reduce(self, n, kind):
        a = self.ev(n["a"])
        m = (1 << a.w) - 1
        if kind == "&":
            if (~a.v & ~a.unknown) & m:
                return 0
            return None if a.unknown else 1
        if kind == "|":
            if a.v:
                return 1
            return None if a.unknown else 0
        return None if a.unknown else bin(a.v).count("1") & 1

    def op_rand(self, n, w):
        return _bit(self._reduce(n, "&"))

    def op_ror(self, n, w):
        return _bit(self._reduce(n, "|"))

    def op_rxor(self, n, w):
        return _bit(self._reduce(n, "^"))

    def op_rnand(self, n, w):
        t = self._reduce(n, "&")
        return _bit(None if t is None else 1 - t)

    def op_rnor(self, n, w):
        t = self._reduce(n, "|")
        return _bit(None if t is None else 1 - t)

    def op_rxnor(self, n, w):
        t = self._reduce(n, "^")
        return _bit(None if t is None else 1 - t)

    def op_uplus(self, n, w):
        return self.ev(n["a"]).resize(w, False)

    def op_uminus(self, n, w):
        a = self.ev(n["a"])
        return Bits.all_x(w) if not a.known else Bits(w, -a.v)

    def op_shift(self, n, w):
        a, b = self.ev(n["a"]), self.ev(n["b"])
        if not b.known:
            return Bits.all_x(w)
        k = b.v
        op = n["op"]
        if op in ("<<", "<<<"):
            return Bits(w, a.v << k, a.x << k, a.z << k)
        if op == ">>>" and n.get("signed") and w:
            top = 1 << (w - 1)
            fill = ((1 << w) - 1) & ~(((1 << w) - 1) >> min(k, w))
            v, x, z = a.v >> k, a.x >> k, a.z >> k
            if a.x & top:
                x |= fill
            elif a.z & top:
                z |= fill
            elif a.v & top:
                v |= fill
            return Bits(w, v, x, z)
        return Bits(w, a.v >> k, a.x >> k, a.z >> k)

    def arith(self, n, w):
        a, b = self.ev(n["a"]), self.ev(n["b"])
        if not (a.known and b.known):
            return Bits.all_x(w)
        signed = bool(n.get("signed"))
        x, y = a.int(signed), b.int(signed)
        op = n["op"]
        if op == "+":
            r = x + y
        elif op == "-":
            r = x - y
        elif op == "*":
            r = x * y
        elif op in ("/", "%"):
            if y == 0:
                return Bits.all_x(w)
            q = abs(x) // abs(y) * (1 if (x >= 0) == (y >= 0) else -1)
            r = q if op == "/" else x - q * y
        else:  # **
            if y < 0:
                if x == 0:
                    return Bits.all_x(w)
                r = 1 if x == 1 else (1 if y % 2 == 0 else -1) if x == -1 else 0
            else:
                r = pow(x, y, 1 << w)
        return Bits(w, r)

    def _rel(self, a: Bits, b: Bits, op: str, na: dict, nb: dict) -> int | None:
        if not (a.known and b.known):
            return None
        signed = bool(na.get("signed")) and bool(nb.get("signed"))
        x, y = a.int(signed), b.int(signed)
        return int({"<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op])

    def compare(self, n):
        op = n["op"]
        a, b = self.ev(n["a"]), self.ev(n["b"])
        w = max(a.w, b.w)
        a, b = a.resize(w, False), b.resize(w, False)
        if op in ("===", "!=="):
            same = (a.v, a.x, a.z) == (b.v, b.x, b.z)
            return Bits(1, int(same == (op == "===")))
        if op in ("==", "!="):
            unk = a.unknown | b.unknown
            if (a.v ^ b.v) & ~unk:
                t = 0
            elif unk:
                t = None
            else:
                t = 1
            if op == "!=" and t is not None:
                t = 1 - t
            return _bit(t)
        if op in ("==?", "!=?"):
            t = _wild_eq(a, b)
            if op == "!=?" and t is not None:
                t = 1 - t
            return _bit(t)
        return _bit(self._rel(a, b, op, n["a"], n["b"]))

    def case(self, n: dict) -> int | None:
        sel = self.ev(n["sel"])
        mode = n.get("mode", "case")
        open_ = False
        for i, item in enumerate(n["items"]):
            for e in item:
                b = self.ev(e)
                w = max(sel.w, b.w)
                s, b = sel.resize(w, False), b.resize(w, False)
                if mode == "inside":
                    t = _wild_eq(s, b)
                    if t == 1:
                        return i
                    open_ |= t is None
                    continue
                care = (1 << w) - 1
                if mode == "casez":
                    care &= ~(s.z | b.z)
                elif mode == "casex":
                    care &= ~(s.unknown | b.unknown)
                if ((s.v ^ b.v) | (s.x ^ b.x) | (s.z ^ b.z)) & care == 0:
                    return i
        if open_:
            return None
        return -1


def _and(a: int | None, b: int | None) -> int | None:
    if a == 0 or b == 0:
        return 0
    return None if a is None or b is None else 1


def _or(a: int | None, b: int | None) -> int | None:
    if a == 1 or b == 1:
        return 1
    return None if a is None or b is None else 0


def _wild_eq(a: Bits, b: Bits) -> int | None:
    """a ==? b: x and z bits of b match anything; an x or z of a elsewhere is unknown."""
    care = ~b.unknown & ((1 << a.w) - 1)
    if (a.v ^ b.v) & care & ~a.unknown:
        return 0
    return None if a.unknown & care else 1


_ARITH = {"+", "-", "*", "/", "%", "**"}
_CMP = {"==", "!=", "===", "!==", "==?", "!=?", "<", "<=", ">", ">="}
_NAMES = {
    "?:": "cond", "!": "not", "&&": "land", "||": "lor", "->": "impl", "<->": "equiv",
    "~": "bnot", "&": "band", "|": "bor", "^": "bxor", "~^": "bxnor",
    "&r": "rand", "|r": "ror", "^r": "rxor", "~&r": "rnand", "~|r": "rnor", "~^r": "rxnor",
    "<<": "shift", ">>": "shift", "<<<": "shift", ">>>": "shift",
}
_UNARY_ARITH = {"+": "uplus", "-": "uminus"}
