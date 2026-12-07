interface bus_if #(
  parameter int W = 8
) (
  input logic clk
);
  logic [W-1:0] data;
  logic         valid;
  logic         ready;

  modport master(output data, valid, input ready);
  modport slave(input data, valid, output ready);
endinterface
