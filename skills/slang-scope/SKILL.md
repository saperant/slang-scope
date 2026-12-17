---
name: slang-scope
description: Explore SystemVerilog / Verilog RTL with an elaborated index instead of grep. Use when a question depends on the instance hierarchy, resolved parameters, bind directives, clocks and registers, or on what drives or reads a signal across module boundaries.
---

# slang-scope

`slang-scope` answers questions about RTL that text search cannot: which instances exist and
with which parameter values, what drives a signal through ports, interfaces and binds, what
a signal fans out to, which clock a register is on. It elaborates the design once with slang
and stores the facts in `.slang-scope/index.db`; a query after that takes about 50 ms.

Use `rg` for free text and comments. Code that is not elaborated (generate branches that
are off, modules outside the tops, skipped `` `ifdef `` regions) has no signals in the index;
`whynot NAME` says which condition switched it off.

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
index is stale. After the sources change, `slang-scope rebuild` builds again with the same
arguments (`rebuild --if-stale` only when a source or command file changed); any query
takes `--rebuild-if-stale` to do that first. There is no incremental update.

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
| Where is X used? | `refs X` (`--role w` writes only, `--role t` uses as a type) |
| I am reading a source line: what is it in the design? | `at file.sv:LINE` |
| Why is this instance / block / module / line not in the design? | `whynot NAME` or `whynot file.sv:LINE` |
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
| Which registers sample another clock domain, and is there a synchroniser? | `cdc [INSTANCE]` (`--unsynced`, `--resets` for reset domains) |
| Loops, multiple drivers, undriven / unread signals, floating inputs, flops without reset | `check [INSTANCE]` (`--only loop`; `--baseline FILE --fail` in CI) |
| Which state machines are here, with which transitions? | `fsm [INSTANCE]` |
| What is this register called in the netlist / SDC? Which RTL signal is this netlist name? | `names NAME` |
| I have a simulation dump: what was X at time T? | `wave sim.vcd` once, then `value X --at T` (or `value X` for every change) |
| Why is X wrong at time T in the simulation? | `why X --at T` (`--depth 3`, `--all` for the branches that did not run) |
| Which FSM states / transitions did the test reach? | `fsm --cover` |
| What did my change do to the design? | `diff --against main [INSTANCE]` (or `diff OLD.db`) |
| A state machine or the hierarchy as a picture | `fsm M --format mermaid`, `tree --format dot` |
| The signal-flow graph of a block, for a script | `graph INSTANCE [--format json]` |
| Anything else | `sql "SELECT ..."` with `schema` |

Options on every query: `--limit N` (default 60 rows, 0 = all), `--json`, `--db FILE`.
With `--json` an error is JSON too: `error`, plus `candidates` (an ambiguous name: pick one
and ask again) or `suggestions` (close names for one that matched nothing).
Several questions at once: `printf 'drivers top.a\nloads top.b\n' | slang-scope batch`
prints each answer under a `## command` line (`batch --json`: one JSON list).
For a person at a shell: `completion bash` prints a completion script. An agent host can
also run `mcp` (`slang-scope mcp`) as an MCP server: its `slang_scope` tool takes the same
command lines.
`fanin` / `fanout` take `--depth N` (default 6), `--through-regs`, `--data-only`.
`drivers`, `loads`, `fanin`, `fanout`, `path`, `graph` take `--clocks` (clock and reset
edges of clocked processes are left out by default). Those and `regs` take `--no-binds`:
ignore everything that bind directives added (also on `cdc` and `check`). Assertions written inside the design modules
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

```
$ slang-scope cdc soc_top
soc_top.u_b.meta_q  <- soc_top.u_a.req_q via .d_i  [sync]  clock soc_top.clk_a -> soc_top.clk_b  (rtl/sync2.sv:5)
soc_top.u_b.cnt_q  <- soc_top.u_a.data_q  [logic]  clock soc_top.clk_a -> soc_top.clk_b  (rtl/b.sv:29)
```

- `cdc`: one line per register whose input comes from a register on another clock.
  `[sync]` straight from one register into two flops in a row, `[1-flop]` straight from a
  register but no second flop found, `[logic]` through combinational logic or as a
  condition. A domain is the point where a clock is generated (what `regs --roots` shows):
  a gated or divided clock is its own domain, and the tool does not know which clocks are
  synchronous to each other, so treat the list as candidates. A `[logic]` crossing of a
  multi-bit bus may be a correct handshake or gray-code scheme; read the source.
- `check`: `file:line: CATEGORY: signal: text`, at most 10 per category unless `--only
  CATEGORY` (loop, multidriven, undriven, floating, noreset, unread). These are structural
  facts, not lint: `noreset` is common and intended in data paths, `unread` is common for
  spare ports.
- `fsm`: `A -> B  if COND` is a transition as written, with the conditions around the
  assignment; `*` from any state; `(default)` the states the default item covers. Notes
  such as "never entered" or "no way out" point at states to look at. Only machines whose
  state is an enum (or compared with named constants) in a `case` are found.
- `whynot`: for a generate branch that is off it prints the condition, the parameter values
  behind it and what the branch would have instantiated; for a line, the `` `ifdef ``
  condition around it and whether the macro was defined in the build.
- `names`: the conventional netlist names of a signal (`u_x/q_reg` for SDC, flattened,
  Yosys), or the RTL object behind such a name. Conventions, not read from a netlist.
- `diff OLD.db`: one line per change, tagged `+inst`, `-inst`, `~param`, `+port`,
  `-signal`, `~drivers`, `~conn`, `~asserts` and so on. Code that only moved is not a
  difference. Keep the old index with `cp .slang-scope/index.db /tmp/base.db` before the
  change, or build one from another checkout with `build --db`.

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
d.crossings("soc_top")                  # .signal .source .kind .src_domain .dst_domain
d.findings("soc_top", only=["loop"])    # .category .path .text .file .line
d.state_machines("soc_top.u_core")      # .signal .states .reset .transitions .notes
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
- `cdc`, `check` and `fsm` walk every signal below the instance given: name a block on a
  very large design. They read structure only: no clock relationships, no constraints, no
  false-path or waiver files.
- Values come only from a dump (`wave`): `why` evaluates the conditions with the dump's
  values, and a register's inputs as they were just before its clock edge. A procedural
  `for` loop and a function call in a condition evaluate to unknown.
