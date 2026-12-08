# slang-scope

Cscope-style exploration of SystemVerilog / Verilog RTL, built on
[slang](https://github.com/MikePopoloski/slang) and meant for AI agents working in large
code bases.

Text search cannot answer the questions that matter in RTL: which parameter values an
instance got, which generate branch is active, what drives a signal three levels up the
hierarchy, which monitors a bind directive attached. slang-scope elaborates the design once, stores the result as facts in SQLite, and
answers each query in about 50 ms with a few grep-style lines.

```
$ slang-scope build -f files.f --top soc_top
indexed 17 instances (7 elaborations) of top soc_top into .slang-scope/index.db in 0.0s; ...

$ slang-scope tree
soc_top  soc_top
  gen_chan[0..3].u_channel  channel  x4
    u_fifo  fifo  [Width=8 Depth=2]
  bus_a  bus_if  [W=8]
  ...

$ slang-scope fanin soc_top.result_b_o
soc_top.result_b_o  out port logic[7:0]  in soc_top, declared rtl/soc_top.sv:14
  <- soc_top.u_consumer_b.result_o  (rtl/soc_top.sv:38 port)
    <- (constant)  (rtl/consumer.sv:8 always_comb)
    <- soc_top.bus_b.data  (rtl/consumer.sv:9 always_comb)
      <- soc_top.u_bridge.u_producer.seed_i  (rtl/producer.sv:5 assign)
        <- soc_top.u_bridge.seed_i  (rtl/bridge.sv:8 port)
    <? soc_top.bus_b.valid  (rtl/consumer.sv:9 always_comb)
    ...
```

## Install and run

Needs Python 3.11+ and [uv](https://docs.astral.sh/uv/). No C++ toolchain: slang comes as
the `pyslang` wheel.

```
uv sync
uv run slang-scope --help
uv run pytest
```

[skills/slang-scope/SKILL.md](skills/slang-scope/SKILL.md) is the usage guide written for
agents: which command answers which question, and how to read the output.

## Commands

| Command | Answers |
|---|---|
| `build [--self-check] <slang args>` | elaborate and write `.slang-scope/index.db` |
| `status`, `files`, `diags` | what the index holds, what slang complained about, staleness |
| `def NAME` | where a module, signal, parameter, type, enum value, function or macro is defined |
| `refs NAME` | every use, tagged read / write / ctrl / port / inst / type / macro |
| `insts MODULE` | instantiation sites with resolved parameters |
| `tree [PATH]` | instance hierarchy, identical siblings folded, bound instances marked |
| `binds [PATTERN]` | bind directives and the instances each one created |
| `show PATH` | parameters and port connections of an instance, or a signal summary |
| `outline NAME` | ports, signals, processes and children of a module; a package; a file |
| `drivers` / `loads PATH` | one step back / forward, across ports, interfaces and binds |
| `fanin` / `fanout PATH` | the cone up to the registers |
| `path A B` | shortest path, data and control steps told apart (`--data-only`, `--avoid SIGNAL`) |
| `asserts [INSTANCE]` | assertions, assumptions and covers, with the signals they read |
| `regs [INSTANCE]` | flops and latches with clock and asynchronous reset (`--roots`: where those are generated; `--no-binds`: without monitors) |
| `graph [INSTANCE]` | signal-flow edges as text or networkx node-link JSON |
| `macros`, `includes` | preprocessor |
| `sql`, `schema` | everything else |

A signal can be narrowed the way the source writes it: `bus[7:0]`, `mem[3]`,
`req_i[1].data`, `reg2hw.ctrl.en`. Bit ranges are followed through port connections, so a
trace through one field of a struct port does not pick up the other fields.

## Python and graphs

The same data is available without the command line, for scripts and for use next to a
netlist tool:

```python
from slang_scope import Design

d = Design.open()                        # nearest .slang-scope/index.db
fifo = d.instance("soc_top.gen_chan[0].u_channel.u_fifo")
fifo.parent, fifo.children, fifo.params, fifo.ports, fifo.connections, fifo.bind

sig = d.signal("soc_top.sum_q")
sig.type, sig.width, sig.direction, sig.file, sig.line, sig.is_register
for step in sig.drivers():               # an assignment or a port connection
    step.kind, step.file, step.line, step.text, step.data, step.control, step.clocks
for item in sig.fanin(depth=8):          # the cone, depth first
    item.depth, item.role, item.signal, item.state

d.path("soc_top.seed_i", "soc_top.sum_o")
d.registers("soc_top.u_bridge")          # clock and reset per register
d.assertions("soc_top")                  # with the signals each one reads
d.binds()                                # instances that bind directives created

g = d.graph("soc_top.u_bridge")          # networkx.MultiDiGraph (pip install slang-scope[graph])
```

Graph nodes are hierarchical signal paths of the elaborated design
(`soc_top.gen_chan[0].u_channel.u_fifo.wr_ptr_q`) with attributes `instance`, `module`,
`kind`, `direction`, `width`, `file`, `line`, `register`; edges carry `role` (data / control
/ clock), `kind`, `registered`, `file`, `line`. A subtree graph keeps the signals just
outside it as boundary nodes. `slang-scope graph --format json` writes the same thing as
node-link JSON for `networkx.node_link_graph(data, edges="links")`, with no networkx needed
on the writing side. `binds=False` / `--no-binds` gives the design without its bound
monitors, which is the one a synthesis netlist comes from.

What a Verdi NPI script usually asks for, and where it is here:

| NPI | slang-scope |
|---|---|
| hierarchy tree, instance handle by name | `Design.tops`, `Instance.children / parent / walk()`, `Design.instance()` |
| module of an instance, parameter values | `Instance.module`, `.params`, `.overridden_params`, `.localparams` |
| ports, nets, variables of a scope | `Instance.ports`, `.signals`, `.interface_ports` |
| high / low connection of a port | `Instance.connections`, `Signal.drivers()` / `.loads()` on the port |
| drivers and loads of a signal | `Signal.drivers()`, `.loads()`, each with source file, line and text |
| fan-in / fan-out cone, trace to registers | `Signal.fanin()`, `.fanout()`, `Design.path()` |
| source location of a declaration or use | `.file` / `.line` everywhere, `refs`, `def` |
| assertions and what they monitor | `Design.assertions()`, `asserts` |
| bind-inserted instances | `Design.binds()`, `Instance.bind`, `Step.bound`, `binds` |
| clock domain of a register | `Design.registers()`, `Signal.source()`, `regs --roots` |

Not covered: anything that needs simulation results (waveform values, active drivers at a
time) and coverage data.

## How it works

slang analyses each distinct elaboration of a module once and treats every other identical
instance as a copy. The index does the same: symbols, processes and assignments are stored
per *body* (a definition plus its parameter values), and the instance tree points at bodies.
OpenTitan's `top_earlgrey` has 39 671 instances but 3 936 bodies.

Each assignment is one *flow* with the signals it writes, reads as data, and reads as
control (enclosing `if` / `case` conditions, stored once per condition, and index
expressions). Tracing walks (instance, signal) pairs and crosses instance boundaries
through port connections, interface port bindings and hierarchical references.

`slang-scope schema` prints the tables; `slang-scope sql` queries them directly.

## Ideas taken from C/C++ tools

| From | Taken |
|---|---|
| cscope, GNU Global | build once, small fixed query vocabulary, one hit per line |
| Kythe, SCIP, Sourcetrail | code as a fact database, queried without the compiler |
| CodeQL, Joern | ad hoc queries (plain SQL here) and data-flow tracing |
| cflow, clangd call hierarchy | depth-limited tree; "who instantiates" as "who calls" |
| clangd hover, pahole | resolved facts: widths, parameter values, connections |
| aider repo map | budgeted output: every command has a row limit and says what it cut |
| Yosys `%ci` / `%co`, SDC `all_fanin` | cones that stop at registers |

Left out on purpose: an interactive UI, an LSP server (slang-server exists), trigram text
search (`rg` exists), structural pattern rewriting, a daemon.

## Tested how

- About 300 tests: a multi-file fixture design, a bind fixture, a "zoo" with one of every
  construct (generate if / case / for, interface arrays, generic interface ports, instance
  arrays, unions, type parameters, tri-states, gates, UDPs, tasks, queues, programs,
  checkers, covergroups, aliases), and one inline regression test for every failure seen on
  real code.
- `build --self-check` compares the drivers in the index with slang's own driver analysis
  for every signal. All fixtures must match exactly. On the open designs below: PicoRV32
  337 signals, Ibex 1 932, CVA6 9 434 and OpenTitan 91 223 (with its bind files) all match;
  the AXI library has 4 differences out of 8 514, all in zero-width elaborations where a
  loop body never runs.
- Whole-index invariants (`tests/invariants.py`, runs on any index): if B is a load of A
  then A is a driver of B and the reverse, every name the tool prints resolves back to the
  same bits, bit ranges stay inside their signals, the instance tree is consistent.
- Every command on every signal and instance of the fixtures, and on samples of the real
  designs: no crash, no empty answer.

## Measured

On an 8-core laptop, pyslang 12.2:

| Design | Instances | Bodies | Build | Index |
|---|---|---|---|---|
| PicoRV32 | 6 | 5 | 0.1 s | 0.5 MB |
| Ibex (`ibex_top`) | 37 | 29 | 0.3 s | 1.8 MB |
| CVA6 (`cva6_example_axi`) | 483 | 221 | 0.7 s | 7.6 MB |
| OpenTitan (`top_earlgrey`) | 39 671 | 3 936 | 8.5 s | 114 MB |
| OpenTitan with its 60 bind files | 40 116 | 4 107 | 9 s | 127 MB |

`--self-check` adds slang's analysis pass to the build (OpenTitan: 22 s in all). Queries
take 40 to 120 ms including Python start-up. `path` between distant signals in OpenTitan
takes up to 5 s and gives up after 40 000 signals. Whole-design listings on OpenTitan:
`regs --roots` 25 s (20 500 registers), `asserts` 22 s (62 000 assertions); one IP block
takes about a second.

## Limits

- No incremental update: `build` rebuilds everything. Elaboration is global.
- Only elaborated code is in the index: generate branches that are off, `if` branches under
  a constant-false parameter, and modules outside the tops are not.
- Uses of a parameter or typedef inside declarations (port widths, dimensions) are not
  references in the index, because slang resolves them into types.
- Bit ranges: exact through selects, concatenations and port connections made of them. A
  port connected to any other expression widens to the whole signal and is marked
  `[widened]`. Inside a module an assignment connects the ranges it names, not single bits.
- A procedural `for` loop is not unrolled; an assignment in it counts as one driver.
- Unknown modules are black boxes with unknown port directions; traces stop there and say so.
- Class-based testbench code is indexed as declarations only. Checkers are inlined into the
  instance that contains them. A parameter set by `defparam` has the right value but is not
  marked as overridden.
