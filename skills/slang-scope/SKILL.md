---
name: slang-scope
description: Explore SystemVerilog / Verilog RTL with an elaborated index instead of grep. Use when a question depends on the instance hierarchy, resolved parameters, bind directives, clocks and registers, or on what drives or reads a signal across module boundaries.
---

# slang-scope

`slang-scope` answers questions about RTL that text search cannot: which instances exist and
with which parameter values, what drives a signal through ports, interfaces and binds, what
a signal fans out to, which clock a register is on. It elaborates the design once with slang
and stores the facts in `.slang-scope/index.db`; a query after that takes about 50 ms.

Use `rg` for free text, comments, code that is not elaborated (generate branches that are
off, modules outside the tops) and uses of a parameter inside declarations (port widths,
type dimensions): those are not in the index.

## Build the index

Everything after `build` is passed to slang unchanged.

```
slang-scope build -f files.f --top soc_top
slang-scope build rtl/*.sv +incdir+rtl/include -DSYNTHESIS --top core
slang-scope build -f rtl.f -f sva_binds.f --top soc_top --top soc_bind
```

The build keeps going on imperfect input: missing files, unknown modules (they become black
boxes) and slang errors are recorded, not fatal. Run `slang-scope status` first in a new
session: it shows the tops, what is missing, bind and black-box counts, and whether the
index is stale. Rebuild after the sources change; there is no incremental update.

Without `--top`, every module that nobody instantiates is a top. A module outside every top
is listed by `def` but has no signals in the index. A `bind` directive takes effect only if
the file it is in is part of the build, and, when it is written inside a module, only if
that module is elaborated (make it a top).

`build --self-check` also compares the drivers in the index with slang's own driver
analysis, signal by signal, and prints the differences. Use it once on a new code base.

## Names

- Instance or signal by full path: `soc_top.u_core.u_fifo.wr_ptr_q`
- Signal by module: `fifo.wr_ptr_q` (any instance of that module)
- Package member: `soc_pkg::state_e`
- Bare name or wildcard: `wr_ptr_q`, `*fifo*`
- Part of a signal, written as in the source: `bus[7:0]`, `mem[3]`, `req_i[1].data[3:0]`,
  `reg2hw.ctrl.en`, `v[4+:8]`. The tool prints parts the same way, so any name in its output
  can be pasted back into a query. `[bits 9:4]` is a raw range that matches no member.

If a name is ambiguous the tool lists the candidates instead of guessing.

## Which command

| Question | Command |
|---|---|
| What is in this design? | `status`, `tree --depth 2`, `files` |
| What did slang complain about? | `diags --errors` |
| Where is a macro defined and used? Who includes a file? | `macros NAME`, `includes FILE` |
| Where is X defined? (module, signal, parameter, type, enum value, function, macro) | `def X` |
| Where is X used? | `refs X` (`--role w` for writes only) |
| Where is module M instantiated, with which parameters? | `insts M` |
| What is inside module M? | `outline M` (also a package or a file) |
| Parameters and port connections of one instance | `show top.u_x` |
| What assigns this signal? | `drivers PATH` |
| What reads this signal? | `loads PATH` |
| Which logic feeds this signal, back to the registers? | `fanin PATH` |
| What does this signal affect? | `fanout PATH` |
| How does A reach B? | `path A B` (`--avoid SIGNAL` for the next-shortest way) |
| Does A reach B as a value, not just as a condition? | `path A B --data-only` |
| Which monitors / checkers are bound in, and where? | `binds [PATTERN]` |
| What is bound into this instance or below it? | `binds top.u_x` (a full instance path) |
| Which assertions look at this block, and at which signals? | `asserts [INSTANCE]` |
| Which registers are here, on which clock and reset? | `regs [INSTANCE] --roots` |
| The signal-flow graph of a block, for a script | `graph INSTANCE [--format json]` |
| Anything else | `sql "SELECT ..."` with `schema` |

Options on every query: `--limit N` (default 60 rows, 0 = all), `--json`, `--db FILE`.
`fanin` / `fanout` take `--depth N` (default 6), `--through-regs`, `--data-only`.
`drivers`, `loads`, `fanin`, `fanout`, `path`, `graph` take `--clocks` (clock and reset
edges of clocked processes are left out by default). Those and `regs` take `--no-binds`:
ignore everything that bind directives added. Assertions written inside the design modules
themselves are not binds and stay.

## Reading the output

One result per line, `file:line: text`, paths relative to the working directory.

```
$ slang-scope drivers fifo.mem
soc_top.gen_chan[0].u_channel.u_fifo.mem  var logic[7:0]$[0:1]  in fifo, declared rtl/fifo.sv:15
rtl/fifo.sv:26: always_ff @(posedge clk_i or negedge rst_ni): mem[wr_ptr_q] <= data_i;
    data: .data_i
    ctrl: .wr_ptr_q .push_i .rst_ni
(.name is relative to soc_top.gen_chan[0].u_channel.u_fifo)
```

- `data` is what the assigned value is computed from; `ctrl` is the conditions around the
  assignment (`if`, `case`, the select of `?:`) and the index of the target.
- `.name` is a signal in the same instance as the one you asked about; append it to that
  instance path to query it.
- In `fanin` / `fanout`: `<-` data, `<?` control, `<@` clock; `[reg]` a register where the
  cone stops, `[...]` cut by `--depth`, `[shown above]` a signal that was expanded earlier
  in the same output, `[primary input]` / `[primary output]` a port of a top,
  `(constant)` an assignment from a literal, `(assert)` an assertion that reads the signal.
- `[node limit]`: the cone was cut there because it grew past its budget (four times
  `--limit`, at least 400 signals). The output is then incomplete and a note says so; use
  `--limit 0` for the whole cone, or `path A B` to test whether one signal reaches another.
- In `path`: `->` a data step, `?>` a control step (the signal is a condition or an index
  of the next assignment, not its value). `--data-only` allows data steps only.
- `(unknown module, direction unknown)`: a connection to a black box. It is listed both as
  a possible driver and as a possible load, because the tool cannot know which it is.
- `[widened]` on a step: the port connection there is an expression (not a select or a
  concatenation), so the bit range could not be followed and the whole signal is assumed.
  A `path` through such a step may not be a real one; the tool says so.
- `bind port ...` and `(bind)` mark what a bind directive added.
- "N instances share this elaboration" means the answer holds for all of them; pass a full
  instance path to follow one specific instance through the hierarchy.
- An `if` whose condition is a constant in this elaboration (a parameter) is resolved: only
  the live branch is in the index. `status` says how many branches were left out.

```
$ slang-scope regs soc_top.u_core --roots
soc_top.u_core.state_q  flop x2  @(posedge clk_i or negedge rst_ni)  clock: soc_top.u_clkgen.clk_o  async reset: soc_top.rst_ni  (rtl/core.sv:28)
clock roots: soc_top.u_clkgen.clk_o (2 bits)
```

`--roots` follows each clock and reset back through ports and plain `assign a = b` wires to
the point where it is generated (a clock gate, a mux, a top-level port).

## From Python

```python
from slang_scope import Design
d = Design.open()                       # or Design.build(["-f", "files.f", "--top", "soc_top"])
sig = d.signal("soc_top.u_core.state_q")
for step in sig.drivers():              # .kind .file .line .text .data .control .clocks
    ...
d.instance("soc_top.u_core").children   # .parent .ports .signals .params .connections .bind
d.registers("soc_top.u_core")           # clock / reset per register
d.assertions("soc_top.u_core")          # with the signals they read
g = d.graph("soc_top.u_core")           # networkx.MultiDiGraph, nodes are signal paths
```

## Limits

- Tracing is per signal and bit range, not a gate-level netlist. Inside a module an
  assignment connects the ranges it names: `assign y = f(x)` makes all of `y` depend on all
  of `x`. Across ports, selects and concatenations map bit for bit; other expressions widen
  and are marked `[widened]`.
- A black box stops a trace: its port directions are unknown. The output says so.
- `path` gives up after 40 000 signals; narrow down with `fanin` / `fanout`, or `--avoid`.
- Class-based testbench code is indexed as declarations only. Checker instances are
  inlined: their assertions show up in the instance that contains them.
- A procedural `for` loop is not unrolled: an assignment in its body is one driver of the
  ranges it can touch, whatever the loop bounds are.
