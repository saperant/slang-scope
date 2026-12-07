---
name: slang-scope
description: Explore SystemVerilog / Verilog RTL with an elaborated index instead of grep. Use when a question depends on the instance hierarchy, resolved parameters, or on what drives or reads a signal across module boundaries.
---

# slang-scope

`slang-scope` answers questions about RTL that text search cannot: which instances exist and
with which parameter values, what drives a signal through ports and interfaces, what a
signal fans out to. It elaborates the design once with slang and stores the facts in
`.slang-scope/index.db`; every query after that takes about 50 ms.

Use `rg` for free text, comments, and uses of a parameter inside declarations (port widths,
type dimensions): those are not in the index.

## Build the index

Everything after `build` is passed to slang unchanged.

```
slang-scope build -f files.f --top soc_top
slang-scope build rtl/*.sv +incdir+rtl/include -DSYNTHESIS --top core
```

The build keeps going on imperfect input: missing files, unknown modules (they become
black boxes) and slang errors are recorded, not fatal. Run `slang-scope status` first in a
new session: it shows the tops, what is missing, and whether the index is stale. Rebuild
after the sources change; there is no incremental update.

Without `--top`, every module that nobody instantiates is a top. A module outside every top
is listed by `def` but has no signals in the index.

## Names

- Instance or signal by full path: `soc_top.u_core.u_fifo.wr_ptr_q`
- Signal by module: `fifo.wr_ptr_q` (any instance of that module)
- Package member: `soc_pkg::state_e`
- Bare name or wildcard: `wr_ptr_q`, `*fifo*`
- Bit select on trace commands: `soc_top.bus[7:0]`

If a name is ambiguous the tool lists the candidates instead of guessing.

## Which command

| Question | Command |
|---|---|
| What is in this design? | `status`, `tree --depth 2`, `files` |
| Where is X defined? (module, signal, parameter, type, enum value, function, macro) | `def X` |
| Where is X used? | `refs X` (`--role w` for writes only) |
| Where is module M instantiated, with which parameters? | `insts M` |
| What is inside module M? | `outline M` (also a package or a file) |
| Parameters and port connections of one instance | `show top.u_x` |
| What assigns this signal? | `drivers PATH` |
| What reads this signal? | `loads PATH` (`--clocks` to include clocked processes) |
| Which logic feeds this signal, back to the registers? | `fanin PATH` |
| What does this signal affect? | `fanout PATH` |
| How does A reach B? | `path A B` |
| Anything else | `sql "SELECT ..."` with `schema` |

Options on every query: `--limit N` (default 60 rows, 0 = all), `--json`, `--db FILE`.
`fanin` / `fanout` also take `--depth N`, `--through-regs`, `--data-only`.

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
  assignment and the index of the target.
- `.name` is a signal in the same instance as the one you asked about; append it to that
  instance path to query it.
- In `fanin` / `fanout`: `<-` data, `<?` control, `[reg]` a register where the cone stops,
  `[...]` cut by `--depth`, `[primary input]` / `[primary output]` a port of a top.
- "N instances share this elaboration" means the answer holds for all of them; pass a full
  instance path to follow one specific instance through the hierarchy.

## Limits

- Tracing is per signal and bit range, not a gate-level netlist. A bit select survives
  inside a module but widens to the whole port when it crosses an instance boundary.
- A black box stops a trace: its port directions are unknown. The output says so.
- `path` gives up after 40 000 signals; narrow down with `fanin` / `fanout` then.
