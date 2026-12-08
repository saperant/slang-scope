module fifo #(parameter int W = 4)(input logic clk, input logic rst_n, input logic push,
    input logic [W-1:0] din, output logic [W-1:0] dout, output logic full);
  logic [W-1:0] mem;
  logic         vld;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) vld <= 1'b0;
    else if (push) begin mem <= din; vld <= 1'b1; end
  assign dout = mem;
  assign full = vld;
endmodule
module core(input logic clk, input logic rst_n, input logic [3:0] a, output logic [3:0] y,
            output logic [7:0] z);
  logic full_a, full_b;
  fifo           u_fa(.clk, .rst_n, .push(a[0]), .din(a), .dout(y), .full(full_a));
  fifo #(.W(8))  u_fb(.clk, .rst_n, .push(a[1]), .din({a, a}), .dout(z), .full(full_b));
endmodule
module top(input logic clk, input logic rst_n, input logic [3:0] a, output logic [3:0] y,
           output logic [7:0] z, output logic [3:0] y2, output logic [7:0] z2);
  core u_c0(.clk, .rst_n, .a, .y, .z);
  core u_c1(.clk, .rst_n, .a(~a), .y(y2), .z(z2));
endmodule
