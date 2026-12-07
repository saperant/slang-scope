`include "defs.svh"

module soc_top
  import soc_pkg::*;
#(
  parameter int FifoDepth = 8
) (
  input  logic                clk_i,
  input  logic                rst_ni,
  input  logic [`DATA_W-1:0]  seed_i,
  input  req_t [NumChannels-1:0] req_i,
  output logic [NumChannels-1:0][7:0] chan_data_o,
  output logic [7:0]          result_a_o,
  output logic [7:0]          result_b_o,
  output logic [7:0]          sum_o,
  output logic                dbg_o,
  output logic                gate_o,
  output logic [7:0]          ext_o
);
  state_e [NumChannels-1:0] chan_state;

  for (genvar i = 0; i < NumChannels; i++) begin : gen_chan
    channel u_channel (
      .clk_i,
      .rst_ni,
      .req_i  (req_i[i]),
      .data_o (chan_data_o[i]),
      .state_o(chan_state[i])
    );
  end

  bus_if #(.W(8)) bus_a (.clk(clk_i));
  bus_if #(.W(8)) bus_b (.clk(clk_i));

  producer u_producer (.bus(bus_a), .seed_i(seed_i));
  bridge   u_bridge   (.bus(bus_b), .seed_i(chan_data_o[0]));
  consumer u_consumer_a (.bus(bus_a), .result_o(result_a_o));
  consumer u_consumer_b (.bus(bus_b), .result_o(result_b_o));

  // net declaration assignment
  wire [7:0] sum_w = result_a_o + result_b_o;
  logic [7:0] sum_q;
  `FF(sum_q, sum_w, clk_i)
  assign sum_o = sum_q;

  // hierarchical reference into an instance that shares its elaboration with others
  assign dbg_o = gen_chan[3].u_channel.u_fifo.empty_o;

  // gate primitive
  and u_and (gate_o, seed_i[0], seed_i[1]);

  // a module that is not part of the file list
  ext_ip #(.Mode(2)) u_ext (
    .clk_i (clk_i),
    .din_i (sum_q),
    .dout_o(ext_o)
  );
endmodule
