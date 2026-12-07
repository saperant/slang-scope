package soc_pkg;
  localparam int unsigned NumChannels = 4;

  typedef enum logic [1:0] {
    StIdle = 2'd0,
    StRun  = 2'd1,
    StDone = 2'd2
  } state_e;

  typedef struct packed {
    logic       valid;
    logic [7:0] data;
  } req_t;

  function automatic logic [7:0] incr(input logic [7:0] v);
    return v + 8'd1;
  endfunction
endpackage
