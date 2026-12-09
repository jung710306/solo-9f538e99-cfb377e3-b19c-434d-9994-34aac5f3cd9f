"""Cycle-accurate independent reference model of rtl/reject_ctrl.v.

This model is the executable specification of the discharge-port reject
controller.  It is a direct transliteration of the synthesizable RTL (same
combinational next-state computation, same registered state, same Mealy
outputs) written as a separate implementation so the measured Icarus
Verilog trace can be cross-checked row by row.

Specification implemented (single clock, synchronous reset):

* The turntable advances one slot exactly on cycles where a step request is
  granted (``step_grant``).  A new slot enters on the grant beat; the slot
  that has completed 8 moves leaves through the discharge port on that same
  beat (entry grant g -> discharged on grant g+8).
* The position/alarm streams reuse the torque_tracker contract: every record
  carries its own 8-bit occurrence tick and may arrive 0..3 cycles late;
  each bottle may only alarm on its entry beat or the following 3 beats;
  an alarm with occurrence T belongs to the latest position event with
  occurrence <= T (a tie goes to the new bottle).
* Only the alarm-hit slot triggers the air valve when it is discharged, and
  only once.  Two in-flight bottles with the same number are tracked per
  slot, never by bottle number.
* Valve triggers are at least 3 cycles apart.  Good bottles and empty slots
  are granted on the request beat; a bad bottle waits for the valve, at most
  2 cycles under a continuous request.
* Synchronous reset clears the turntable and every pending-reject state.

Timing budget proof (why the bad flag is always final before the port):
  bottle enters at cycle e (a grant).  Its position record arrives <= e+3,
  every alarm occurrence is <= e+3 and is attributed at its horizon T+3
  <= e+6, so the slot's occ/bottle/bad fields are registered no later than
  the edge ending cycle e+6 and visible from cycle e+7.  The bottle reaches
  the discharge slot no earlier than cycle e+8 (one grant per cycle), so the
  grant/valve decision always sees final information.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

SLOTS = 8          # turntable pockets between load port and discharge port
PQ_DEPTH = 4       # pending-alarm queue depth (<= 3 ever occupied in-spec)
VALVE_GAP = 3      # minimum cycles between two air-valve triggers
MAX_DELAY = 3      # transport delay bound for pos/alm records (cycles)
ALM_WINDOW = 3     # a bottle may only alarm on entry beat .. entry beat + 3


def map_tick(et: int, now: int) -> int:
    """RTL-identical mapping of an 8-bit occurrence tick to 16-bit time.

    Records arrive within 3 cycles of occurrence, so a candidate sitting
    more than 3 ahead of ``now`` belongs to the previous 256-beat epoch.
    """
    cand = (now & 0xFF00) | (et & 0xFF)
    if cand > ((now + MAX_DELAY) & 0xFFFF):
        cand = (cand - 256) & 0xFFFF
    return cand & 0xFFFF


class RejectModel:
    """Reference model of the reject controller (one :meth:`step` per cycle)."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        """Registered state, identical to the RTL synchronous reset branch."""
        # Turntable slots: index 0 = load port, index SLOTS-1 = discharge port.
        self.sl_v = [0] * SLOTS      # slot holds a real entry (vs. never filled)
        self.sl_ext = [0] * SLOTS    # 16-bit extended entry cycle
        self.sl_occ = [0] * SLOTS    # a bottle is present (position record seen)
        self.sl_bad = [0] * SLOTS    # an alarm was attributed to this slot
        self.sl_bot = [0] * SLOTS    # 8-bit bottle number
        # Pending alarms (arrived, waiting for their attribution horizon).
        self.pq_v = [0] * PQ_DEPTH
        self.pq_ext = [0] * PQ_DEPTH
        # Air-valve cooldown: extended cycle of the last trigger.
        self.ltrig_v = 0
        self.ltrig_ext = 0
        # 8-bit beat -> 16-bit extended time base.
        self.tick_prev = 0
        self.epoch = 0
        # Sticky status.
        self.overflow = 0

    def step(
        self,
        rst: int,
        tick: int,
        step_req: int,
        pos_valid: int,
        pos_tick: int,
        pos_bottle: int,
        alm_valid: int,
        alm_tick: int,
    ) -> Tuple[Dict, Dict]:
        """Evaluate one cycle.  Returns (outputs, debug).

        ``outputs`` are the Mealy outputs valid during this cycle (what the
        trace monitor samples); ``debug`` exposes internals for the checkers
        (entry/discharge bookkeeping, attribution result, dropped records).
        """
        rst = 1 if rst else 0
        tick &= 0xFF
        step_req = 1 if step_req else 0
        pos_valid = 1 if pos_valid else 0
        pos_tick &= 0xFF
        pos_bottle &= 0xFF
        alm_valid = 1 if alm_valid else 0
        alm_tick &= 0xFF

        # ---- combinational time base -------------------------------------
        wrap = 1 if (tick == 0 and self.tick_prev == 0xFF) else 0
        if wrap:
            now = ((((self.epoch + 1) & 0xFF) << 8) | tick) & 0xFFFF
        else:
            now = ((self.epoch << 8) | tick) & 0xFFFF
        pos_ext = map_tick(pos_tick, now)
        alm_ext = map_tick(alm_tick, now)

        # ---- Mealy outputs (functions of registered state + inputs) ------
        top = SLOTS - 1
        slot7_occ = 1 if (self.sl_v[top] and self.sl_occ[top]) else 0
        slot7_bad = 1 if (slot7_occ and self.sl_bad[top]) else 0
        valve_ready = 1 if (
            (not self.ltrig_v) or (now >= ((self.ltrig_ext + VALVE_GAP) & 0xFFFF))
        ) else 0
        grant = 1 if (step_req and not rst and ((not slot7_bad) or valve_ready)) else 0
        valve_fire = 1 if (grant and slot7_bad) else 0
        disch_valid = 1 if (grant and slot7_occ) else 0
        disch_bottle = self.sl_bot[top] if disch_valid else 0
        rej_valid = valve_fire
        rej_bottle = self.sl_bot[top] if rej_valid else 0

        # ---- next-state computation (combinational) ----------------------
        n_v = list(self.sl_v)
        n_ext = list(self.sl_ext)
        n_occ = list(self.sl_occ)
        n_bad = list(self.sl_bad)
        n_bot = list(self.sl_bot)

        # stage 1: transport — shift on grant, new slot enters at index 0
        if grant:
            n_v = [1] + self.sl_v[:top]
            n_ext = [now] + self.sl_ext[:top]
            n_occ = [0] + self.sl_occ[:top]
            n_bad = [0] + self.sl_bad[:top]
            n_bot = [0] + self.sl_bot[:top]

        # stage 2: position record fills the bottle number of its entry slot
        pos_drop = 0
        if pos_valid and not rst:
            hit = False
            for i in range(SLOTS):
                if n_v[i] and n_ext[i] == pos_ext:
                    n_occ[i] = 1
                    n_bot[i] = pos_bottle
                    hit = True
            pos_drop = 0 if hit else 1

        # stage 3: attribute the (at most one) eligible alarm.
        # An alarm becomes eligible at its horizon T+3: by then every
        # position record with occurrence <= T has been delivered, so the
        # occupancy flags are final and the winner is simply the latest
        # occupied slot with entry time <= T.
        q_elig = -1
        for i in range(PQ_DEPTH):
            if self.pq_v[i] and ((self.pq_ext[i] + MAX_DELAY) & 0xFFFF) <= now:
                q_elig = i
                break
        in_elig = bool(alm_valid) and ((alm_ext + MAX_DELAY) & 0xFFFF) <= now
        attr_valid = (not rst) and (q_elig >= 0 or in_elig)
        attr_ext = self.pq_ext[q_elig] if q_elig >= 0 else alm_ext
        attr_target = -1
        alm_drop = 0
        if attr_valid:
            best = -1
            best_ext = 0
            for i in range(SLOTS):
                if n_v[i] and n_occ[i] and n_ext[i] <= attr_ext:
                    if best < 0 or n_ext[i] > best_ext:
                        best = i
                        best_ext = n_ext[i]
            if best >= 0:
                n_bad[best] = 1
                attr_target = best_ext
            else:
                alm_drop = 1

        # ---- outputs are sampled before the registered updates -----------
        outputs = {
            "step_grant": grant,
            "disch_valid": disch_valid,
            "disch_bottle": disch_bottle,
            "rej_valid": rej_valid,
            "rej_bottle": rej_bottle,
            "pend_overflow": self.overflow,
        }
        debug = {
            "now_ext": now,
            "slot7_occ": slot7_occ,
            "slot7_bad": slot7_bad,
            "slot7_ext": self.sl_ext[top] if self.sl_v[top] else None,
            "valve_ready": valve_ready,
            "valve_fire": valve_fire,
            "entry_ext": now if grant else None,   # entry cycle of the new slot
            "attr_valid": 1 if attr_valid else 0,
            "attr_ext": attr_ext if attr_valid else None,
            # entry ext of the slot marked bad; None when the alarm found
            # no occupied bottle (alm_drop) or no attribution happened
            "attr_target": attr_target if (attr_valid and attr_target >= 0) else None,
            "pos_drop": pos_drop,
            "alm_drop": alm_drop,
            "rst_discard": 1 if (rst and (pos_valid or alm_valid)) else 0,
        }

        # ---- registered updates ------------------------------------------
        if rst:
            self.clear()
        else:
            self.sl_v = n_v
            self.sl_ext = n_ext
            self.sl_occ = n_occ
            self.sl_bad = n_bad
            self.sl_bot = n_bot
            # pending-alarm queue: pop the attributed head, push a record
            # whose horizon is still in the future (free-slot search sees the
            # queue before the pop, exactly like the RTL nonblocking assigns)
            if alm_valid and ((alm_ext + MAX_DELAY) & 0xFFFF) > now:
                pushed = False
                for i in range(PQ_DEPTH):
                    if not self.pq_v[i]:
                        self.pq_v[i] = 1
                        self.pq_ext[i] = alm_ext
                        pushed = True
                        break
                if not pushed:
                    self.overflow = 1
            if q_elig >= 0:
                self.pq_v[q_elig] = 0
            if valve_fire:
                self.ltrig_v = 1
                self.ltrig_ext = now
            self.tick_prev = tick
            if wrap:
                self.epoch = (self.epoch + 1) & 0xFF

        return outputs, debug


def run_model(rows: List[dict]) -> Tuple[List[dict], List[dict]]:
    """Run the reference model over a list of input rows.

    Each row carries rst/step_req/pos_valid/pos_tick/pos_bottle/alm_valid/
    alm_tick; the beat number is implicit (tick = row & 0xFF), matching the
    testbench convention.  Returns (outputs_per_row, debug_per_row).
    """
    model = RejectModel()
    outs: List[dict] = []
    dbgs: List[dict] = []
    for p, r in enumerate(rows):
        o, d = model.step(
            rst=r.get("rst", 0),
            tick=p & 0xFF,
            step_req=r.get("step_req", 0),
            pos_valid=r.get("pos_valid", 0),
            pos_tick=r.get("pos_tick", 0),
            pos_bottle=r.get("pos_bottle", 0),
            alm_valid=r.get("alm_valid", 0),
            alm_tick=r.get("alm_tick", 0),
        )
        outs.append(o)
        dbgs.append(d)
    return outs, dbgs
