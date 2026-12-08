interface stream_if #(parameter int W = 8) (input logic clk, input logic rst_n);
  logic         valid;
  logic         ready;
  logic [W-1:0] data;
  logic         fire;

  assign fire = valid & ready;

  modport src (output valid, output data, input ready, input fire);
  modport dst (input clk, input valid, input data, output ready, input fire, import busy);
  modport mon (input valid, input ready, input data, input fire);

  clocking cb @(posedge clk);
    input valid, ready, data;
  endclocking

  function automatic logic busy();
    return valid & ~ready;
  endfunction

  task automatic clear(output logic [W-1:0] d);
    d = '0;
  endtask
endinterface
