//==============================================================================
// reject_ctrl.v
//
// Single-clock, synthesizable Verilog-2005 module:
//
//   Capping machine discharge-port reject controller (air valve / 气阀).
//
// The torque_tracker module reports WHICH bottle raised an over-torque
// alarm; this controller removes THAT bottle at the discharge port.
//
// Turntable mechanics
// -------------------
// The turntable advances one slot exactly on cycles where a step request is
// granted (step_grant).  A new slot enters on the grant beat; the slot that
// has completed SLOTS(=8) moves leaves through the discharge port on that
// same beat (entry on grant g -> discharged on grant g+8).  A slot becomes
// OCCUPIED when a position record matches its entry cycle; without one it
// is an empty slot (空格).
//
// Input streams (same contract as torque_tracker)
// -----------------------------------------------
//   pos_* : a bottle entered the turntable at occurrence beat pos_tick,
//           carrying the 8-bit bottle number pos_bottle.
//   alm_* : an over-torque alarm occurred at occurrence beat alm_tick.
// Every record carries its own 8-bit occurrence tick and may arrive 0..3
// cycles late; each channel delivers at most one record per cycle with
// strictly increasing occurrence beats.  A bottle may only alarm on its
// entry beat or the following 3 beats; an alarm with occurrence T belongs
// to the latest position event with occurrence <= T (tie -> new bottle).
//
// Reject rules
// ------------
//   * Only the alarm-hit slot triggers the air valve when it is discharged,
//     and only once (bad is a per-slot sticky flag: two in-flight bottles
//     with the same number are tracked by slot, never by number).
//   * Valve triggers are at least 3 cycles apart (valve_ready).
//   * Good bottle or empty slot at the port: the request is granted on the
//     same beat.  Bad bottle: the request waits for the valve, at most 2
//     cycles under a continuous request (a direct consequence of the
//     3-cycle valve spacing).
//   * Synchronous reset clears the turntable and all pending-reject state.
//
// Timing budget: a bottle entering at cycle e has its position record by
// e+3 and every alarm attributed by its horizon T+3 <= e+6, so the slot
// fields are final from cycle e+7, one cycle before the bottle can reach
// the discharge slot (>= e+8).  Attribution therefore defers each alarm to
// its horizon T+3 (when every position record with occurrence <= T has
// arrived) and then simply marks the latest OCCUPIED slot with entry <= T.
//
// Outputs are Mealy (combinational) so a request is granted on the very
// beat it is presented; all state updates are synchronous.
//==============================================================================

module reject_ctrl #(
  parameter integer SLOTS    = 8,  // pockets between load port and discharge
  parameter integer PQ_DEPTH = 4   // pending-alarm queue (<=3 ever occupied)
)(
  input  wire        clk,
  input  wire        rst,            // synchronous reset, active high

  input  wire [7:0]  tick,           // current 8-bit beat number each cycle

  //---- Step request / grant -------------------------------------------------
  input  wire        step_req,       // request to advance the turntable
  output wire        step_grant,     // granted: turntable advances this beat

  //---- Bottle-in-position stream (occurrence-stamped, 0..3 cycles late) -----
  input  wire        pos_valid,
  input  wire [7:0]  pos_tick,       // occurrence beat of the entry
  input  wire [7:0]  pos_bottle,     // 8-bit bottle number

  //---- Over-torque alarm stream (occurrence-stamped, 0..3 cycles late) ------
  input  wire        alm_valid,
  input  wire [7:0]  alm_tick,       // occurrence beat of the alarm

  //---- Discharge port / air valve (Mealy, valid this same beat) -------------
  output wire        disch_valid,    // a bottle leaves the turntable this beat
  output wire [7:0]  disch_bottle,   // its bottle number
  output wire        rej_valid,      // air valve triggers this beat
  output wire [7:0]  rej_bottle,     // bottle number being rejected

  //---- Status ---------------------------------------------------------------
  output wire        pend_overflow   // sticky: pending-alarm queue overflow
                                     // (never asserts under the contract)
);

  //----------------------------------------------------------------------------
  // Extended 16-bit beat time {epoch, tick}; epoch increments on the 255 -> 0
  // wrap.  Identical scheme to torque_tracker: all ordering arithmetic uses
  // the extended time, so the wrap is unambiguous.
  //----------------------------------------------------------------------------
  reg [7:0] tick_prev;
  reg [7:0] epoch;

  wire wrap_now = (tick == 8'h00) && (tick_prev == 8'hFF);
  wire [15:0] now_ext = wrap_now ? {epoch + 8'd1, tick}
                                 : {epoch, tick};

  // Map an 8-bit occurrence tick to the 16-bit extended time nearest to the
  // current cycle (records arrive within 3 cycles of occurrence).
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

  wire [15:0] pos_ext = map_tick(pos_tick, now_ext);
  wire [15:0] alm_ext = map_tick(alm_tick, now_ext);

  //----------------------------------------------------------------------------
  // Turntable slots: index 0 = load port, index SLOTS-1 = discharge port.
  //----------------------------------------------------------------------------
  reg        sl_v   [0:SLOTS-1];   // slot holds a real entry
  reg [15:0] sl_ext [0:SLOTS-1];   // 16-bit extended entry cycle
  reg        sl_occ [0:SLOTS-1];   // bottle present (position record seen)
  reg        sl_bad [0:SLOTS-1];   // an alarm was attributed to this slot
  reg [7:0]  sl_bot [0:SLOTS-1];   // 8-bit bottle number

  //----------------------------------------------------------------------------
  // Pending alarms: arrived, waiting for their attribution horizon T+3.
  //----------------------------------------------------------------------------
  reg        pq_v   [0:PQ_DEPTH-1];
  reg [15:0] pq_ext [0:PQ_DEPTH-1];

  //----------------------------------------------------------------------------
  // Air-valve cooldown: extended cycle of the last trigger.
  //----------------------------------------------------------------------------
  reg        ltrig_v;
  reg [15:0] ltrig_ext;

  reg        overflow_sticky;
  assign pend_overflow = overflow_sticky;

  //----------------------------------------------------------------------------
  // Grant / discharge / valve decision (Mealy outputs).
  //----------------------------------------------------------------------------
  wire slot7_occ  = sl_v[SLOTS-1] & sl_occ[SLOTS-1];
  wire slot7_bad  = slot7_occ & sl_bad[SLOTS-1];
  wire valve_ready = (~ltrig_v) | (now_ext >= (ltrig_ext + 16'd3));

  assign step_grant  = step_req & ~rst & (~slot7_bad | valve_ready);
  wire   valve_fire  = step_grant & slot7_bad;

  assign disch_valid  = step_grant & slot7_occ;
  assign disch_bottle = disch_valid ? sl_bot[SLOTS-1] : 8'd0;
  assign rej_valid    = valve_fire;
  assign rej_bottle   = valve_fire ? sl_bot[SLOTS-1] : 8'd0;

  //----------------------------------------------------------------------------
  // Eligible alarm selection: an alarm becomes attributable at its horizon
  // T+3 (every position record with occurrence <= T has been delivered).
  // At most one alarm is eligible per cycle because occurrence beats are
  // strictly increasing per channel.
  //----------------------------------------------------------------------------
  reg        q_elig;
  reg [3:0]  q_idx;
  reg [15:0] q_ext;

  always @(*) begin : find_eligible
    integer i;
    q_elig = 1'b0;
    q_idx  = 4'd0;
    q_ext  = 16'd0;
    for (i = 0; i < PQ_DEPTH; i = i + 1) begin
      if (pq_v[i] && ((pq_ext[i] + 16'd3) <= now_ext) && !q_elig) begin
        q_elig = 1'b1;
        q_idx  = i[3:0];
        q_ext  = pq_ext[i];
      end
    end
  end

  // An alarm arriving exactly at its horizon (delay 3) is attributed from
  // the input directly, never stored.
  wire        in_elig    = alm_valid & ((alm_ext + 16'd3) <= now_ext);
  wire        attr_valid = ~rst & (q_elig | in_elig);
  wire [15:0] attr_ext   = q_elig ? q_ext : alm_ext;

  //----------------------------------------------------------------------------
  // Next-state computation for the turntable slots (fully assigned => no
  // latches).  Stage order matters: transport, then the position record
  // (which may occupy the slot that just entered), then alarm attribution
  // over the post-position occupancy.
  //----------------------------------------------------------------------------
  reg        n_v   [0:SLOTS-1];
  reg [15:0] n_ext [0:SLOTS-1];
  reg        n_occ [0:SLOTS-1];
  reg        n_bad [0:SLOTS-1];
  reg [7:0]  n_bot [0:SLOTS-1];

  always @(*) begin : comb_next
    integer i;
    integer best;
    reg [15:0] best_ext;
    reg        found;

    // stage 1: transport — shift on grant, new slot enters at index 0
    for (i = 0; i < SLOTS; i = i + 1) begin
      if (step_grant && (i > 0)) begin
        n_v[i]   = sl_v[i-1];
        n_ext[i] = sl_ext[i-1];
        n_occ[i] = sl_occ[i-1];
        n_bad[i] = sl_bad[i-1];
        n_bot[i] = sl_bot[i-1];
      end else if (step_grant) begin
        n_v[i]   = 1'b1;
        n_ext[i] = now_ext;
        n_occ[i] = 1'b0;
        n_bad[i] = 1'b0;
        n_bot[i] = 8'd0;
      end else begin
        n_v[i]   = sl_v[i];
        n_ext[i] = sl_ext[i];
        n_occ[i] = sl_occ[i];
        n_bad[i] = sl_bad[i];
        n_bot[i] = sl_bot[i];
      end
    end

    // stage 2: position record fills the bottle number of its entry slot
    if (pos_valid && !rst) begin
      for (i = 0; i < SLOTS; i = i + 1) begin
        if (n_v[i] && (n_ext[i] == pos_ext)) begin
          n_occ[i] = 1'b1;
          n_bot[i] = pos_bottle;
        end
      end
    end

    // stage 3: attribute the eligible alarm to the latest occupied slot
    // whose entry time is <= the alarm occurrence time (tie -> new bottle).
    if (attr_valid) begin
      found    = 1'b0;
      best     = 0;
      best_ext = 16'd0;
      for (i = 0; i < SLOTS; i = i + 1) begin
        if (n_v[i] && n_occ[i] && (n_ext[i] <= attr_ext)) begin
          if (!found || (n_ext[i] > best_ext)) begin
            found    = 1'b1;
            best     = i;
            best_ext = n_ext[i];
          end
        end
      end
      if (found)
        n_bad[best] = 1'b1;
    end
  end

  //----------------------------------------------------------------------------
  // Registered state.
  //----------------------------------------------------------------------------
  always @(posedge clk) begin : seq
    integer i;
    if (rst) begin
      tick_prev <= 8'd0;
      epoch     <= 8'd0;
      ltrig_v   <= 1'b0;
      ltrig_ext <= 16'd0;
      overflow_sticky <= 1'b0;
      for (i = 0; i < SLOTS; i = i + 1) begin
        sl_v[i]   <= 1'b0;
        sl_ext[i] <= 16'd0;
        sl_occ[i] <= 1'b0;
        sl_bad[i] <= 1'b0;
        sl_bot[i] <= 8'd0;
      end
      for (i = 0; i < PQ_DEPTH; i = i + 1) begin
        pq_v[i]   <= 1'b0;
        pq_ext[i] <= 16'd0;
      end
    end else begin
      // Beat-wrap epoch tracking.
      tick_prev <= tick;
      if (wrap_now)
        epoch <= epoch + 8'd1;

      // Air-valve cooldown timer.
      if (valve_fire) begin
        ltrig_v   <= 1'b1;
        ltrig_ext <= now_ext;
      end

      // Turntable slots take their next-state values.
      for (i = 0; i < SLOTS; i = i + 1) begin
        sl_v[i]   <= n_v[i];
        sl_ext[i] <= n_ext[i];
        sl_occ[i] <= n_occ[i];
        sl_bad[i] <= n_bad[i];
        sl_bot[i] <= n_bot[i];
      end

      // Pending-alarm queue: push a record whose horizon is still in the
      // future (the free-slot search sees the queue before the pop below,
      // matching the nonblocking semantics), then pop the attributed head.
      if (alm_valid && ((alm_ext + 16'd3) > now_ext)) begin : push
        integer pi;
        reg     pushed;
        pushed = 1'b0;
        for (pi = 0; pi < PQ_DEPTH; pi = pi + 1) begin
          if ((pq_v[pi] == 1'b0) && (pushed == 1'b0)) begin
            pq_v[pi]   <= 1'b1;
            pq_ext[pi] <= alm_ext;
            pushed     = 1'b1;
          end
        end
        if (pushed == 1'b0)
          overflow_sticky <= 1'b1;
      end
      if (q_elig)
        pq_v[q_idx] <= 1'b0;
    end
  end

endmodule
