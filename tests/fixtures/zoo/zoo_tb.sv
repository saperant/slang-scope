// verification-side constructs bound into the zoo
checker z_checker (logic clk, logic a, logic b);
  a_imp: assert property (@(posedge clk) a |-> b);
endchecker

program z_prog (input logic clk, input logic [7:0] obs);
  logic [7:0] last;
  initial forever @(posedge clk) last = obs;
endprogram

class z_item;
  rand bit [7:0] data;
  function bit [7:0] twice(); return data << 1; endfunction
endclass

module z_scoreboard (input logic clk, input logic [7:0] got, input logic valid);
  logic [7:0] q [$];
  int unsigned n_seen;
  z_item item;
  covergroup cg @(posedge clk);
    cp_got: coverpoint got;
  endgroup
  cg cg_i = new();
  always @(posedge clk) begin
    if (valid) begin
      q.push_back(got);
      n_seen <= n_seen + 1;
    end
  end
  z_checker u_chk (.clk(clk), .a(valid), .b(|got));
endmodule

bind zoo_top z_scoreboard u_sb (.clk(clk), .got(got_o), .valid(bus.fire));
bind z_mem   z_prog       u_prog (.clk(clk), .obs(rdata));
