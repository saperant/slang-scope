module sync2 (input logic clk_i, input logic rst_ni, input logic d_i, output logic q_o);
  logic meta_q;
  always_ff @(posedge clk_i or negedge rst_ni)
    if (!rst_ni) begin meta_q <= 1'b0; q_o <= 1'b0; end
    else begin meta_q <= d_i; q_o <= meta_q; end
endmodule
module shsync (input logic clk_i, input logic d_i, output logic q_o);
  logic [1:0] sh_q;
  always_ff @(posedge clk_i) sh_q <= {sh_q[0], d_i};
  assign q_o = sh_q[1];
endmodule
module cdc_top (input logic clk_a, input logic clk_b, input logic rst_an, input logic rst_bn,
                input logic [7:0] din, input logic en, output logic [7:0] dout, output logic o2,
                output logic loop_o, input logic nc_i);
  typedef enum logic [1:0] {Idle, Send, Wait} st_e;
  st_e st_q, st_d;
  logic [7:0] a_q, b_q, b2_q;
  logic req_a_q, req_b, req_b2, flag_q, one_q, gclk, norst_q;
  logic nodrv, dangling, multi, l1, l2, selfy;
  logic [3:0] mem [4];
  always_ff @(posedge clk_a or negedge rst_an)
    if (!rst_an) begin a_q <= '0; req_a_q <= 1'b0; end
    else begin a_q <= din; req_a_q <= en; end
  sync2 u_sync (.clk_i(clk_b), .rst_ni(rst_bn), .d_i(req_a_q), .q_o(req_b));
  shsync u_sh (.clk_i(clk_b), .d_i(req_a_q), .q_o(req_b2));
  // data crossing gated by a synchronized request: logic
  always_ff @(posedge clk_b or negedge rst_bn)
    if (!rst_bn) b_q <= '0;
    else if (req_b) b_q <= a_q;
  // straight but single flop
  always_ff @(posedge clk_b) one_q <= req_a_q;
  // combinational merge
  always_ff @(posedge clk_b) flag_q <= req_a_q & a_q[0];
  // gated clock, no reset
  assign gclk = clk_b & en;
  always_ff @(posedge gclk) norst_q <= b_q[0];
  always_ff @(posedge clk_b) b2_q <= b_q;   // reset crossing: b_q has rst_bn, b2_q none
  assign dout = b2_q;
  assign o2 = nodrv | one_q | flag_q | norst_q | req_b2;
  assign dangling = en;
  always @(posedge clk_b) multi = en;
  always @(posedge clk_a) multi = din[0];
  assign l1 = l2 & en;
  assign l2 = l1 | din[1];
  always_comb begin selfy = 1'b0; if (en) selfy = selfy | din[2]; end
  assign loop_o = l1 ^ selfy;
  always_ff @(posedge clk_a) mem[din[1:0]] <= din[3:0];
  always_comb begin
    st_d = st_q;
    unique case (st_q)
      Idle: if (en) st_d = Send;
      Send: if (req_b && din[0]) st_d = Wait; else if (din[7]) st_d = Idle;
      Wait: st_d = Idle;
      default: ;
    endcase
  end
  always_ff @(posedge clk_a or negedge rst_an)
    if (!rst_an) st_q <= Idle; else st_q <= st_d;
  sync2 u_float (.clk_i(clk_b), .rst_ni(rst_bn), .d_i(), .q_o());
endmodule
