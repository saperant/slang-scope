module channel
  import soc_pkg::*;
(
  input  logic       clk_i,
  input  logic       rst_ni,
  input  req_t       req_i,
  output logic [7:0] data_o,
  output state_e     state_o
);
  state_e state_q, state_d;
  logic   empty;
  logic   pop;

  always_comb begin
    state_d = state_q;
    pop     = 1'b0;
    unique case (state_q)
      StIdle: if (req_i.valid) state_d = StRun;
      StRun: begin
        pop = !empty;
        if (empty) state_d = StDone;
      end
      default: state_d = StIdle;
    endcase
  end

  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) state_q <= StIdle;
    else         state_q <= state_d;
  end

  fifo #(
    .Width(8),
    .Depth(2)
  ) u_fifo (
    .clk_i,
    .rst_ni,
    .push_i (req_i.valid),
    .data_i (incr(req_i.data)),
    .pop_i  (pop),
    .data_o (data_o),
    .empty_o(empty)
  );

  assign state_o = state_q;
endmodule
