# slang-scope

Cscope-style exploration of SystemVerilog / Verilog RTL, built on
[slang](https://github.com/MikePopoloski/slang) and meant for AI agents working in large
code bases.

Text search cannot answer the questions that matter in RTL: which parameter values an
instance got, which generate branch is active, what drives a signal three levels up the
hierarchy. slang-scope elaborates the design once, stores the result as facts in SQLite, and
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
| `build <slang args>` | elaborate and write `.slang-scope/index.db` |
| `status`, `files`, `diags` | what the index holds, what slang complained about, staleness |
| `def NAME` | where a module, signal, parameter, type, enum value, function or macro is defined |
| `refs NAME` | every use, tagged read / write / ctrl / port / inst / type / macro |
| `insts MODULE` | instantiation sites with resolved parameters |
| `tree [PATH]` | instance hierarchy, identical siblings folded |
| `show PATH` | parameters and port connections of an instance, or a signal summary |
| `outline NAME` | ports, signals, processes and children of a module; a package; a file |
| `drivers` / `loads PATH` | one step back / forward, across ports and interfaces |
| `fanin` / `fanout PATH` | the cone up to the registers |
| `path A B` | shortest data-flow path |
| `macros`, `includes` | preprocessor |
| `sql`, `schema` | everything else |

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

## Measured

On an 8-core laptop, pyslang 12.2:

| Design | Instances | Bodies | Build | Index |
|---|---|---|---|---|
| PicoRV32 | 6 | 5 | 0.1 s | 0.5 MB |
| Ibex (`ibex_top`) | 37 | 29 | 0.2 s | 1.7 MB |
| CVA6 (`cva6_example_axi`) | 483 | 221 | 0.8 s | 7.5 MB |
| OpenTitan (`top_earlgrey`) | 39 671 | 3 936 | 9 s | 108 MB |

Queries take 40 to 120 ms including Python start-up. `path` between distant signals in
OpenTitan takes up to 5 s and gives up after 40 000 signals.

## Limits

- No incremental update: `build` rebuilds everything. Elaboration is global.
- Uses of a parameter or typedef inside declarations (port widths, dimensions) are not
  references in the index, because slang resolves them into types.
- A bit select is exact inside a module and widens to the whole port at an instance boundary.
- Unknown modules are black boxes with unknown port directions; traces stop there and say so.
- Class-based testbench code is indexed as declarations only.
