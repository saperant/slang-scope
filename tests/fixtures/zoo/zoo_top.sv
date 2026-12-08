`default_nettype wire
`define ZOO_STAGES 3
`define ZOO_CAT(a, b) {a, b}

module zoo_top
  import zoo_pkg::*;
#(
  parameter int  Stages  = `ZOO_STAGES,
  parameter bit  UseXor  = 1'b1,
  parameter int  Mode    = 2
) (
  input  logic        clk,
  input  logic        rst_n,
  input  cmd_t        cmd_i,
  input  logic [7:0]  seed_i,
  input  logic        go_i,
  input  addr_t       addr_i,
  inout  wire         pad_io,
  output logic [7:0]  alu_o,
  output logic [7:0]  pipe_o,
  output logic [7:0]  got_o,
  output logic [7:0]  mem_o,
  output logic [15:0] word_o,
  output logic [3:0]  ptype_o,
  output logic        misc_o,
  output logic [7:0]  \esc$out ,
  output wire  [2:0]  gate_o
);
  // --- function from a package, struct fields
  assign alu_o = alu(cmd_i.op, cmd_i.a, cmd_i.b);

  // --- generate for with a pipeline of registers
  logic [7:0] stage [Stages+1];
  assign stage[0] = alu_o;
  for (genvar g = 0; g < Stages; g++) begin : gen_pipe
    logic en;
    assign en = go_i | (g == 0);
    z_reg #(.W(8), .RST(8'(g))) u_reg (.clk, .rst_n, .en, .d(stage[g]), .q(stage[g+1]));
  end
  assign pipe_o = stage[Stages];

  // --- generate if / else and case
  logic [7:0] mixed;
  if (UseXor) begin : gen_mix
    assign mixed = pipe_o ^ seed_i;
  end else begin : gen_mix
    assign mixed = pipe_o;
  end
  logic [7:0] moded;
  case (Mode)
    1:       begin : gen_mode assign moded = mixed + 8'd1; end
    2:       begin : gen_mode assign moded = mixed << 1;   end
    default: begin : gen_mode assign moded = mixed;        end
  endcase

  // --- interfaces: instance, array of instances, modports, generic interface port
  stream_if #(.W(8)) bus (.clk(clk), .rst_n(rst_n));
  stream_if #(.W(8)) lanes [2] (.clk(clk), .rst_n(rst_n));
  logic busy, seen;
  z_src u_src (.s(bus), .seed(moded), .go(go_i));
  z_dst u_dst (.s(bus), .got(got_o), .busy(busy));
  z_tap u_tap (.tap(bus), .seen(seen));
  logic [7:0] lane_got [2];
  logic [1:0] lane_busy;
  for (genvar l = 0; l < 2; l++) begin : gen_lane
    z_src u_src (.s(lanes[l]), .seed(seed_i + 8'(l)), .go(go_i));
    z_dst u_dst (.s(lanes[l]), .got(lane_got[l]), .busy(lane_busy[l]));
  end

  // --- instance array with a split bus, wildcard connection
  logic [1:0] lat_q;
  z_latch u_lat [1:0] (.g(go_i), .d(seed_i[1:0]), .q(lat_q));
  logic we;
  logic [3:0] waddr, raddr;
  logic [7:0] wdata, rdata;
  assign we    = go_i;
  assign waddr = addr_i;
  assign raddr = addr_i ^ 4'h1;
  assign wdata = got_o;
  z_mem #(.AW(4), .DW(8)) u_mem (.*);
  assign mem_o = rdata;

  // --- union, unpacked struct, streaming, cast, inside, concatenation macro
  word_u word;
  beat_t beat;
  always_comb begin
    word.raw       = '0;
    word.bytes.hi  = lane_got[0];
    word.bytes.lo  = lane_got[1];
    beat.valid     = seen;
    beat.data[0]   = {<<{got_o}};
    beat.data[1]   = `ZOO_CAT(lat_q, 6'd0);
  end
  assign word_o = word.raw ^ {beat.data[1], beat.data[0]};

  // --- parameterised type, defparam-free override by name
  z_param_type #(.T(logic [3:0]), .N(2)) u_ptype (.in_i({seed_i[7:4], seed_i[3:0]}),
                                                  .out_o(ptype_o));

  // --- tri-state, gates, UDP
  logic rd;
  z_tri   u_tri   (.oe(go_i), .d(seed_i[0]), .pad(pad_io), .rd(rd));
  z_gates u_gates (.a(seed_i[0]), .b(seed_i[1]), .s(go_i), .y(gate_o[0]), .n(gate_o[1]),
                   .m(gate_o[2]));

  // --- always_comb with case inside, casez, priority if, task with output, do-while
  logic [3:0] sel;
  logic       hit;
  task automatic pick(input logic [7:0] v, output logic [3:0] o);
    o = v[7:4] ^ v[3:0];
  endtask
  always_comb begin
    pick(seed_i, sel);
    hit = 1'b0;
    if (seed_i inside {8'h00, [8'h10:8'h1f]}) hit = 1'b1;
    casez (sel)
      4'b1???: hit = hit | busy;
      4'b01??: hit = hit | (|lane_busy);
      default: ;
    endcase
  end

  // --- upward hierarchical reference, reference into a generate block
  logic first_en;
  assign first_en = gen_pipe[0].en;
  assign misc_o   = hit ^ rd ^ first_en ^ zoo_top.seen;

  // --- escaped identifier, implicit net, continuous assign with delay
  wire [7:0] delayed;
  assign #1 delayed = mem_o;
  assign \esc$out = delayed;
  assign implicit_w = go_i;

  // --- initial / final, procedural assign of a variable, immediate assertion
  int unsigned ticks;
  initial ticks = 0;
  always @(posedge clk) ticks++;
  final $display("ticks %0d", ticks);
  a_go: assert property (@(posedge clk) disable iff (!rst_n) go_i |-> ##[0:2] bus.valid);
endmodule
