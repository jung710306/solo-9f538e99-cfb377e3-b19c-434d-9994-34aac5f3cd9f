//==============================================================================
// torque_tracker.v
//
// Single-clock, synthesizable Verilog-2005 module:
//
//   Capping machine over-torque alarm -> which bottle is in position?
//
// The module receives, every clock cycle, the current 8-bit beat number
// `tick` (free-running, +1 per beat, wraps 255 -> 0).  Two ordered input
// streams carry records that each carry their OWN occurrence beat:
//
//   * pos_*  : a bottle arrived at the capping position at pos_tick,
//              identified by the 8-bit bottle number pos_bottle.
//   * alm_*  : an over-torque alarm occurred at alm_tick.
//
// Each channel presents at most one record per cycle and records are
// delivered in occurrence order; the transport delay from occurrence to
// DUT input is 0..3 cycles.  The two channels may be skewed against each
// other (the alarm of beat 255 may arrive before the position record of
// the same beat, which is delivered 3 cycles late).
//
// Attribution rule:
//   For an alarm at occurrence beat T, report the bottle of the latest
//   position event whose occurrence beat is <= T.  A position and an alarm
//   on the SAME beat belong to the NEW bottle (tie goes to the arrival).
//   An alarm before the first position after reset is reported with
//   rep_has=0 (no attribution).
//
// Reports are emitted strictly in alarm occurrence order, at most one per
// cycle, as registered outputs.  Synchronous reset discards every pending
// alarm/position record and all remembered ownership.
//
// Timing budget: every alarm is reported no later than 4 cycles after its
// occurrence beat.  The resolver forces completion at occurrence + 3
// (by then every record with occurrence <= T is guaranteed to have been
// delivered) and registers the report on the following edge.
//
// The 8-bit wrap is handled by extending the beat counter to 16 bits with
// a wrap epoch derived from `tick`; all ordering/deadline arithmetic uses
// the extended time, so 255 -> 0 is unambiguous.
//==============================================================================

module torque_tracker #(
  parameter integer ALM_DEPTH = 16,   // pending alarm slots (>= ~5 needed)
  parameter integer POS_DEPTH = 8      // recent position history slots
)(
  input  wire        clk,
  input  wire        rst,              // synchronous reset, active high

  input  wire [7:0]  tick,            // current 8-bit beat number each cycle

  //---- Bottle-in-position stream (one record max per cycle, ordered) --------
  input  wire        pos_valid,
  input  wire [7:0]  pos_tick,         // occurrence beat of the arrival
  input  wire [7:0]  pos_bottle,       // 8-bit bottle number

  //---- Over-torque alarm stream (one record max per cycle, ordered) ---------
  input  wire        alm_valid,
  input  wire [7:0]  alm_tick,         // occurrence beat of the alarm

  //---- Ordered report stream (registered, one pulse per cycle max) ----------
  output reg         rep_valid,        // report valid this cycle
  output reg  [7:0]  rep_tick,         // ORIGINAL alarm occurrence beat
  output reg  [7:0]  rep_bottle,       // attributed bottle number (0 if none)
  output reg         rep_has,          // 1: rep_bottle valid; 0: no attribution

  //---- Status ---------------------------------------------------------------
  output wire        alm_overflow      // sticky: alarm table overflow (spec
                                       // scenarios never trigger it; a high
                                       // level means the stimulus violated the
                                       // <=1 record/cycle / latency contract)
);

  //----------------------------------------------------------------------------
  // Extended 16-bit beat time: {epoch, tick}.  The epoch increments on the
  // 255 -> 0 wrap.  `now_ext` is combinationally corrected on the wrap edge
  // itself so events mapped at that edge get the right epoch.
  //----------------------------------------------------------------------------
  reg [7:0] tick_prev;
  reg [7:0] epoch;

  wire wrap_now = (tick == 8'h00) && (tick_prev == 8'hFF);
  wire [15:0] now_ext = wrap_now ? {epoch + 8'd1, tick}
                                 : {epoch, tick};

  // Map an 8-bit occurrence tick carried by a freshly received record to the
  // 16-bit extended time nearest to the current cycle.  Records arrive within
  // 3 cycles of occurrence, so a candidate sitting far (>3) ahead of the
  // current extended time belongs to the previous 256-beat epoch.
  function [15:0] map_tick;
    input [7:0] et;
    input [15:0] now;
    reg   [15:0] cand;
    begin
      cand = {now[15:8], et};
      if (cand > now + 16'd3)
        map_tick = cand - 16'd256;
      else
        map_tick = cand;
    end
  endfunction

  //----------------------------------------------------------------------------
  // Position history ring: the most recently RECEIVED position records.
  // At the forced resolution deadline (T+3) at most 3 position records with
  // occurrence > T can have been inserted after the newest position with
  // occurrence <= T, so POS_DEPTH=8 always retains the attribution winner.
  //----------------------------------------------------------------------------
  reg [15:0] pos_ext  [0:POS_DEPTH-1];
  reg [7:0]  pos_bot  [0:POS_DEPTH-1];
  reg        pos_v    [0:POS_DEPTH-1];
  reg [2:0]  pos_wp;                 // circular write pointer (POS_DEPTH=8)

  // Extended occurrence time of the latest received position (prefix tip).
  reg [15:0] pos_tip_ext;
  reg        pos_tip_v;

  //----------------------------------------------------------------------------
  // Pending alarm table.  Only occurrence tick / extended time are stored;
  // attribution is computed combinationally for the oldest head each cycle.
  //----------------------------------------------------------------------------
  reg        alm_v    [0:ALM_DEPTH-1];
  reg [7:0]  alm_tick_q [0:ALM_DEPTH-1];
  reg [15:0] alm_ext_q  [0:ALM_DEPTH-1];

  reg        overflow_sticky;
  assign alm_overflow = overflow_sticky;

  //----------------------------------------------------------------------------
  // Select the oldest pending alarm in occurrence order: the minimum extended
  // occurrence time among table slots AND the alarm arriving on THIS cycle
  // (virtual slot).  Including the incoming record removes the one-edge
  // registration penalty for a maximum-delay alarm, keeping the 4-beat bound.
  //----------------------------------------------------------------------------
  reg         head_found;
  reg         head_is_in;
  reg [3:0]   head_idx;
  reg [15:0]  head_ext;
  reg [7:0]   head_tick;

  always @(*) begin : select_head
    integer si;
    reg [15:0] in_ext;

    in_ext      = map_tick(alm_tick, now_ext);
    head_found  = alm_valid;
    head_is_in  = alm_valid;
    head_idx    = 4'd0;
    head_ext    = in_ext;
    head_tick   = alm_tick;

    for (si = 0; si < ALM_DEPTH; si = si + 1) begin
      if (alm_v[si]) begin
        if (!head_found || (alm_ext_q[si] < head_ext)) begin
          head_found = 1'b1;
          head_is_in = 1'b0;
          head_idx   = si[3:0];
          head_ext   = alm_ext_q[si];
          head_tick  = alm_tick_q[si];
        end
      end
    end
  end

  //----------------------------------------------------------------------------
  // Resolve the head alarm: newest position with extended occurrence <= the
  // alarm's extended tick, considering both the history ring and the position
  // arriving on this cycle.  Exact 16-bit comparison makes 255->0 wraps exact.
  //----------------------------------------------------------------------------
  reg        cand_found;
  reg [15:0] cand_ext;
  reg [7:0]  cand_bot;

  always @(*) begin : match_head
    integer mi;
    reg [15:0] in_pe;

    cand_found = 1'b0;
    cand_ext   = 16'd0;
    cand_bot   = 8'd0;

    // Position record arriving this cycle.
    if (pos_valid) begin
      in_pe = map_tick(pos_tick, now_ext);
      if (in_pe <= head_ext) begin
        cand_found = 1'b1;
        cand_ext   = in_pe;
        cand_bot   = pos_bottle;
      end
    end

    // History ring.
    for (mi = 0; mi < POS_DEPTH; mi = mi + 1) begin
      if (pos_v[mi] && (pos_ext[mi] <= head_ext)) begin
        if (!cand_found || (pos_ext[mi] > cand_ext)) begin
          cand_found = 1'b1;
          cand_ext   = pos_ext[mi];
          cand_bot   = pos_bot[mi];
        end
      end
    end
  end

  // Completion condition:
  //  * horizon_ok : current beat >= T+3 -> every position with occurrence
  //                  <= T has been delivered (0..3 cycle delay guarantee);
  //  * prefix_ok   : the ordered position stream's delivered prefix has
  //                  reached T -> the winner is already in the ring (fast
  //                  path for the normal zero/short-delay cases).
  wire horizon_ok = (now_ext >= (head_ext + 16'd3));
  wire        tip_eff_v   = pos_tip_v || pos_valid;
  wire [15:0] tip_eff_ext = pos_valid ? map_tick(pos_tick, now_ext)
                                      : pos_tip_ext;
  wire prefix_ok  = tip_eff_v && (tip_eff_ext >= head_ext);

  wire head_done  = head_found && (horizon_ok || prefix_ok);

  //----------------------------------------------------------------------------
  // Sequential state + registered report output.
  //----------------------------------------------------------------------------
  always @(posedge clk) begin : seq
    integer fi;

    if (rst) begin
      rep_valid   <= 1'b0;
      rep_tick    <= 8'd0;
      rep_bottle  <= 8'd0;
      rep_has     <= 1'b0;
      overflow_sticky <= 1'b0;

      tick_prev   <= 8'd0;
      epoch       <= 8'd0;

      pos_wp      <= 3'd0;
      pos_tip_ext <= 16'd0;
      pos_tip_v   <= 1'b0;
      for (fi = 0; fi < POS_DEPTH; fi = fi + 1) begin
        pos_v[fi]   <= 1'b0;
        pos_ext[fi] <= 16'd0;
        pos_bot[fi] <= 8'd0;
      end

      for (fi = 0; fi < ALM_DEPTH; fi = fi + 1) begin
        alm_v[fi]      <= 1'b0;
        alm_tick_q[fi] <= 8'd0;
        alm_ext_q[fi]  <= 16'd0;
      end
    end else begin
      rep_valid <= 1'b0;  // default: one-cycle pulse per report

      // Beat-wrap epoch tracking.
      tick_prev <= tick;
      if (wrap_now)
        epoch <= epoch + 8'd1;

      //---- Accept position record into the history ring --------------------
      if (pos_valid) begin
        pos_ext[pos_wp] <= map_tick(pos_tick, now_ext);
        pos_bot[pos_wp] <= pos_bottle;
        pos_v[pos_wp]   <= 1'b1;
        pos_wp          <= pos_wp + 3'd1;
        pos_tip_ext     <= map_tick(pos_tick, now_ext);
        pos_tip_v       <= 1'b1;
      end

      //---- Emit the resolved head report (registered outputs) --------------
      if (head_done) begin
        rep_valid  <= 1'b1;
        rep_tick   <= head_tick;
        rep_bottle <= cand_found ? cand_bot : 8'd0;
        rep_has    <= cand_found;
        if (head_is_in == 1'b0)
          alm_v[head_idx] <= 1'b0;   // pop table head
        // If the head is the alarm arriving this cycle it was never stored.
      end

      //---- Store the incoming alarm unless it was just reported ------------
      if (alm_valid) begin
        if (head_done && head_is_in) begin
          // reported directly from the input virtual slot: nothing to store
        end else begin
          // Allocate the first free table slot.
          begin : alloc
            integer ai;
            reg     allocated;
            allocated = 1'b0;
            for (ai = 0; ai < ALM_DEPTH; ai = ai + 1) begin
              if ((alm_v[ai] == 1'b0) && (allocated == 1'b0)) begin
                alm_v[ai]      <= 1'b1;
                alm_tick_q[ai] <= alm_tick;
                alm_ext_q[ai]  <= map_tick(alm_tick, now_ext);
                allocated      = 1'b1;
              end
            end
            if (allocated == 1'b0)
              overflow_sticky <= 1'b1;
          end
        end
      end
    end
  end

endmodule
