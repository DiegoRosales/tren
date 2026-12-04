module ram_model
  (input logic clk,
   input logic [7:0] address,
   input logic [31:0] write_data,
   output logic [31:0] read_data);

  logic [31:0] mem [0:255];

  always_ff @(posedge clk)
    mem[address] <= write_data;

  assign read_data = mem[address];
endmodule
