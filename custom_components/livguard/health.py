"""Early signs of a failing cell, worked out from the battery's own readings.

`HealthMonitor.process` gets every reading (one each 8 s or so) and returns the
events to announce. It knows nothing about Home Assistant or Telegram.

What it looks for comes from published studies of LFP cells: one cell's resistance
drifting away from the others, a cell that loses charge, and unusual heat or voltage.
The limits are NOT from those studies, which give none for a home battery: they are
set just outside the range a healthy 8-cell, 150 Ah battery shows. The battery's own
protections stay the real safety net, and two temperature probes can't see every cell.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from statistics import median
from typing import Any

WATCH, URGENT = 1, 2
CELLS = 8

MAX_GAP = 60  # readings further apart than this don't count as continuous
CLEAR_AFTER = 10 * 60  # back to normal this long = over
WATCH_REPEAT = 6 * 3600  # the same "watch" at most this often
URGENT_REPEAT = 30 * 60  # an urgent sign that goes on is repeated this often...
URGENT_REPEATS = 3  # ...this many times, then every WATCH_REPEAT

RISE_WINDOW = 10 * 60
DROP_WINDOW = 60
DROP_VOLTS = 0.050
DROP_STEADY_A = 2.0  # the load may move this much during the drop
LOAD_SETTLED = 60  # discharging this long before the spread counts
MID_CHARGE = (20.0, 95.0)  # cells naturally spread apart near empty and full
FULL_SETTLED = 3600  # resting at full this long before it counts
REST_HOURS = 24
STEP_AMPS = 5.0
STEP_GAP = 20
STEPS_KEPT = 40
STEPS_NEEDED = 12
STEPS_MAX_AGE = 180 * 86400


@dataclass(frozen=True)
class Rule:
    watch: float | None
    urgent: float
    back: float  # must come back this far inside the limit to be over
    hold_watch: float  # seconds the limit must be passed for
    hold_urgent: float
    low: bool = False  # alert below the limit instead of above
    lasting: bool = False  # a slow finding: say it once, don't repeat every half hour


RULES: dict[str, Rule] = {
    "hot": Rule(40, 50, 2, 60, 15),  # °C
    "heating_fast": Rule(5, 10, 2, 15, 15),  # °C in 10 min
    "probe_gap": Rule(5, 10, 2, 120, 30),  # °C
    "cell_high": Rule(3.60, 3.65, 0.03, 60, 15),  # V
    "cell_low": Rule(3.00, 2.80, 0.05, 60, 15, low=True),  # V
    "spread_load": Rule(30, 60, 5, 120, 60),  # mV
    "sudden_drop": Rule(None, DROP_VOLTS * 1000, 20, 0, 0),  # mV
    "low_at_full": Rule(30, 60, 5, 0, 0, lasting=True),  # mV, 24 h average
    "resistance": Rule(0.33, 0.66, 0.05, 0, 0, lasting=True),  # mOhm
    "health": Rule(90, 80, 1, 600, 600, low=True, lasting=True),  # %
}
# While one of these is on, losing contact with the battery is itself alarming.
DANGER = ("hot", "heating_fast", "probe_gap", "cell_high", "cell_low", "sudden_drop")


@dataclass(frozen=True)
class Event:
    rule: str
    level: int  # WATCH, URGENT, or 0 when it is over
    value: float
    cell: int | None = None
    repeat: bool = False


class HealthMonitor:
    def __init__(self, saved: dict[str, Any] | None = None) -> None:
        saved = saved or {}
        # Slow findings survive restarts; the fast ones start again.
        self._active: dict[str, dict[str, Any]] = dict(saved.get("active") or {})
        self._sent: dict[str, float] = dict(saved.get("sent") or {})
        self._hours: list[list[float]] = [list(h) for h in saved.get("hours") or []]
        self._steps: list[list[Any]] = [list(s) for s in saved.get("steps") or []]
        self._since: dict[tuple[str, int], float] = {}
        self._ok_since: dict[str, float] = {}
        self._last: tuple[float, float, list[float]] | None = None
        self._temps: deque[tuple[float, float]] = deque()
        self._recent: deque[tuple[float, float, list[float]]] = deque()
        self._load_since: float | None = None
        self._full_since: float | None = None
        self._hour_sum = [0.0] * CELLS
        self._hour_secs = 0.0

    def state(self) -> dict[str, Any]:
        """What to keep across restarts (plain lists and numbers)."""
        return {"active": self._active, "sent": self._sent, "hours": self._hours, "steps": self._steps}

    @property
    def danger(self) -> list[str]:
        return [r for r in DANGER if r in self._active]

    # ---- one reading --------------------------------------------------

    def process(self, d: dict[str, Any], now: float) -> list[Event]:
        events: list[Event] = []
        volts = [d.get(f"cell_{i}") for i in range(1, CELLS + 1)]
        amps, soc = d.get("current"), d.get("soc_precise", d.get("soc"))
        if self._last and not 0 < now - self._last[0] <= MAX_GAP:
            self._after_gap()

        t_max, t_min = d.get("temp_max"), d.get("temp_min")
        if _temp_ok(t_max):
            events += self._check("hot", t_max, now)
            self._temps.append((now, t_max))
            while now - self._temps[0][0] > RISE_WINDOW:
                self._temps.popleft()
            events += self._check("heating_fast", t_max - min(t for _, t in self._temps), now)
            if _temp_ok(t_min):
                events += self._check("probe_gap", t_max - t_min, now)

        # 0 or 6.5 V is a misread, not a cell.
        if amps is not None and all(v is not None and 0.5 < v < 5 for v in volts):
            events += self._voltages(volts, amps, soc, now)  # type: ignore[arg-type]
            self._last = (now, amps, volts)  # type: ignore[assignment]
        else:
            self._last = None

        soh = d.get("soh")
        if soh is not None and 0 < soh <= 100:
            events += self._check("health", soh, now)
        return events

    def _after_gap(self) -> None:
        self._temps.clear()
        self._recent.clear()
        self._since.clear()
        self._ok_since.clear()
        self._load_since = self._full_since = None
        self._last = None

    def _voltages(self, volts: list[float], amps: float, soc: float | None, now: float) -> list[Event]:
        events: list[Event] = []
        hi, lo = max(volts), min(volts)
        low_cell = volts.index(lo) + 1
        events += self._check("cell_high", hi, now, volts.index(hi) + 1)
        events += self._check("cell_low", lo, now, low_cell)
        off = _offsets(volts)
        middle = soc is not None and MID_CHARGE[0] <= soc <= MID_CHARGE[1]

        # Spread while supplying power.
        self._load_since = (self._load_since or now) if amps < -1 and middle else None
        if self._load_since is not None and now - self._load_since >= LOAD_SETTLED:
            events += self._check("spread_load", (hi - lo) * 1000, now, low_cell)

        # One cell falling away from the rest with no change in load.
        while self._recent and now - self._recent[0][0] > DROP_WINDOW:
            self._recent.popleft()
        drop, drop_cell = 0.0, None
        window = [a for _, a, _ in self._recent] + [amps]
        # (Charging near full, cells race each other: that isn't a fault.)
        if self._recent and max(window) - min(window) <= DROP_STEADY_A and not (amps > 1 and not middle):
            for i in range(CELLS):
                fell = max(o[i] for _, _, o in self._recent) - off[i]
                # It must also end up below the others, not just come back to them.
                size = min(fell, -off[i])
                if size > drop:
                    drop, drop_cell = size, i + 1
        if "sudden_drop" in self._active:  # over only once the cell is level again
            drop = max(drop, -min(off))
            drop_cell = off.index(min(off)) + 1
        events += self._check("sudden_drop", drop * 1000, now, drop_cell)
        self._recent.append((now, amps, off))

        events += self._rest(off, amps, soc, now)
        events += self._resistance(volts, amps, middle, now)
        return events

    def _rest(self, off: list[float], amps: float, soc: float | None, now: float) -> list[Event]:
        """A cell that sits lower than the others while full is losing charge."""
        if abs(amps) >= 0.5 or soc is None or soc < 99:
            self._full_since = None
            return []
        self._full_since = self._full_since or now
        if self._last is None or now - self._full_since < FULL_SETTLED:
            return []
        dt = now - self._last[0]
        self._hour_secs += dt
        for i in range(CELLS):
            self._hour_sum[i] += off[i] * dt
        if self._hour_secs < 3600:
            return []
        self._hours.append([round(s / self._hour_secs * 1000, 2) for s in self._hour_sum])
        del self._hours[:-REST_HOURS]
        self._hour_sum, self._hour_secs = [0.0] * CELLS, 0.0
        if len(self._hours) < REST_HOURS:
            return []
        mean = [sum(h[i] for h in self._hours) / REST_HOURS for i in range(CELLS)]
        return self._check("low_at_full", -min(mean), now, mean.index(min(mean)) + 1)

    def _resistance(self, volts: list[float], amps: float, middle: bool, now: float) -> list[Event]:
        """Each jump in current shows every cell's resistance: volts moved / amps moved."""
        if self._last is None or not middle:
            return []
        t0, a0, v0 = self._last
        jump = amps - a0
        if abs(jump) < STEP_AMPS or now - t0 > STEP_GAP:
            return []
        r = [(v - w) / jump * 1000 for v, w in zip(volts, v0, strict=True)]
        if not all(-0.5 < x < 10 for x in r):
            return []
        self._steps.append([round(now), *(round(x, 3) for x in _offsets(r))])
        self._steps = [s for s in self._steps if now - s[0] <= STEPS_MAX_AGE][-STEPS_KEPT:]
        if (extra := self.extra_resistance()) is None:
            return []
        return self._check("resistance", max(extra), now, extra.index(max(extra)) + 1)

    def extra_resistance(self) -> list[float] | None:
        """How far each cell's resistance is from the others (mOhm), once there's enough to go on."""
        if len(self._steps) < STEPS_NEEDED:
            return None
        return [round(median(s[i + 1] for s in self._steps), 3) for i in range(CELLS)]

    # ---- limits -------------------------------------------------------

    def _check(self, name: str, value: float, now: float, cell: int | None = None) -> list[Event]:
        rule = RULES[name]
        sign = -1 if rule.low else 1

        def past(limit: float | None, slack: float = 0.0) -> bool:
            return limit is not None and sign * (value - limit) >= -slack - 1e-9

        reached = 0
        for level, limit, hold in (
            (WATCH, rule.watch, rule.hold_watch),
            (URGENT, rule.urgent, rule.hold_urgent),
        ):
            if not past(limit):
                self._since.pop((name, level), None)
            elif now - self._since.setdefault((name, level), now) >= hold:
                reached = level

        active = self._active.get(name)
        if active is None:
            if not reached:
                return []
            self._active[name] = {"level": reached, "cell": cell}
            self._ok_since.pop(name, None)
            if reached == WATCH and now - self._sent.get(name, 0) < WATCH_REPEAT:
                self._active[name]["quiet"] = True
                return []
            self._sent[name] = now
            return [Event(name, reached, value, cell)]

        if reached > active["level"]:
            self._active[name] = {"level": reached, "cell": cell}
            self._sent[name] = now
            self._ok_since.pop(name, None)
            return [Event(name, reached, value, cell)]
        if past(rule.watch if rule.watch is not None else rule.urgent, rule.back):
            self._ok_since.pop(name, None)
            if (
                active["level"] == URGENT
                and past(rule.urgent)
                and not rule.lasting
                and now - self._sent.get(name, 0)
                >= (URGENT_REPEAT if active.get("repeats", 0) < URGENT_REPEATS else WATCH_REPEAT)
            ):
                active["repeats"] = active.get("repeats", 0) + 1
                self._sent[name] = now
                return [Event(name, URGENT, value, cell, repeat=True)]
            return []
        since = self._ok_since.setdefault(name, now)
        if not rule.lasting and now - since < CLEAR_AFTER:
            return []
        del self._active[name]
        self._ok_since.pop(name, None)
        return [] if active.get("quiet") else [Event(name, 0, value, active.get("cell"))]


def _temp_ok(t: Any) -> bool:
    return t is not None and -40 <= t <= 127  # -58 = probe not fitted


def _offsets(values: list[float]) -> list[float]:
    """Each value minus the middle of the other cells, so one odd cell stands out."""
    return [v - median(values[:i] + values[i + 1 :]) for i, v in enumerate(values)]
