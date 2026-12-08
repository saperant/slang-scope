// leaf cells of the zoo: one construct each
module z_reg #(parameter int W = 8, parameter logic [W-1:0] RST = '0) (
  input  logic         clk,
  input  logic         rst_n,
  input  logic         en,
  input  logic [W-1:0] d,
  output logic [W-1:0] q
);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) q <= RST;
    else if (en) q <= d;
  end
endmodule

module z_latch (input logic g, input logic d, output logic q);
  always_latch if (g) q = d;
endmodule

module z_tri (input logic oe, input logic d, inout wire pad, output logic rd);
  assign pad = oe ? d : 1'bz;
  assign rd  = pad;
endmodule

primitive z_udp_mux (output y, input s, input a, input b);
  table
    0 ? 0 : 0;
    0 ? 1 : 1;
    1 0 ? : 0;
    1 1 ? : 1;
  endtable
endprimitive

module z_gates (input logic a, input logic b, input logic s, output wire y, output wire n,
                output wire m);
  wire t;
  and  g_and (t, a, b);
  not  g_not (n, t);
  bufif1 g_buf (y, t, s);
  z_udp_mux g_udp (m, s, a, b);
endmodule

module z_src (stream_if.src s, input logic [7:0] seed, input logic go);
  assign s.valid = go;
  assign s.data  = seed + 8'd1;
endmodule

module z_dst (stream_if.dst s, output logic [7:0] got, output logic busy);
  assign s.ready = 1'b1;
  always_ff @(posedge s.clk) if (s.fire) got <= s.data;
  assign busy = s.busy();
endmodule

// generic interface port
module z_tap (interface tap, output logic seen);
  assign seen = tap.valid;
endmodule

module z_param_type #(parameter type T = logic [3:0], parameter int N = 2) (
  input  T [N-1:0] in_i,
  output T         out_o
);
  always_comb begin
    out_o = '0;
    for (int i = 0; i < N; i++) out_o ^= in_i[i];
  end
endmodule

module z_mem #(parameter int AW = 4, parameter int DW = 8) (
  input  logic          clk,
  input  logic          we,
  input  logic [AW-1:0] waddr,
  input  logic [DW-1:0] wdata,
  input  logic [AW-1:0] raddr,
  output logic [DW-1:0] rdata
);
  logic [DW-1:0] mem [2**AW];
  always @(posedge clk) if (we) mem[waddr] <= wdata;
  assign rdata = mem[raddr];
  initial begin
    for (int i = 0; i < 2**AW; i++) mem[i] = '0;
  end
endmodule
