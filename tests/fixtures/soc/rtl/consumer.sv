module consumer (
  bus_if.slave        bus,
  output logic [7:0]  result_o
);
  assign bus.ready = 1'b1;

  always_comb begin
    result_o = '0;
    if (bus.valid) result_o = bus.data;
  end
endmodule
