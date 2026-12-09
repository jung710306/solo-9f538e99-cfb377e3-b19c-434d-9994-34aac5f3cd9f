"""Built-in stimulus scenarios + vector packing for the reject controller.

Coordinate convention (matches sim/tb_reject_ctrl.v):

* Row ``p`` drives ``tick = p & 0xFF``; the DUT samples word ``p`` at
  rising-edge index ``p``.  The controller's outputs are Mealy, so the
  grant/discharge/reject decision made with row ``p``'s inputs is observed
  on trace row ``p`` itself.
* A position/alarm record with occurrence row ``o`` carries occurrence tick
  ``o & 0xFF`` and is presented at arrival row ``a = o + d``, ``d in 0..3``.
  Per channel, occurrence rows are strictly increasing and at most one
  record arrives per row.

Every scenario is generated with the reference model (app/reject_model.py)
in the loop: the generator observes grants as they happen, so bottle
entries always land on real grant cycles and alarms always land inside
their bottle's entry..entry+3 window.  Directed spot checks are asserted
against the model at generation time and re-checked against the measured
Icarus trace by app/reject_runner.py.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from .reject_model import ALM_WINDOW, MAX_DELAY, SLOTS, RejectModel, run_model

# ---------------------------------------------------------------------------
# Vector packing (40 bits), see sim/tb_reject_ctrl.v
# ---------------------------------------------------------------------------
def pack_word(
    rst: int,
    tick: int,
    step_req: int,
    pos_v: int,
    pos_tick: int,
    pos_bottle: int,
    alm_v: int,
    alm_tick: int,
) -> int:
    w = 0
    w |= (rst & 1) << 39
    w |= (tick & 0xFF) << 31
    w |= (step_req & 1) << 30
    w |= (pos_v & 1) << 29
    w |= (pos_tick & 0xFF) << 21
    w |= (pos_bottle & 0xFF) << 13
    w |= (alm_v & 1) << 12
    w |= (alm_tick & 0xFF) << 4
    return w


def pack_rows(rows: List[dict]) -> List[int]:
    return [
        pack_word(
            r.get("rst", 0),
            p & 0xFF,
            r.get("step_req", 0),
            r.get("pos_valid", 0),
            r.get("pos_tick", 0),
            r.get("pos_bottle", 0),
            r.get("alm_valid", 0),
            r.get("alm_tick", 0),
        )
        for p, r in enumerate(rows)
    ]


def word_to_hex(w: int) -> str:
    return f"{w & ((1 << 40) - 1):010X}"


# ---------------------------------------------------------------------------
# Deterministic PRNG
# ---------------------------------------------------------------------------
class Lcg:
    def __init__(self, seed: int):
        self.state = seed & 0x7FFFFFFF

    def next(self) -> int:
        self.state = (self.state * 1103515245 + 12345) & 0x7FFFFFFF
        return self.state

    def below(self, n: int) -> int:
        return self.next() % n


# ---------------------------------------------------------------------------
# Stimulus contract validation (used by the API before simulating custom
# cycles; returns a list of human-readable violations, empty when clean).
# ---------------------------------------------------------------------------
def validate_rows(rows: List[dict]) -> List[str]:
    errs: List[str] = []
    n = len(rows)
    if not (1 <= n <= 2048):
        errs.append(f"cycle count {n} out of range 1..2048")
        return errs
    prev_occ = {"pos": -1, "alm": -1}
    for p, r in enumerate(rows):
        for ch, vkey, tkey in (
            ("pos", "pos_valid", "pos_tick"),
            ("alm", "alm_valid", "alm_tick"),
        ):
            if not r.get(vkey, 0):
                continue
            t = r.get(tkey, 0) & 0xFF
            d = (p - t) % 256
            if d > MAX_DELAY:
                errs.append(
                    f"row {p}: {ch} occurrence tick {t} implies delay {d} "
                    f"cycles (contract: 0..{MAX_DELAY})"
                )
                continue
            occ = p - d
            if occ < 0:
                errs.append(
                    f"row {p}: {ch} occurrence tick {t} maps to row {occ} "
                    "before the start of the trace"
                )
                continue
            if occ <= prev_occ[ch]:
                errs.append(
                    f"row {p}: {ch} occurrence row {occ} is not strictly "
                    f"increasing per channel (previous {prev_occ[ch]})"
                )
            prev_occ[ch] = occ
    return errs


# ---------------------------------------------------------------------------
# Online scenario generator: drives the reference model row by row while
# placing records, so entries always land on true grant cycles.
# ---------------------------------------------------------------------------
class Gen:
    def __init__(self, ncyc: int):
        self.n = ncyc
        self.rows: List[dict] = [
            {
                "rst": 0,
                "step_req": 0,
                "pos_valid": 0,
                "pos_tick": 0,
                "pos_bottle": 0,
                "alm_valid": 0,
                "alm_tick": 0,
            }
            for _ in range(ncyc)
        ]
        self.model = RejectModel()
        self.outs: List[dict] = []
        self.dbgs: List[dict] = []
        self.pos_events: List[dict] = []
        self.alm_events: List[dict] = []
        self.last_reset_row = -1
        self.p = 0
        self._predicted: Optional[int] = None

    # -- current-row drives -------------------------------------------------
    def drive(self, rst: Optional[int] = None, req: Optional[int] = None) -> None:
        if rst is not None:
            self.rows[self.p]["rst"] = 1 if rst else 0
            if rst:
                self.last_reset_row = max(self.last_reset_row, self.p)
        if req is not None:
            self.rows[self.p]["step_req"] = 1 if req else 0

    # -- record scheduling ----------------------------------------------------
    def _free_delay(self, channel: str, occ: int, rng: Optional[Lcg]) -> Optional[int]:
        vkey = "pos_valid" if channel == "pos" else "alm_valid"
        order = list(range(MAX_DELAY + 1))
        if rng is not None:
            rot = rng.below(MAX_DELAY + 1)
            order = order[rot:] + order[:rot]
        for d in order:
            a = occ + d
            if a < self.n and not self.rows[a][vkey]:
                return d
        return None

    def add_pos(self, occ: int, bottle: int, delay: Optional[int] = None,
                rng: Optional[Lcg] = None) -> Optional[dict]:
        if delay is None:
            delay = self._free_delay("pos", occ, rng)
            if delay is None:
                return None
        a = occ + delay
        assert 0 <= delay <= MAX_DELAY and a < self.n
        r = self.rows[a]
        assert not r["pos_valid"], f"pos collision at row {a}"
        r["pos_valid"] = 1
        r["pos_tick"] = occ & 0xFF
        r["pos_bottle"] = bottle & 0xFF
        ev = {"occ": occ, "arrival": a, "bottle": bottle & 0xFF}
        self.pos_events.append(ev)
        return ev

    def _window_ok(self, occ: int) -> bool:
        entries = [e["occ"] for e in self.pos_events
                   if self.last_reset_row < e["occ"] <= occ]
        if not entries:
            return False
        return occ - max(entries) <= ALM_WINDOW

    def add_alm(self, occ: int, delay: Optional[int] = None,
                rng: Optional[Lcg] = None) -> dict:
        ev = self.try_add_alm(occ, delay=delay, rng=rng)
        assert ev is not None, f"alarm at occ={occ} violates the contract"
        return ev

    def try_add_alm(self, occ: int, delay: Optional[int] = None,
                    rng: Optional[Lcg] = None) -> Optional[dict]:
        if not self._window_ok(occ):
            return None
        if delay is None:
            delay = self._free_delay("alm", occ, rng)
            if delay is None:
                return None
        a = occ + delay
        assert 0 <= delay <= MAX_DELAY and a < self.n
        r = self.rows[a]
        if r["alm_valid"]:
            return None
        r["alm_valid"] = 1
        r["alm_tick"] = occ & 0xFF
        ev = {"occ": occ, "arrival": a}
        self.alm_events.append(ev)
        return ev

    # -- grant prediction (self-checked against the model in step) -----------
    def predict_grant(self) -> int:
        m = self.model
        r = self.rows[self.p]
        tick = self.p & 0xFF
        wrap = tick == 0 and m.tick_prev == 0xFF
        now = ((((m.epoch + 1) & 0xFF) << 8) | tick) if wrap else ((m.epoch << 8) | tick)
        top = SLOTS - 1
        s7bad = m.sl_v[top] and m.sl_occ[top] and m.sl_bad[top]
        vready = (not m.ltrig_v) or (now >= ((m.ltrig_ext + 3) & 0xFFFF))
        self._predicted = 1 if (r["step_req"] and not r["rst"]
                                and ((not s7bad) or vready)) else 0
        return self._predicted

    # -- advance one row -------------------------------------------------------
    def step(self) -> dict:
        r = self.rows[self.p]
        o, d = self.model.step(
            rst=r["rst"],
            tick=self.p & 0xFF,
            step_req=r["step_req"],
            pos_valid=r["pos_valid"],
            pos_tick=r["pos_tick"],
            pos_bottle=r["pos_bottle"],
            alm_valid=r["alm_valid"],
            alm_tick=r["alm_tick"],
        )
        if self._predicted is not None:
            assert o["step_grant"] == self._predicted, (
                f"row {self.p}: predict_grant={self._predicted} "
                f"actual={o['step_grant']}"
            )
        self._predicted = None
        self.outs.append(o)
        self.dbgs.append(d)
        return o

    # -- queries on the produced expected trace --------------------------------
    def rej_rows(self) -> List[int]:
        return [p for p, o in enumerate(self.outs) if o["rej_valid"]]

    def grant_rows(self) -> List[int]:
        return [p for p, o in enumerate(self.outs) if o["step_grant"]]

    def disch_rows(self) -> List[int]:
        return [p for p, o in enumerate(self.outs) if o["disch_valid"]]


# ---------------------------------------------------------------------------
# Scenario definitions
# ---------------------------------------------------------------------------
class Scenario:
    def __init__(self, sid: str, title: str, description: str, gen: Gen,
                 spot_checks: Optional[List[dict]] = None):
        self.sid = sid
        self.title = title
        self.description = description
        self.gen = gen
        self.rows = gen.rows
        self.ncyc = gen.n
        self.spot_checks = spot_checks or []


def scenario_good_flow() -> Scenario:
    """All-good bottles + empty slots, continuous request."""
    n = 44
    g = Gen(n)
    rng = Lcg(0x600D_0001)
    bottle_seq = 0
    for p in range(n):
        g.p = p
        g.drive(rst=1 if p < 4 else 0, req=0 if p < 4 else 1)
        if p >= 4 and g.predict_grant():
            if p % 3 != 0:  # every 3rd slot stays empty
                g.add_pos(p, 0x10 + bottle_seq, rng=rng)
                bottle_seq += 1
        g.step()
    assert g.rej_rows() == []
    assert g.grant_rows() == list(range(4, n))
    assert g.disch_rows()[0] == 12, f"first discharge {g.disch_rows()[0]}"
    spot = [
        {"row": 4, "check": "grant", "value": 1},
        {"row": 12, "check": "disch_bottle", "value": 0x10},
        {"row": 12, "check": "rej_valid", "value": 0},
    ]
    return Scenario(
        "good_flow",
        "Good bottles + empty slots, continuous request",
        "Continuous step requests with all-good bottles and every 3rd slot "
        "empty. The request must be granted on the same beat every cycle, "
        "the first bottle must leave exactly 8 grants after it entered "
        "(row 4 -> row 12), empty slots must pass without a discharge "
        "pulse, and the valve must never fire.",
        g, spot)


def scenario_valve_spacing() -> Scenario:
    """Four consecutive bad bottles: valve spacing forces 2-cycle stalls."""
    n = 44
    g = Gen(n)
    for p in range(n):
        g.p = p
        g.drive(rst=1 if p < 4 else 0, req=0 if p < 4 else 1)
        if p >= 4 and g.predict_grant() and len(g.pos_events) < 4:
            idx = len(g.pos_events)
            # bottle 0x52 gets its position record 3 cycles late so it lands
            # exactly on its alarm's attribution horizon
            g.add_pos(p, 0x50 + idx, delay=3 if idx == 2 else 0)
            g.add_alm(p, delay=0)
        g.step()
    assert g.rej_rows() == [12, 15, 18, 21], f"rej rows {g.rej_rows()}"
    assert [o["rej_bottle"] for o in g.outs if o["rej_valid"]] == [0x50, 0x51, 0x52, 0x53]
    stalls = [p for p in range(n)
              if g.rows[p]["step_req"] and not g.outs[p]["step_grant"] and not g.rows[p]["rst"]]
    assert stalls == [13, 14, 16, 17, 19, 20], f"stalls {stalls}"
    spot = [
        {"row": 12, "check": "rej_bottle", "value": 0x50},
        {"row": 15, "check": "rej_bottle", "value": 0x51},
        {"row": 18, "check": "rej_bottle", "value": 0x52},
        {"row": 21, "check": "rej_bottle", "value": 0x53},
        {"row": 13, "check": "grant", "value": 0},
        {"row": 14, "check": "grant", "value": 0},
    ]
    return Scenario(
        "valve_spacing",
        "Four consecutive bad bottles: valve cooldown paces rejects",
        "Four bad bottles enter back to back (rows 4-7). The first is "
        "rejected immediately when it reaches the port (row 12); each "
        "further reject must wait for the air valve's 3-cycle spacing, so "
        "requests stall exactly 2 beats and rejects land at rows "
        "12/15/18/21. Bottle 0x52's position record arrives 3 cycles late, "
        "exactly on its alarm's attribution horizon.",
        g, spot)


def scenario_same_number() -> Scenario:
    """In-flight bottles sharing one number: only alarmed ones are rejected."""
    n = 36
    g = Gen(n)
    for p in range(n):
        g.p = p
        g.drive(rst=1 if p < 4 else 0, req=0 if p < 4 else 1)
        if 4 <= p < 12 and g.predict_grant():
            g.add_pos(p, 0x77, delay=0)          # eight bottles, one number
            if p == 6:
                g.add_alm(p, delay=1)
            elif p == 9:
                g.add_alm(p, delay=2)
        g.step()
    assert g.rej_rows() == [14, 17], f"rej rows {g.rej_rows()}"
    disch = [(p, o["disch_bottle"]) for p, o in enumerate(g.outs) if o["disch_valid"]]
    assert all(b == 0x77 for _, b in disch), disch
    spot = [
        {"row": 12, "check": "disch_bottle", "value": 0x77},
        {"row": 12, "check": "rej_valid", "value": 0},
        {"row": 14, "check": "rej_bottle", "value": 0x77},
        {"row": 17, "check": "rej_bottle", "value": 0x77},
    ]
    return Scenario(
        "same_number",
        "Same bottle number in flight twice: per-slot reject tracking",
        "Eight consecutive bottles all carry number 0x77; only the ones "
        "entering at rows 6 and 9 raise alarms. The valve must fire exactly "
        "when those two slots are discharged (rows 14 and 17) and the other "
        "0x77 bottles must pass untouched: rejects are tracked per turntable "
        "slot, never by bottle number.",
        g, spot)


def scenario_late_records() -> Scenario:
    """Maximal 0..3 cycle delays on both channels, empty-slot attribution."""
    n = 90
    g = Gen(n)
    rng = Lcg(0x1A7E_0001)
    # entry row -> (alarm occurrence offset w, alarm delay).  For entry 20
    # the following three slots stay empty, so the alarm occurring at
    # entry+3 (the last beat of its window) still attributes to bottle@20.
    forced = {
        20: (3, 3),   # alarm at the last window beat, 3 cycles late: the
                      # attribution horizon IS the arrival row
        30: (0, 1),   # back-to-back bad bottles ...
        31: (0, 2),   # ... force a valve-cooldown stall at rows 39-40
        49: (2, 1),   # rows 50/51 are empty: occ=51 attributes to bottle@49
    }
    empty_entries = {21, 22, 23, 50, 51}
    bottle_seq = 0
    for p in range(n):
        g.p = p
        g.drive(rst=1 if p < 4 else 0, req=0 if p < 4 else 1)
        if 4 <= p < 80 and g.predict_grant():
            if p not in empty_entries:
                g.add_pos(p, 0x20 + bottle_seq, rng=rng)
                bottle_seq += 1
            if p in forced:
                w, d = forced[p]
                g.add_alm(p + w, delay=d)
        g.step()
    rej = g.rej_rows()
    assert rej == [28, 38, 41, 57], f"rej rows {rej}"
    spot = [
        {"row": 28, "check": "rej_valid", "value": 1},
        {"row": 41, "check": "rej_valid", "value": 1},
        {"row": 57, "check": "rej_valid", "value": 1},
        {"row": 58, "check": "disch_valid", "value": 0},  # empty slot @50
    ]
    return Scenario(
        "late_records",
        "Max-delay records, empty-slot attribution, back-to-back rejects",
        "Both channels use deterministic 0..3 cycle delays. The bottle "
        "entering at row 20 raises its alarm on the last window beat "
        "(entry+3) delivered 3 cycles late, so attribution happens on the "
        "arrival row itself. Rows 50/51 are empty slots: the row-51 alarm "
        "must attribute to the row-49 bottle (rejected at row 57), not to "
        "the empty pockets. Rows 30/31 are consecutive bad bottles forcing "
        "a 2-beat valve-cooldown stall before the row-41 reject.",
        g, spot)


def scenario_wrap_reset() -> Scenario:
    """255->0 beat wrap with in-flight bottles + a mid-run synchronous reset."""
    n = 290
    g = Gen(n)
    rng = Lcg(0x9A9A_0001)
    reset_rows = set(range(0, 4)) | set(range(200, 204))
    empty_entries = {254, 255}   # so the tick-255 alarm hits bottle@253
    alarm_plan = {
        190: (0, 2),   # rejected at row 198, before the reset
        195: (0, 1),   # cleared by the reset before reaching the port
        210: (0, 2),   # post-reset reject at row 218
        253: (2, 3),   # alarm occurrence tick 255 arrives after the wrap
        256: (0, 1),   # entry on tick 0 right after the wrap
    }
    forced_pos_delay = {253: 3, 256: 3}   # position records cross the wrap
    for p in range(n):
        g.p = p
        rst = 1 if p in reset_rows else 0
        g.drive(rst=rst, req=0 if p < 4 else 1)
        if p >= 4 and not rst and g.predict_grant():
            if p not in empty_entries:
                g.add_pos(p, p & 0xFF,
                          delay=forced_pos_delay.get(p), rng=rng)
            if p in alarm_plan:
                w, d = alarm_plan[p]
                g.add_alm(p + w, delay=d)
        g.step()
    # an extra alarm whose arrival lands inside the reset window: discarded
    assert not g.rows[200]["alm_valid"]
    g.rows[200]["alm_valid"] = 1
    g.rows[200]["alm_tick"] = 197 & 0xFF
    g.alm_events.append({"occ": 197, "arrival": 200})
    # re-run the model over the final rows for a clean expected trace
    g.outs, g.dbgs = run_model(g.rows)
    rej = g.rej_rows()
    assert rej == [198, 218, 261, 264], f"rej rows {rej}"
    post = [p for p in g.disch_rows() if p >= 200]
    assert post[0] == 212, f"first post-reset discharge at {post[0]}"
    spot = [
        {"row": 198, "check": "rej_bottle", "value": 190},
        {"row": 203, "check": "rej_valid", "value": 0},   # bottle@195 was cleared
        {"row": 212, "check": "disch_bottle", "value": 204},
        {"row": 261, "check": "rej_bottle", "value": 253},
        {"row": 264, "check": "rej_valid", "value": 1},
    ]
    return Scenario(
        "wrap_reset",
        "Beat wrap 255->0 plus mid-run synchronous reset",
        "Bottles flow across the 8-bit wrap (entries 253/256, alarms with "
        "occurrence ticks 255/0 delivered after the wrap). A synchronous "
        "reset at rows 200-203 clears the turntable and pending rejects: "
        "the alarmed bottle that entered at row 195 must never be rejected, "
        "records arriving inside the reset window are discarded, and the "
        "first post-reset discharge happens exactly 8 grants after the "
        "first post-reset entry (row 212).",
        g, spot)


def scenario_stall_hold() -> Scenario:
    """Intermittent requests: turntable holds, discharge timed by grant count."""
    n = 64
    g = Gen(n)
    rng = Lcg(0x57A1_0001)
    req_off = set(range(11, 16)) | set(range(31, 34))
    alarmed = {8, 25}
    for p in range(n):
        g.p = p
        req = 0 if (p < 4 or p in req_off) else 1
        g.drive(rst=1 if p < 4 else 0, req=req)
        if req and g.predict_grant():
            g.add_pos(p, 0x40 + (p & 0xF), rng=rng)
            if p in alarmed:
                g.add_alm(p, delay=1)
        g.step()
    grants = g.grant_rows()
    assert all(p not in req_off for p in grants), "grant during a request-off row"
    rej = g.rej_rows()
    assert len(rej) == 2, rej
    # bottle@8 entered on grant #4 and must leave exactly on grant #12.
    assert rej[0] == grants[4 + 8], f"bottle@8 rejected at {rej[0]}"
    spot = [
        {"row": 11, "check": "grant", "value": 0},
        {"row": rej[0], "check": "rej_valid", "value": 1},
        {"row": rej[1], "check": "rej_valid", "value": 1},
    ]
    return Scenario(
        "stall_hold",
        "Intermittent step requests: transport timed by grant count",
        "Step requests pause for rows 11-15 and 31-33. The turntable must "
        "hold while no request is granted, so a bottle's discharge happens "
        "exactly 8 granted steps after its entry regardless of the pauses. "
        "Two alarmed bottles are each rejected once, only when their slot "
        "reaches the port under a granted request.",
        g, spot)


def scenario_fuzz(seed: int, sid: str, ncyc: int = 400) -> Scenario:
    """Seeded pseudo-random contract-conforming stimulus."""
    g = Gen(ncyc)
    rng = Lcg(seed)
    reset_rows = set(range(0, 4))
    r0 = 150 + rng.below(100)
    reset_rows |= set(range(r0, r0 + 3))
    for p in range(ncyc):
        g.p = p
        rst = 1 if p in reset_rows else 0
        req = 0 if rst else (0 if rng.below(4) == 0 else 1)
        g.drive(rst=rst, req=req)
        if req and g.predict_grant():
            if rng.below(3) != 0:  # ~2/3 of slots carry bottles
                g.add_pos(p, rng.below(256), rng=rng)
                if rng.below(5) == 0:  # ~1/5 of bottles alarm
                    g.try_add_alm(p + rng.below(ALM_WINDOW + 1), rng=rng)
        g.step()
    return Scenario(
        sid,
        f"Seeded fuzz stimulus (seed {seed})",
        "Pseudo-random contract-conforming stimulus: random request gaps, "
        "random empty slots, random alarms inside their bottles' windows, "
        "random 0..3 cycle delivery delays on both channels, and a random "
        "mid-run reset window. The measured trace must match the reference "
        "model row by row.",
        g, [])


def scenario_demo() -> Scenario:
    """Compact tour used as the default payload of POST /api/reject/simulate."""
    n = 70
    g = Gen(n)
    rng = Lcg(0xDE60_0001)
    # entry row -> (alarm occurrence offset w, alarm delay); occurrence is
    # the entry's own beat so each alarm hits its own bottle.
    alarmed = {10: (0, 2), 24: (0, 1), 36: (0, 0), 37: (0, 3)}
    same_number = {20, 24}
    bottle_seq = 0
    for p in range(n):
        g.p = p
        g.drive(rst=1 if p < 4 else 0, req=0 if p < 4 else 1)
        if p >= 4 and g.predict_grant():
            if p % 6 != 5:  # every 6th slot empty
                bottle = 0x66 if p in same_number else (0x30 + bottle_seq) & 0xFF
                g.add_pos(p, bottle, delay=3 if p == 50 else None, rng=rng)
                bottle_seq += 1
            if p in alarmed:
                w, d = alarmed[p]
                g.add_alm(p + w, delay=d)
        g.step()
    rej = g.rej_rows()
    assert rej == [18, 32, 44, 47], f"demo rej rows {rej}"
    spot = [
        {"row": 18, "check": "rej_valid", "value": 1},
        {"row": 28, "check": "disch_bottle", "value": 0x66},
        {"row": 28, "check": "rej_valid", "value": 0},
        {"row": 32, "check": "rej_bottle", "value": 0x66},
        {"row": 44, "check": "rej_valid", "value": 1},
        {"row": 45, "check": "grant", "value": 0},
        {"row": 46, "check": "grant", "value": 0},
        {"row": 47, "check": "rej_valid", "value": 1},
    ]
    return Scenario(
        "demo",
        "Guided tour: good flow, one reject, same-number pair, valve pacing",
        "Default payload for POST /api/reject/simulate. Bottles flow with "
        "every 6th slot empty; the bottle entering at row 10 is rejected at "
        "row 18; bottles 0x66 entering at rows 20/24 share a number but "
        "only the alarmed one (row 24) is rejected at row 32; two "
        "consecutive bad bottles at rows 36/37 pace the air valve, stalling "
        "requests 2 beats (rows 45-46) before the row-47 reject.",
        g, spot)


def build_all() -> Dict[str, Scenario]:
    scs = [
        scenario_demo(),
        scenario_good_flow(),
        scenario_valve_spacing(),
        scenario_same_number(),
        scenario_late_records(),
        scenario_wrap_reset(),
        scenario_stall_hold(),
        scenario_fuzz(0xF00D_0001, "fuzz_a"),
        scenario_fuzz(0xF00D_0002, "fuzz_b"),
    ]
    return {s.sid: s for s in scs}


def expected_for(rows: List[dict]):
    """Reference outputs + debug for an arbitrary input row list."""
    return run_model(rows)
