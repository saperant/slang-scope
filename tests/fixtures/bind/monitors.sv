interface probe_if(input logic clk); logic hit; endinterface
module fifo_mon #(parameter int W = 4)(input logic clk, input logic rst_n, input logic push,
    input logic full, input logic [W-1:0] mem_peek);
  logic overflow;
  assign overflow = push & full;
  a_no_overflow: assert property (@(posedge clk) disable iff (!rst_n) !(push && full));
  c_push: cover property (@(posedge clk) push ##1 !push);
  logic [W-1:0] last;
  always_ff @(posedge clk) if (push) last <= mem_peek;
endmodule
module core_mon(input logic clk, input logic fa_full, input logic [3:0] y);
  logic seen;
  always_ff @(posedge clk) seen <= fa_full | (|y);
endmodule
// bind to every instance of a module
bind fifo fifo_mon #(.W(W)) u_mon(.clk, .rst_n, .push, .full, .mem_peek(mem));
// bind to one instance by path, with a hierarchical reference in the connection
bind top.u_c1 core_mon u_core_mon(.clk(clk), .fa_full(u_fa.full), .y(y));
// bind of an unknown module
bind core missing_checker u_chk(.clk(clk), .a(a));
// bind an interface
bind core probe_if u_probe(.clk(clk));
