// Passes its interface port straight down, so the binding has to be followed two levels.
module bridge (
  bus_if.master      bus,
  input  logic [7:0] seed_i
);
  producer u_producer (
    .bus   (bus),
    .seed_i(seed_i)
  );
endmodule
