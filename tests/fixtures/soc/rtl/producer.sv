module producer (
  bus_if.master      bus,
  input  logic [7:0] seed_i
);
  assign bus.data  = seed_i ^ 8'h5a;
  assign bus.valid = bus.ready;
endmodule
