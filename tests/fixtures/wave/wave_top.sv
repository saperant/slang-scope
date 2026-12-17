module wave_top import wave_pkg::*; (
  input  logic       clk_i,
  input  logic       rst_ni,
  input  logic       start_i,
  input  logic [7:0] data_i,
  input  logic [1:0] sel_i,
  output logic [7:0] out_o,
  output logic       done_o
);
  state_e state_q, state_d;
  logic [7:0] data_q;
  logic [3:0] cnt [2];
  logic       busy;

  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) state_q <= Idle;
    else         state_q <= state_d;
  end

  always_comb begin
    state_d = state_q;
    case (state_q)
      Idle: if (start_i) state_d = Load;
      Load: state_d = Run;
      Run:  if (cnt[0] == 4'd3) state_d = Done;
      default: state_d = Idle;
    endcase
  end

  always_ff @(posedge clk_i) begin
    if (state_q == Load) data_q <= data_i;
  end

  assign busy = (state_q == Run);

  for (genvar i = 0; i < 2; i++) begin : gen_cnt
    counter #(.W(4)) u_counter (
      .clk_i, .rst_ni,
      .en_i (busy),
      .clr_i(state_q == Idle),
      .cnt_o(cnt[i])
    );
  end

  always_comb begin
    case (sel_i)
      2'd0:    out_o = data_q;
      2'd1:    out_o = {4'h0, cnt[0]};
      2'd2:    out_o = ~data_q;
      default: out_o = 8'hff;
    endcase
  end

  assign done_o = (state_q == Done);
endmodule
