package zoo_pkg;
  parameter int unsigned AW = 4;
  typedef logic [AW-1:0] addr_t;
  typedef enum logic [1:0] {OpNop, OpAdd, OpSub, OpXor} op_e;
  typedef struct packed {
    op_e        op;
    logic [7:0] a;
    logic [7:0] b;
  } cmd_t;
  typedef union packed {
    logic [15:0] raw;
    struct packed { logic [7:0] hi; logic [7:0] lo; } bytes;
  } word_u;
  typedef struct {
    logic       valid;
    logic [7:0] data [2];
  } beat_t;

  function automatic logic [7:0] alu(input op_e op, input logic [7:0] a, input logic [7:0] b);
    unique case (op)
      OpAdd:   return a + b;
      OpSub:   return a - b;
      OpXor:   return a ^ b;
      default: return '0;
    endcase
  endfunction

  function automatic int unsigned clog2_safe(input int unsigned v);
    return (v <= 1) ? 1 : $clog2(v);
  endfunction
endpackage

package zoo_export_pkg;
  import zoo_pkg::*;
  export zoo_pkg::cmd_t;
  localparam int Twice = 2 * AW;
endpackage
