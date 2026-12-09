//==============================================================================
// tb_reject_ctrl.v
//
// Data-driven cycle-accurate testbench for rtl/reject_ctrl.v.
//
// The scenario generator (app/reject_scenarios.py) emits a packed vector
// memory file (one 40-bit word per cycle).  This TB reads the vectors with
// $readmemh, drives the DUT race-free (inputs change at negedge and are
// sampled by the DUT at the next posedge), dumps an optional VCD and writes
// a plain-text trace:
//
//   C <row> <tick> <rst> <step_req> <pos_v> <pos_tick> <pos_bottle>
//     <alm_v> <alm_tick> <step_grant> <disch_v> <disch_bottle>
//     <rej_v> <rej_bottle> <ovf>
//   DONE
//
// Row `r` is the rising-edge index at which vector word r is sampled by the
// DUT.  The reject controller's outputs are Mealy (combinational in the
// current row's inputs and the registered state), so the trace shows the
// grant/discharge/reject decision of the SAME row: a request presented on
// row r and granted appears as step_grant=1 on trace row r.
//
// Plusargs:
//   +VEC=<path>    vector memory (default: vectors.mem)
//   +TRACE=<path>  trace output (default: trace.txt)
//   +VCD=<path>    optional VCD dump
//   +N=<cycles>    exact vector count (skips the oversized-memory warning)
//==============================================================================
`timescale 1ns/1ps

module tb_reject_ctrl;

  localparam integer MAXC = 2048;
  localparam integer VW   = 40;

  reg         clk;
  reg         rst;
  reg [7:0]   tick;
  reg         step_req;
  reg         pos_valid;
  reg [7:0]   pos_tick;
  reg [7:0]   pos_bottle;
  reg         alm_valid;
  reg [7:0]   alm_tick;

  wire        step_grant;
  wire        disch_valid;
  wire [7:0]  disch_bottle;
  wire        rej_valid;
  wire [7:0]  rej_bottle;
  wire        pend_overflow;

  reject_ctrl dut (
    .clk(clk), .rst(rst), .tick(tick),
    .step_req(step_req), .step_grant(step_grant),
    .pos_valid(pos_valid), .pos_tick(pos_tick), .pos_bottle(pos_bottle),
    .alm_valid(alm_valid), .alm_tick(alm_tick),
    .disch_valid(disch_valid), .disch_bottle(disch_bottle),
    .rej_valid(rej_valid), .rej_bottle(rej_bottle),
    .pend_overflow(pend_overflow)
  );

  // 10 ns clock (100 MHz)
  initial clk = 1'b0;
  always #5 clk = ~clk;

  reg [VW-1:0] mem [0:MAXC-1];
  integer       ncyc;
  integer       trace_fd;
  reg [8*512-1:0] vec_path;
  reg [8*512-1:0] trace_path;
  reg [8*512-1:0] vcd_path;
  integer       row;

  // Packed word layout (see app/reject_scenarios.py :: pack_word):
  //   39    rst
  //   38:31 tick
  //   30    step_req
  //   29    pos_valid
  //   28:21 pos_tick
  //   20:13 pos_bottle
  //   12    alm_valid
  //   11:4  alm_tick
  //   3:0   reserved
  task drive_word(input [VW-1:0] w);
    begin
      rst        = w[39];
      tick       = w[38:31];
      step_req   = w[30];
      pos_valid  = w[29];
      pos_tick   = w[28:21];
      pos_bottle = w[20:13];
      alm_valid  = w[12];
      alm_tick   = w[11:4];
    end
  endtask

  // Normalize unknown (only possible on the very first edge before reset has
  // been evaluated) to 0 so the trace is pure integer text.
  function integer bitval(input v);
    begin
      if ($isunknown(v)) bitval = 0;
      else bitval = v ? 1 : 0;
    end
  endfunction
  function [7:0] byteval(input [7:0] v);
    begin
      if ($isunknown(v)) byteval = 8'd0;
      else byteval = v;
    end
  endfunction

  //---- Trace monitor: one C line per vector cycle ---------------------------
  always @(posedge clk) begin
    if ((trace_fd != 0) && (row < ncyc)) begin
      $fwrite(trace_fd,
        "C %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d\n",
        row,
        byteval(tick),
        bitval(rst),
        bitval(step_req),
        bitval(pos_valid),
        byteval(pos_tick),
        byteval(pos_bottle),
        bitval(alm_valid),
        byteval(alm_tick),
        bitval(step_grant),
        bitval(disch_valid),
        byteval(disch_bottle),
        bitval(rej_valid),
        byteval(rej_bottle),
        bitval(pend_overflow));
    end
    row = row + 1;
  end

  //---- Driver ----------------------------------------------------------------
  initial begin : driver
    integer c;
    integer pa_rc;
    vec_path   = "vectors.mem";
    trace_path = "trace.txt";
    vcd_path   = "";
    pa_rc = $value$plusargs("VEC=%s", vec_path);
    pa_rc = $value$plusargs("TRACE=%s", trace_path);
    if ($value$plusargs("VCD=%s", vcd_path)) begin
      $dumpfile(vcd_path);
      $dumpvars(0, tb_reject_ctrl);
    end

    trace_fd = $fopen(trace_path, "w");
    if (trace_fd == 0) begin
      $display("TB_FATAL: cannot open trace %0s", trace_path);
      $finish(1);
    end

    ncyc = 0;
    pa_rc = $value$plusargs("N=%d", ncyc);
    if (ncyc > 0) begin
      $readmemh(vec_path, mem, 0, ncyc - 1);
    end else begin
      $readmemh(vec_path, mem);
      ncyc = 0;
      for (c = 0; c < MAXC; c = c + 1) begin
        if (! $isunknown(mem[c])) ncyc = c + 1;
      end
    end
    if (ncyc == 0) begin
      $display("TB_FATAL: empty or missing vector file %0s", vec_path);
      $fclose(trace_fd);
      $finish(1);
    end

    row = 0;
    // Vector 0 is driven at t=0 and sampled at the first posedge (row 0).
    drive_word(mem[0]);

    for (c = 0; c < ncyc; c = c + 1) begin
      @(negedge clk);
      if (c + 1 < ncyc)
        drive_word(mem[c + 1]);
    end

    // Let the last cycle settle, then close.
    repeat (8) @(posedge clk);
    $fwrite(trace_fd, "DONE cycles=%0d\n", ncyc);
    $fclose(trace_fd);

    $display("TB_INFO scenario=%0s vectors=%0d overflow=%0d",
             vec_path, ncyc, bitval(pend_overflow));
    $finish(0);
  end

  // Global safety timeout.
  initial begin
    #(10_000_000);
    $display("TB_FATAL: global timeout");
    $finish(2);
  end

endmodule
