"""Scenario definitions, vector packing and an independent reference model.

This module is the single source of truth for the Icarus Verilog simulation
used by the FastAPI service and by scripts/run_sim.sh.  It is pure Python
standard library so the same scenarios can be generated without installing
anything extra.

Coordinate convention (must match sim/tb_torque_tracker.v):

* A scenario is a sequence of N cycle rows indexed 0..N-1.  Row p drives the
  8-bit beat number ``tick = p & 0xFF``.  The DUT samples vector word p at
  rising-edge index p.
* An event with occurrence row ``o`` carries occurrence tick ``o & 0xFF``.
  Its input record is presented at arrival row ``a = o + d`` with delay
  ``d in 0..3`` (the generators additionally keep each channel's arrivals
  ordered and at most one record per row).
* The trace monitor logs registered DUT outputs in the active region of edge
  p, so a report decided while sampling row d first appears on trace row
  ``d+1``.  The measured latency is ``report_row - o`` and the contract is
  ``0 <= latency <= 4``.

The reference attribution is the spec itself, evaluated on exact integer
row coordinates (wrap-proof): for alarm at occurrence oa pick the position
with the greatest occurrence row op <= oa (equality = same beat -> new
bottle).  Alarms explicitly marked discarded (e.g. swallowed by reset) must
never produce a report.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


# ---------------------------------------------------------------------------
# Vector packing (36 bits), see tb_torque_tracker.v
# ---------------------------------------------------------------------------
def pack_word(
    rst: int,
    tick: int,
    pos_v: int,
    pos_tick: int,
    pos_bottle: int,
    alm_v: int,
    alm_tick: int,
) -> int:
    w = 0
    w |= (rst & 1) << 35
    w |= (tick & 0xFF) << 27
    w |= (pos_v & 1) << 26
    w |= (pos_tick & 0xFF) << 18
    w |= (pos_bottle & 0xFF) << 10
    w |= (alm_v & 1) << 9
    w |= (alm_tick & 0xFF) << 1
    return w


def word_to_hex(w: int) -> str:
    return f"{w & ((1 << 36) - 1):09X}"


# ---------------------------------------------------------------------------
# Deterministic PRNG + ordered bounded-delay scheduler
# ---------------------------------------------------------------------------
class Lcg:
    def __init__(self, seed: int):
        self.state = seed & 0x7FFFFFFF

    def next(self) -> int:
        self.state = (self.state * 1103515245 + 12345) & 0x7FFFFFFF
        return self.state


def greedy_arrivals(occ_rows: List[int], rng: Lcg, max_delay: int = 3) -> List[int]:
    """Assign arrival rows a_i = o_i + d_i (d in 0..3), keeping the channel
    in occurrence order and at most one arrival per row.  Because occurrence
    rows are strictly increasing, the greedy push never exceeds o_i + 3."""
    arrivals: List[int] = []
    for o in occ_rows:
        d = rng.next() % (max_delay + 1)
        a = o + d
        if arrivals:
            a = max(a, arrivals[-1] + 1)
        if a > o + max_delay:  # defensive; should never happen
            raise RuntimeError(f"delay schedule violated bound: o={o} a={a}")
        arrivals.append(a)
    return arrivals


@dataclass
class Event:
    occ: int
    tick: int
    arrival: int
    data: int = 0  # bottle for positions


@dataclass
class Scenario:
    sid: str
    title: str
    description: str
    ncyc: int
    words: List[int]
    positions: List[Event] = field(default_factory=list)
    alarms: List[Event] = field(default_factory=list)
    # Alarms that the spec says must be dropped (reset) and never reported.
    discarded_alarms: List[Event] = field(default_factory=list)
    # Extra exact spot checks evaluated by the checker:
    #   {"tick": t, "bottle": b|None, "has": bool, "latency": L}
    spot_checks: List[dict] = field(default_factory=list)

    def reset_runs(self) -> List[tuple]:
        """Contiguous inclusive row ranges where the packed rst bit is high."""
        runs: List[tuple] = []
        start = None
        for p, w in enumerate(self.words):
            rst = (w >> 35) & 1
            if rst and start is None:
                start = p
            elif not rst and start is not None:
                runs.append((start, p - 1))
                start = None
        if start is not None:
            runs.append((start, len(self.words) - 1))
        return runs

    def _segments(self) -> List[tuple]:
        """Non-reset epoch segments as inclusive (start, end) row ranges."""
        runs = self.reset_runs()
        segs: List[tuple] = []
        cur = 0
        for rs, re_ in runs:
            if cur <= rs - 1:
                segs.append((cur, rs - 1))
            cur = re_ + 1
        if cur < self.ncyc:
            segs.append((cur, self.ncyc - 1))
        return segs

    def expected_reports(self) -> List[dict]:
        """Reference report list in alarm occurrence order.

        Attribution is evaluated per reset epoch: a synchronous reset clears
        all pending records and ownership, and any record presented while rst
        is high is ignored by the DUT.  Only position records accepted in the
        same non-reset segment as the alarm count, and the winner is the
        greatest occurrence row op <= alarm occurrence (tie -> new bottle).
        """
        segs = self._segments()

        def segment_of(row: int) -> Optional[tuple]:
            for s, e in segs:
                if s <= row <= e:
                    return (s, e)
            return None

        out: List[dict] = []
        for a in sorted(self.alarms, key=lambda e: e.occ):
            seg = segment_of(a.arrival)
            winner: Optional[int] = None
            if seg is not None:
                s, e = seg
                candidates = [
                    p for p in self.positions
                    if s <= p.arrival <= e and p.occ <= a.occ
                ]
                if candidates:
                    winner = max(candidates, key=lambda p: p.occ).data
            out.append(
                {
                    "occ": a.occ,
                    "tick": a.tick,
                    "bottle": winner,
                    "has": winner is not None,
                }
            )
        return out


class RowBuilder:
    def __init__(self, ncyc: int):
        self.n = ncyc
        self.rows: List[dict] = [
            {
                "rst": 0,
                "tick": p & 0xFF,
                "pv": 0,
                "pt": 0,
                "pb": 0,
                "av": 0,
                "at": 0,
            }
            for p in range(ncyc)
        ]

    def set_reset(self, rows: List[int]) -> None:
        for p in rows:
            self.rows[p]["rst"] = 1

    def add_pos(self, occ: int, bottle: int, delay: int) -> Event:
        a = occ + delay
        if not (0 <= a < self.n):
            raise ValueError(f"pos arrival out of range: occ={occ} d={delay}")
        r = self.rows[a]
        if r["pv"]:
            raise ValueError(f"two positions arrive row {a}")
        r["pv"] = 1
        r["pt"] = occ & 0xFF
        r["pb"] = bottle & 0xFF
        return Event(occ=occ, tick=occ & 0xFF, arrival=a, data=bottle & 0xFF)

    def add_alm(self, occ: int, delay: int) -> Event:
        a = occ + delay
        if not (0 <= a < self.n):
            raise ValueError(f"alarm arrival out of range: occ={occ} d={delay}")
        r = self.rows[a]
        if r["av"]:
            raise ValueError(f"two alarms arrive row {a}")
        r["av"] = 1
        r["at"] = occ & 0xFF
        return Event(occ=occ, tick=occ & 0xFF, arrival=a)

    def words(self) -> List[int]:
        return [
            pack_word(
                r["rst"], r["tick"], r["pv"], r["pt"], r["pb"], r["av"], r["at"]
            )
            for r in self.rows
        ]


# ---------------------------------------------------------------------------
# Scenario 1: the mandated 255 -> 0 wrap sample
#   * beat-255 alarm is delivered first (delay 0 at row 255)
#   * the same-beat new bottle (0xA5) is delivered 3 cycles late (row 258)
#   * a post-wrap beat-0 bottle (0x03) is delivered at row 259
#   * surrounding ties / gaps exercise exact wrap matching
# ---------------------------------------------------------------------------
def scenario_wrap() -> Scenario:
    n = 280
    b = RowBuilder(n)
    b.set_reset([0, 1, 2, 3])

    positions: List[Event] = []
    alarms: List[Event] = []

    # Earlier bottle at beat 248, same-beat alarm -> new bottle 0x11.
    positions.append(b.add_pos(248, 0x11, 0))
    alarms.append(b.add_alm(248, 0))

    # THE mandated sample: alarm of beat 255 arrives at row 255 (delay 0),
    # its same-beat bottle 0xA5 arrives 3 beats later at row 258.
    alarms.append(b.add_alm(255, 0))
    positions.append(b.add_pos(255, 0xA5, 3))

    # Post-wrap bottle at beat 0 (occ row 256), delay 3 -> arrival row 259;
    # ordered after the beat-255 position delivery.  Its alarm is at row 256.
    positions.append(b.add_pos(256, 0x03, 3))
    alarms.append(b.add_alm(256, 0))

    # Beat 4: normal same-beat pair.
    positions.append(b.add_pos(260, 0x04, 0))
    alarms.append(b.add_alm(260, 0))

    # Alarm at beat 6 (delayed 1): latest bottle remains beat-4 / 0x04.
    alarms.append(b.add_alm(262, 1))

    # Beat 9 pair with the bottle delayed 2.
    positions.append(b.add_pos(265, 0x05, 2))
    alarms.append(b.add_alm(265, 0))

    return Scenario(
        sid="wrap_tie_late3",
        title="Wrap 255->0: beat-255 alarm first, same-beat bottle 3 cycles late",
        description=(
            "Crosses the 8-bit wrap. The tick-255 over-torque alarm is fed at "
            "row 255 while the tick-255 new bottle (0xA5) is only delivered at "
            "row 258 (delay 3). A tick-0 bottle (0x03) follows after the wrap. "
            "The matcher must attribute the tick-255 alarm to 0xA5 (tie = new "
            "bottle), never to the older 0x11 or the post-wrap 0x03, and every "
            "report must land within 4 cycles of occurrence."
        ),
        ncyc=n,
        words=b.words(),
        positions=positions,
        alarms=alarms,
        spot_checks=[
            {"tick": 255, "bottle": 0xA5, "has": True, "latency": 4, "row": 259},
            {"tick": 0, "bottle": 0x03, "has": True, "latency": 4, "row": 260},
            {"tick": 248, "bottle": 0x11, "has": True, "latency": 1, "row": 249},
        ],
    )


# ---------------------------------------------------------------------------
# Scenario 2: both channels stream every cycle at full rate, delay 0.
# Every alarm ties with the position of the same beat -> no loss/dup/mismatch,
# one report per cycle back-to-back.
# ---------------------------------------------------------------------------
def scenario_fullrate() -> Scenario:
    n = 130
    b = RowBuilder(n)
    b.set_reset([0, 1, 2, 3])

    positions: List[Event] = []
    alarms: List[Event] = []
    lo, hi = 20, 100
    for p in range(lo, hi + 1):
        bottle = (p * 13 + 0x37) & 0xFF
        positions.append(b.add_pos(p, bottle, 0))
        alarms.append(b.add_alm(p, 0))

    return Scenario(
        sid="continuous_fullrate",
        title="Continuous full-rate both channels (one record/cycle each)",
        description=(
            "From row 20 through 100 both channels present one record every "
            "cycle with zero delay. Each alarm shares its beat with a position "
            "carrying a deterministic bottle number. The DUT must emit 81 "
            "ordered reports at one per cycle with no loss, duplication or "
            "misattribution."
        ),
        ncyc=n,
        words=b.words(),
        positions=positions,
        alarms=alarms,
    )


# ---------------------------------------------------------------------------
# Scenario 3: dense streams with deterministic 0..3 cycle delays on both
# channels and greedy ordering; positions every other beat, alarms every beat.
# ---------------------------------------------------------------------------
def scenario_delayed() -> Scenario:
    n = 190
    b = RowBuilder(n)
    b.set_reset([0, 1, 2, 3])

    pos_occs = list(range(10, 151, 2))          # every other beat
    alm_occs = list(range(10, 151))             # every beat

    pos_rng = Lcg(0x5EED_0001)
    alm_rng = Lcg(0x5EED_0002)
    pos_arr = greedy_arrivals(pos_occs, pos_rng)
    alm_arr = greedy_arrivals(alm_occs, alm_rng)

    positions: List[Event] = []
    alarms: List[Event] = []
    for o, a in zip(pos_occs, pos_arr):
        bottle = (o * 17 + 5) & 0xFF
        # Place via the builder at the scheduled arrival row: temporarily use
        # add_pos with delay = a - o (guaranteed 0..3 by the scheduler).
        positions.append(b.add_pos(o, bottle, a - o))
    for o, a in zip(alm_occs, alm_arr):
        alarms.append(b.add_alm(o, a - o))

    return Scenario(
        sid="delayed_streams",
        title="Dense ordered streams with independent 0..3 beat delays",
        description=(
            "71 position records (every second beat) and 141 alarm records "
            "(every beat) are each delayed by a deterministic LCG chosen "
            "0..3 cycles, scheduled without channel reordering or collisions. "
            "Odd-beat alarms attribute to the previous even-beat bottle; "
            "even-beat alarms tie to the same-beat new bottle. Checks the "
            "4-beat bound under queue pressure and verifies every report."
        ),
        ncyc=n,
        words=b.words(),
        positions=positions,
        alarms=alarms,
    )


# ---------------------------------------------------------------------------
# Scenario 4: mid-stream synchronous reset discards pending records and
# ownership; after reset the first alarm has no attribution, then bottles
# flow again.
# ---------------------------------------------------------------------------
def scenario_reset() -> Scenario:
    n = 100
    b = RowBuilder(n)
    b.set_reset([0, 1, 2, 3])

    positions: List[Event] = []
    alarms: List[Event] = []
    discarded: List[Event] = []

    # Pre-reset completed pair at beat 20 (report must survive into trace).
    positions.append(b.add_pos(20, 0x10, 0))
    alarms.append(b.add_alm(20, 0))

    # Pending alarm at beat 32 whose tie bottle is delayed to row 35 -- which
    # falls inside the reset window rows 34..37.  Reset must discard both the
    # pending alarm and the late position record.
    alarms.append(b.add_alm(32, 0))
    discarded.append(alarms[-1])
    b.set_reset([34, 35, 36, 37])
    positions.append(b.add_pos(32, 0x22, 3))   # arrives row 35 while rst=1

    # Post-reset stream restarts. First alarm at beat 50 has no prior bottle
    # after reset -> rep_has=0.
    alarms.append(b.add_alm(50, 0))

    # First post-reset bottle at beat 55.
    positions.append(b.add_pos(55, 0x77, 0))

    # Same-beat tie at beat 60 -> new bottle 0x88.
    positions.append(b.add_pos(60, 0x88, 0))
    alarms.append(b.add_alm(60, 0))

    # Alarm at beat 62 -> latest bottle is beat-60 / 0x88 (old ownership
    # from before reset, 0x10/0x22, must not survive).
    alarms.append(b.add_alm(62, 0))

    return Scenario(
        sid="reset_discard",
        title="Synchronous reset discards pending reports and ownership",
        description=(
            "A completed beat-20 report is followed by a beat-32 alarm whose "
            "same-beat bottle arrives during the reset window (rows 34-37); "
            "both pending records must be discarded with no report. After "
            "reset the streams restart: the beat-50 alarm precedes the first "
            "new bottle and is reported with no attribution (rep_has=0); "
            "later alarms map to post-reset bottles 0x77/0x88 only."
        ),
        ncyc=n,
        words=b.words(),
        positions=positions,
        alarms=alarms,
        discarded_alarms=discarded,
        spot_checks=[
            {"tick": 50, "bottle": None, "has": False, "latency": 4, "row": 54},
            {"tick": 60, "bottle": 0x88, "has": True, "latency": 1, "row": 61},
        ],
    )


# ---------------------------------------------------------------------------
# Scenario 5: BOTH channels full-rate every beat with independent 0..3 delays
# (greedy ordered scheduling).  Every alarm ties with its same-beat position;
# this is the hardest continuous-throughput / skew / queue-pressure case.
# ---------------------------------------------------------------------------
def scenario_fullrate_delayed() -> Scenario:
    n = 170
    b = RowBuilder(n)
    b.set_reset([0, 1, 2, 3])

    occs = list(range(20, 121))  # 101 consecutive beats
    pos_arr = greedy_arrivals(occs, Lcg(0xA11CE_0001))
    alm_arr = greedy_arrivals(occs, Lcg(0xB0B_0002))

    positions: List[Event] = []
    alarms: List[Event] = []
    for o, a in zip(occs, pos_arr):
        bottle = (o * 29 + 0x5A) & 0xFF
        positions.append(b.add_pos(o, bottle, a - o))
    for o, a in zip(occs, alm_arr):
        alarms.append(b.add_alm(o, a - o))

    return Scenario(
        sid="continuous_delayed",
        title="Full-rate both channels with independent 0..3 beat delays",
        description=(
            "For 101 consecutive beats both channels emit one record per beat; "
            "each channel gets its own deterministic 0..3 cycle delay schedule "
            "that preserves order and one-record-per-row delivery. Cross-channel "
            "skew means the tie position of an alarm may arrive after it. All "
            "101 alarms must be reported in occurrence order with the same-beat "
            "bottle and latency <= 4, with no overflow."
        ),
        ncyc=n,
        words=b.words(),
        positions=positions,
        alarms=alarms,
    )


def build_all() -> Dict[str, Scenario]:
    scs = [
        scenario_wrap(),
        scenario_fullrate(),
        scenario_delayed(),
        scenario_reset(),
        scenario_fullrate_delayed(),
    ]
    return {s.sid: s for s in scs}


def write_vector_files(root: "str | os.PathLike") -> Dict[str, str]:
    """Write <root>/<sid>.mem and expected.json; return sid -> mem path."""
    import json
    import os

    root = os.fspath(root)
    os.makedirs(root, exist_ok=True)
    paths: Dict[str, str] = {}
    meta = {}
    for sid, sc in build_all().items():
        mem_path = os.path.join(root, f"{sid}.mem")
        with open(mem_path, "w", encoding="ascii") as fh:
            for w in sc.words:
                fh.write(word_to_hex(w) + "\n")
        paths[sid] = mem_path
        meta[sid] = {
            "title": sc.title,
            "description": sc.description,
            "ncyc": sc.ncyc,
            "expected_reports": sc.expected_reports(),
            "discarded_ticks": [e.tick for e in sc.discarded_alarms],
            "spot_checks": sc.spot_checks,
        }
    with open(os.path.join(root, "expected.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2, ensure_ascii=False)
    return paths
