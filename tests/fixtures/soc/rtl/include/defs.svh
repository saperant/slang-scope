`ifndef DEFS_SVH
`define DEFS_SVH
`define DATA_W 8
`define FF(q, d, clk) \
  always_ff @(posedge clk) q <= d;
`endif
