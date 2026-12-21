# slang-scope

> **slang-scope has moved to [saperant/hdl-scope](https://github.com/saperant/hdl-scope/tree/main/packages/slang-scope).**
> Development, issues and releases continue there, with this repository's history. The code
> here stays as it was at the move. To install from the new place:
>
> ```
> uv tool install 'git+https://github.com/saperant/hdl-scope#subdirectory=packages/slang-scope'
> ```

Cscope-style exploration of SystemVerilog / Verilog RTL, built on
[slang](https://github.com/MikePopoloski/slang) and meant for AI agents working in large
code bases.

Text search cannot answer the questions that matter in RTL: which parameter values an
instance got, which generate branch is active, what drives a signal three levels up the
hierarchy, which monitors a bind directive attached, which registers sample another clock
domain. slang-scope elaborates the design once, stores the result as facts in SQLite, and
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

$ slang-scope fsm channel
rtl/channel.sv:10: soc_top.gen_chan[0].u_channel.state_q  fsm, 3 states (soc_pkg::state_e), next state in state_d, reset to StIdle  (x4 instances)
    StIdle -> StRun             if req_i.valid  (rtl/channel.sv:18)
    StRun -> StDone             if empty  (rtl/channel.sv:21)
    StDone (default) -> StIdle  (rtl/channel.sv:23)

$ slang-scope whynot ibex_multdiv_slow
rtl/ibex_ex_block.sv:130: generate block gen_multdiv_slow in ibex_ex_block is off: it needs (RV32M == RV32MSlow), with RV32M = 2 (set by the instantiation)
    in ibex_top.u_ibex_core.ex_block_i
    it would instantiate: multdiv_i (ibex_multdiv_slow)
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
| `rebuild [--if-stale]` | the same build again, from any directory; every query takes `--rebuild-if-stale` |
| `status`, `files`, `diags` | what the index holds, what slang complained about, staleness |
| `def NAME` | where a module, signal, parameter, type, enum value, function or macro is defined |
| `refs NAME` | every use, tagged read / write / ctrl / port / inst / type / macro; for a parameter also port widths, generate conditions and overrides (`--role w`) |
| `insts MODULE` | instantiation sites with resolved parameters |
| `tree [PATH]` | instance hierarchy, identical siblings folded, bound instances marked (`--format dot` / `mermaid`: a diagram) |
| `binds [PATTERN]` | bind directives and the instances each one created |
| `show PATH` | parameters and port connections of an instance, or a signal summary |
| `outline NAME` | ports, signals, processes and children of a module; a package; a file |
| `drivers` / `loads PATH` | one step back / forward, across ports, interfaces and binds |
| `fanin` / `fanout PATH` | the cone up to the registers |
| `path A B` | shortest path, data and control steps told apart (`--data-only`, `--avoid SIGNAL`) |
| `asserts [INSTANCE]` | assertions, assumptions and covers, with the signals they read |
| `regs [INSTANCE]` | flops and latches with clock and asynchronous reset (`--roots`: where those are generated; `--no-binds`: without monitors) |
| `cdc [INSTANCE]` | registers fed from another clock domain, each tagged sync / 1-flop / logic (`--unsynced`; `--resets`: reset domains; `--baseline`, `--fail` as for `check`) |
| `check [INSTANCE]` | combinational loops, variables with several drivers, undriven and unread signals, floating inputs, flops without a reset value (`--only CATEGORY`; `--write-baseline FILE` / `--baseline FILE` to accept known findings, `--fail`: exit status 3 when anything is left, for CI) |
| `fsm [INSTANCE]` | state machines: states, reset state, transitions with their conditions (`--format dot` / `mermaid`: state diagrams; `--cover`: the states and transitions a simulation went through) |
| `at FILE:LINE` | what a source line is in the elaborated design: module and instance count, process, signals written and read, the conditions around it, declarations, instantiations (`show FILE:LINE` too) |
| `whynot NAME` | why an instance, block or module is not in the design: the generate branch that is off and the parameter behind it, a skipped `` `ifdef ``, a module outside the tops (also `file:line`) |
| `wave FILE` | attach a simulation dump (VCD built in; FST and GHW with `pip install slang-scope[wave]`) and map its scopes onto the design |
| `value SIGNAL` | a signal's changes in the dump (`--from`, `--to`), the intervals it `--eq` a value (`--eq Done`, `--eq 0x1f`), or its value `--at TIME`; signals the dump lacks (unpacked arrays) are derived from their drivers |
| `why SIGNAL --at TIME` | why a signal has its value: the assignment that ran, each condition around it with the values it saw, a register's clock edge, and the same for the inputs (`--depth`, `--all`) |
| `names NAME` | what a signal is called after synthesis (SDC, flattened, Yosys), and back from a netlist or timing-report name to the RTL |
| `diff OLD.db [INSTANCE]` | what changed since an older index: instances, parameters, ports, signals, drivers, connections (`diff --against REF`: since a git revision) |
| `graph [INSTANCE]` | signal-flow edges as text or networkx node-link JSON |
| `macros`, `includes` | preprocessor |
| `sql`, `schema` | everything else |
| `mcp` | the same commands as MCP tools on stdio, for agents |
| `batch [FILE]` | many queries in one call, one per line from a file or stdin (`--json`: one list) |
| `completion bash` / `zsh` | shell completion of commands, options, instance paths, signals and files: `eval "$(slang-scope completion bash)"` |

A signal can be narrowed the way the source writes it: `bus[7:0]`, `mem[3]`,
`req_i[1].data`, `reg2hw.ctrl.en`. Bit ranges are followed through port connections, so a
trace through one field of a struct port does not pick up the other fields.

## In scripts, CI and the shell

- `slang-scope mcp` serves the commands as tools of a Model Context Protocol server on
  stdio, in a process that stays warm: `claude mcp add slang-scope -- slang-scope mcp --cwd
  /path/to/design`. The `slang_scope` tool takes a command line (`fanin top.x --depth 3`),
  `slang_scope_batch` several; their description is a short guide to the commands.

- `--json` gives records on every query. An error is then a JSON document on stdout too:
  `{"error": ..., "candidates": [...]}` for an ambiguous name, `"suggestions"` for one that
  matched nothing. A stale index adds `"stale": [files]`. `status --json` has the facts
  under `"status"`.
- `batch` runs many queries in one call, which saves an agent one tool call per query:
  `printf 'drivers top.a\nfanin top.b\n' | slang-scope batch`.
- `check` and `cdc` take `--fail` (exit status 3 when anything is found) and a baseline of
  accepted findings: `check --write-baseline check.base` once, then
  `check --baseline check.base --fail` in CI shows only new findings. A baseline line is
  the finding's key (`unread top.u_x.spare_q`, `logic top.b.cnt_q <- top.a.data_q`) and may
  use `*` and `?`.
- A typo gets close names: `show soc_top.u_brige` answers `did you mean: soc_top.u_bridge`.
- `tree` and `fsm` draw: `fsm channel --format mermaid` gives a state diagram to paste into
  a review, `--format dot` one for Graphviz.
- `eval "$(slang-scope completion bash)"` (or `zsh`) completes commands, options, instance
  paths one level at a time, signals of an instance and the files of the build.
- The index is stale when the contents of a source or command file changed: a `touch` or a
  `git checkout` that leaves the contents as they were does not count.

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
for c in d.crossings():                  # clock domain crossings (resets=True: reset domains)
    c.signal, c.source, c.kind, c.src_domain, c.dst_domain
d.findings("soc_top", only=["unread"])   # .category .path .text .file .line .instances
for m in d.state_machines():             # .signal .next .states .reset .transitions .notes
    m.transitions                        # (from, to, condition, file, line)

g = d.graph("soc_top.u_bridge")          # networkx.MultiDiGraph (pip install slang-scope[graph])
```

Every `if`, `case` and loop condition is also stored as a tree that a program can evaluate,
for example against a simulation trace, to tell which branch ran (`ctx.expr`, a JSON column).
Each node carries its width and signedness as slang elaborated them, with explicit
conversions where operands are extended. Parameters and enum values are folded into
constants. Signals are referenced in the `access` table's target encoding.
`slang_scope.exprtree` documents the nodes and has a reference evaluator with SystemVerilog's
4-state rules:

```python
import json
from slang_scope.exprtree import evaluate, case_item

tree = json.loads(expr)                  # SELECT expr FROM ctx WHERE id=?
evaluate(tree, lambda ref: values[ref])  # Bits: .w .v .x .z, str() gives 0 1 x z
case_item(case_tree, lambda ref: values[ref])  # the item a case takes, -1 the default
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
| registers that cross clock domains | `Design.crossings()`, `cdc` |
| state machines | `Design.state_machines()`, `fsm` |
| name of a signal in the netlist | `names` |

Not covered: coverage databases (UCDB and the like). Simulation results are read from a
VCD or FST dump: see "Waveforms" below.

## Waveforms

A dump from any simulator answers questions that need values. `wave` attaches it once and
finds the scope of each top by the names in it (`tb.dut`, Verilator's `TOP.top`); `--scope
TOP=SCOPE` says it when the guess is wrong.

```
$ slang-scope wave sim.vcd
waveform sim.vcd (vcd, timescale 1ns, 30 variables, ends at 122)
  wave_top is tb.dut

$ slang-scope why wave_top.done_o --at 80
wave_top.done_o = 1 at 80
    assign
    wave_top.sv:54: assign done_o = (state_q == Done);
    wave_top.state_q = Done (2'h3) at 80
        always_ff @(posedge clk_i or negedge rst_ni), set by the posedge clk_i at 75
        wave_top.sv:17: else state_q <= state_d;
            if not (!rst_ni): yes  (rst_ni = 1)
        wave_top.state_d = Done (2'h3) just before 75
            always_comb
            wave_top.sv:25: Run: if (cnt[0] == 4'd3) state_d = Done;
                case (state_q) is Run: yes  (state_q = Run (2'h2))
                if (cnt[0] == 4'd3): yes  (cnt[0] = 4'h3)

$ slang-scope fsm --cover
wave_top.sv:10: wave_top.state_q  4/4 states, 4/4 transitions
    Idle         entered x2, first at 5
    ...
```

`why` evaluates the stored condition trees with the dump's values: for a combinational
signal at the time asked, for a register just before the clock edge that set its current
value (the asynchronous reset as it was at the edge). Of several assignments in one process
the last that ran wins, as in simulation; `--all` shows the others and the condition that
stopped each. A signal the dump does not have, such as an unpacked array that Icarus does
not write, is put together from what drives each element when that is a plain connection.
Enum values are shown by name.

## Reviewing a change

`diff` compares two indexes, so a review can ask what a change did to the design instead of
to the text. `--against` makes the older one from a git revision: it runs the build this
index came from again in a temporary worktree of that revision, and keeps the result next to
the index (`.slang-scope/base-<commit>-<build>.db`) for the next time:

```
slang-scope build -f files.f --top soc_top
slang-scope diff --against main
```

An index from anywhere else works too: `slang-scope diff /tmp/base.db`.

```
~param    soc_top.gen_chan[0].u_channel.u_fifo.Depth  2 -> 4  (and 3 more instances)
~signal   soc_top.gen_chan[0].u_channel.u_fifo.count_q  var logic[1:0] -> var logic[2:0]  (and 3 more instances)
~drivers  soc_top.gen_chan[0].u_channel.state_d  4 -> 4 drivers
      - always_comb = StDone if empty state_q
      + always_comb = StDone if empty req_i state_q  (and 3 more instances)
+inst     soc_top.u_consumer_c  consumer
```

Lines that only moved are not a difference; an assignment that reads another signal, or
sits under another condition, is. A change inside a module is listed once per elaboration.

## How it works

slang analyses each distinct elaboration of a module once and treats every other identical
instance as a copy. The index does the same: symbols, processes and assignments are stored
per *body* (a definition plus its parameter values), and the instance tree points at bodies.
OpenTitan's `top_earlgrey` has 39 671 instances but 3 936 bodies.

Each assignment is one *flow* with the signals it writes, reads as data, and reads as
control (enclosing `if` / `case` conditions, stored once per condition, and index
expressions). Tracing walks (instance, signal) pairs and crosses instance boundaries
through port connections, interface port bindings and hierarchical references.

The conditions form a tree per process, and the tree keeps which branch a flow is in: the
`else` of an `if`, the item of a `case` over an enum or over named constants, and the arm
of any other `case`. With the
right-hand side of each assignment that is a constant, that is all `fsm` needs. `cdc` and
the loop search of `check` walk the same driver relation as `fanin`, once per signal
(Tarjan's algorithm: a combinational loop is a strongly connected component, and every
signal in one has the same set of source registers).

Generate constructs are stored with their condition whether they are on or off, and the
`` `ifdef `` regions of every file come from a lexical scan; `whynot` reads those. References
to parameters, types, enum values and functions are completed from the syntax tree by name,
because slang folds them into types and constants before the AST exists.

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
| lint and CDC tools (Verilator, SpyGlass) | `check` and `cdc`: a small fixed set of structural findings, each with its blind spots stated |
| `git diff`, `nm` across two builds | `diff`: compare facts, not text |

Left out on purpose: an interactive UI, an LSP server (slang-server exists), trigram text
search (`rg` exists), structural pattern rewriting, a daemon.

## Tested how

- About 355 tests: a multi-file fixture design, a bind fixture, a two-clock fixture with
  one of every crossing and finding, a "zoo" with one of every
  construct (generate if / case / for, interface arrays, generic interface ports, instance
  arrays, unions, type parameters, tri-states, gates, UDPs, tasks, queues, programs,
  checkers, covergroups, aliases), and one inline regression test for every failure seen on
  real code.
- `build --self-check` compares the drivers in the index with slang's own driver analysis
  for every signal. All fixtures must match exactly. On the open designs below: PicoRV32
  337 signals, Ibex 1 932, CVA6 9 434 and OpenTitan 91 223 (with its bind files) all match;
  the AXI library has 4 differences out of 8 514, all in zero-width elaborations where a
  loop body never runs.
- The condition trees are evaluated against slang's own constant evaluation: random 4-state
  values for the signals, about 65 expressions that cover every operator, the sizing and
  signedness rules, dynamic and part selects, packed structs and `inside`.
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
take 40 to 120 ms including Python start-up. The table was measured before version 0.2, which adds a name scan of every definition and
of every `ifdef` region to the build: on Ibex the indexing step went from 0.23 s to 0.41 s
(the whole build from about 0.4 s to 0.6 s) and the index grew by a tenth. OpenTitan has
not been measured again. `cdc`, `check` and `fsm` take 0.2 to 0.4 s on all of Ibex;
they walk every signal below the instance given, so name a block on a large design.
`path` between distant signals in OpenTitan
takes up to 5 s and gives up after 40 000 signals. Whole-design listings on OpenTitan:
`regs --roots` 25 s (20 500 registers), `asserts` 22 s (62 000 assertions); one IP block
takes about a second.

## Limits

- No incremental update: `build` rebuilds everything. Elaboration is global.
- Only elaborated code has signals and data flow in the index: generate branches that are
  off, `if` branches under a constant-false parameter, and modules outside the tops do
  not. A generate branch that is off is known by name, condition and the instances it would
  make (`whynot`), and names used in it are found by `refs`.
- References to parameters, types, enum values and functions are matched by name from the
  scope of the module, so a local of the same name inside a function or a block is counted
  as a use of the outer one.
- `cdc` knows clocks only by where they are generated. It does not know which clocks are
  synchronous to each other, so a gated or divided clock is reported against its source,
  and it recognises a synchronizer only as flops in a row (not a handshake, a gray-coded
  pointer or a qualified data bus: those show up as `[logic]`).
- `check` works on signals and bit ranges, not gates. `noreset` means "never assigned a
  constant", which is also true of a data-path flop that needs no reset; `unread` leaves
  out names containing `unused`.
- `fsm` reads transitions as written: `state_d = cond ? A : B` is shown as an expression,
  and a state encoded in several registers is not recognised as one machine.
- `names` prints the usual conventions of synthesis tools; it has not seen the netlist.
- `` `ifdef `` regions come from a lexical scan: whether a macro that some file defines is
  in effect at a given line depends on compile order, and `whynot` says "may be skipped"
  then.
- Bit ranges: exact through selects, concatenations and port connections made of them. A
  port connected to any other expression widens to the whole signal and is marked
  `[widened]`. Inside a module an assignment connects the ranges it names, not single bits.
- A procedural `for` loop is not unrolled; an assignment in it counts as one driver.
- Unknown modules are black boxes with unknown port directions; traces stop there and say so.
- Class-based testbench code is indexed as declarations only. Checkers are inlined into the
  instance that contains them. A parameter set by `defparam` has the right value but is not
  marked as overridden.

## License

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 Saku Rantamäki.
