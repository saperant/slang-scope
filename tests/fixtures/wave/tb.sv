// Testbench that wrote wave.vcd and wave.fst (Icarus Verilog 12):
//   iverilog -g2012 -DDUMPFILE='"wave.vcd"' -o sim wave_pkg.sv counter.sv wave_top.sv tb.sv
//   vvp -n sim
//   iverilog -g2012 -DDUMPFILE='"wave.fst"' -o sim wave_pkg.sv counter.sv wave_top.sv tb.sv
//   vvp -n sim -fst
module tb;
  logic clk = 0, rst_ni = 0, start = 0;
  logic [7:0] data = 8'h00;
  logic [1:0] sel = 0;
  logic [7:0] out;
  logic done;
  wave_top dut (.clk_i(clk), .rst_ni, .start_i(start), .data_i(data), .sel_i(sel),
                .out_o(out), .done_o(done));
  always #5 clk = ~clk;
  initial begin
    $dumpfile(`DUMPFILE);
    $dumpvars(0, tb);
    #12 rst_ni = 1;
    #10 start = 1; data = 8'h3c;
    #10 start = 0;
    #10 data = 8'h00;
    #10 sel = 2'd1;
    #30 sel = 2'd2;
    #20 sel = 2'd3;
    #20 $finish;
  end
endmodule
