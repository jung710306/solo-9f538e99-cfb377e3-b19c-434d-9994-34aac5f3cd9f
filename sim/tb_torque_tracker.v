//==============================================================================
// tb_torque_tracker.v
//
// Data-driven cycle-accurate testbench for rtl/torque_tracker.v.
//
// The scenario generator (app/scenarios.py) emits a packed vector memory file
// (one 36-bit word per cycle) and an independent reference model.  This TB
// reads the vectors with $readmemh, drives the DUT through them race-free
// (inputs are changed at negedge and sampled by the DUT at the next posedge),
// dumps an optional VCD and writes a plain-text trace:
//
//   C <row> <tick> <rst> <pos_v> <pos_tick> <pos_bottle>
//     <alm_v> <alm_tick> <rep_v> <rep_tick> <rep_bottle> <rep_has> <ovf>
//   DONE
//
// Row `r` is the rising-edge index at which vector word r is sampled by the
// DUT.  The trace monitor samples the DUT outputs in the active region of
// that same edge, i.e. the registered outputs produced by the PREVIOUS edge;
// therefore a report decided while sampling vector row d is first observed
// on trace row d+1.  Latency measured as (report_row - occurrence_row) is
// exactly the number of clock beats from the occurrence beat to the cycle in
// which the report is observed valid, and is bounded by 4 by the DUT.
//
// Plusargs:
//   +VEC=<path>    vector memory (default: vectors.mem)
//   +TRACE=<path>  trace output (default: trace.txt)
//   +VCD=<path>    optional VCD dump
//==============================================================================
`timescale 1ns/1ps

module tb_torque_tracker;

  localparam integer MAXC = 2048;
  localparam integer VW   = 36;

  reg         clk;
  reg         rst;
  reg [7:0]   tick;
  reg         pos_valid;
  reg [7:0]   pos_tick;
  reg [7:0]   pos_bottle;
  reg         alm_valid;
  reg [7:0]   alm_tick;

  wire        rep_valid;
  wire [7:0]  rep_tick;
  wire [7:0]  rep_bottle;
  wire        rep_has;
  wire        alm_overflow;

  torque_tracker dut (
    .clk(clk), .rst(rst), .tick(tick),
    .pos_valid(pos_valid), .pos_tick(pos_tick), .pos_bottle(pos_bottle),
    .alm_valid(alm_valid), .alm_tick(alm_tick),
    .rep_valid(rep_valid), .rep_tick(rep_tick),
    .rep_bottle(rep_bottle), .rep_has(rep_has),
    .alm_overflow(alm_overflow)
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

  // Packed word layout (see app/scenarios.py :: pack_word):
  //   35    rst
  //   34:27 tick
  //   26    pos_valid
  //   25:18 pos_tick
  //   17:10 pos_bottle
  //   9     alm_valid
  //   8:1   alm_tick
  //   0     reserved
  task drive_word(input [VW-1:0] w);
    begin
      rst        = w[35];
      tick       = w[34:27];
      pos_valid  = w[26];
      pos_tick   = w[25:18];
      pos_bottle = w[17:10];
      alm_valid  = w[9];
      alm_tick   = w[8:1];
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
  // Only log the ncyc driven rows; the driver's drain cycles are not part of
  // the scenario trace.  `ncyc` is computed by the driver initial at t=0.
  always @(posedge clk) begin
    if ((trace_fd != 0) && (row < ncyc)) begin
      $fwrite(trace_fd,
        "C %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d\n",
        row,
        byteval(tick),
        bitval(rst),
        bitval(pos_valid),
        byteval(pos_tick),
        byteval(pos_bottle),
        bitval(alm_valid),
        byteval(alm_tick),
        bitval(rep_valid),
        byteval(rep_tick),
        byteval(rep_bottle),
        bitval(rep_has),
        bitval(alm_overflow));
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
      $dumpvars(0, tb_torque_tracker);
    end

    trace_fd = $fopen(trace_path, "w");
    if (trace_fd == 0) begin
      $display("TB_FATAL: cannot open trace %0s", trace_path);
      $finish(1);
    end

    // Optional exact cycle count from the generator; when given, load only
    // that many words (avoids the oversized-memory readmemh warning).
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

    // Let the last registered reports settle, then close.
    repeat (8) @(posedge clk);
    $fwrite(trace_fd, "DONE cycles=%0d\n", ncyc);
    $fclose(trace_fd);

    $display("TB_INFO scenario=%0s vectors=%0d overflow=%0d",
             vec_path, ncyc, bitval(alm_overflow));
    $finish(0);
  end

  // Global safety timeout.
  initial begin
    #(10_000_000);
    $display("TB_FATAL: global timeout");
    $finish(2);
  end

endmodule
