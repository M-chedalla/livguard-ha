"""Optional Telegram alerts, sent by the integration itself.

Turned on and tuned in the integration's Configure dialog: no YAML needed.
Each reading from the battery (every 8 s) goes through `LivGuardAlerts.process`,
which keeps a little state (is there a power cut, which levels were announced,
is a balancing run going on) and sends a message when something changes. The
state that matters across restarts is saved, so a restart in the middle of a
power cut doesn't announce it twice.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

import aiohttp

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from datetime import timedelta

from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, FAULT_NAMES, PROTECTION_NAMES, WARNING_NAMES
from .health import URGENT, Event, HealthMonitor
from .protocol import TRIP_COUNTERS

_LOGGER = logging.getLogger(__name__)

# Options (set in the Configure dialog).
CONF_ENABLED = "telegram_enabled"
CONF_TOKEN = "bot_token"
CONF_CHAT = "chat_id"
CONF_LEVELS = "battery_levels"
CONF_SUMMARY_TIME = "summary_time"
ALERT_POWER_CUT = "alert_power_cut"
ALERT_RESTORED = "alert_power_restored"
ALERT_LEVELS = "alert_battery_levels"
ALERT_LOAD = "alert_load_changes"
CONF_LOAD_STEP = "load_change_step"
DEFAULT_LOAD_STEP = 50
ALERT_PROTECTIONS = "alert_protections"
ALERT_WARNINGS = "alert_warnings"
ALERT_BALANCING = "alert_cell_balancing"
ALERT_SUMMARY = "alert_daily_summary"
ALERT_NO_DATA = "alert_no_data"
ALERT_HEALTH = "alert_battery_health"
ALERT_KEYS = (
    ALERT_POWER_CUT,
    ALERT_RESTORED,
    ALERT_LOAD,
    ALERT_LEVELS,
    ALERT_PROTECTIONS,
    ALERT_WARNINGS,
    ALERT_HEALTH,
    ALERT_BALANCING,
    ALERT_NO_DATA,
    ALERT_SUMMARY,
)
DEFAULT_LEVELS = "40, 30, 25, 20, 15, 10, 5"
DEFAULT_SUMMARY_TIME = "21:00:00"

TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"

# Timings (seconds).
THRESHOLD_A = 0.5  # current below -0.5 A = discharging = no mains
CUT_AFTER = 20  # discharging this long = power cut
RESTORE_AFTER = 30  # not discharging this long = power back
MAX_GAP = 120  # longer gaps between readings (restart, Bluetooth drop-out)...
GAP_FILL_MAX = 30 * 60  # ...up to 30 min are filled in at the last known load
OUTAGE_SAVE_EVERY = 60  # during a power cut, save the running total once a minute
WARNING_HOLD = 60  # a warning must last this long
WARNING_GAP = 30 * 60  # at most one warning message per 30 min
BALANCE_START = 30  # balancing on this long = a run started
BALANCE_END = 120  # off this long = the run finished
LOAD_MIN_GAP = 60  # at most one load-change message a minute
# A load change is announced once the Average load has held still (within
# LOAD_SETTLE_BAND watts) for LOAD_SETTLE seconds, so one appliance switching on or
# off gives one message with the full change, not one per step of the 1-minute
# average catching up. A load that never settles is announced after LOAD_SETTLE_MAX.
LOAD_SETTLE = 30
LOAD_SETTLE_BAND = 15
LOAD_SETTLE_MAX = 120
# If Telegram can't be reached (internet blips are common in a power cut), try
# again after these waits before giving up. A late message says when it was due.
SEND_RETRY_DELAYS = (30, 60, 120, 300)
# No fresh reading from the battery for this long = tell the user (Bluetooth, the
# proxy or the battery itself is unreachable). Checked every NO_DATA_CHECK seconds.
NO_DATA_AFTER = 5 * 60
NO_DATA_CHECK = 30
# Sooner when the last readings showed something dangerous (heat, odd voltages).
NO_DATA_AFTER_DANGER = 2 * 60
NO_DATA_SAVE_EVERY = 60

# Battery health signs (see health.py): what happened, and what to do about it.
HEALTH_TEXT = {
    "hot": "The battery is hot: {v:.0f} °C",
    "heating_fast": "The battery is heating up fast: +{v:.0f} °C in 10 minutes",
    "probe_gap": "One side of the battery is {v:.0f} °C hotter than the other",
    "cell_high": "Cell {c} is too high: {v:.3f} V",
    "cell_low": "Cell {c} is too low: {v:.3f} V",
    "spread_load": "Cell {c} is falling behind under load: cells are {v:.0f} mV apart",
    "sudden_drop": "Cell {c} suddenly dropped {v:.0f} mV below the others, with no change in load",
    "low_at_full": "Cell {c} sits {v:.0f} mV below the others at full charge (24 h average)",
    "resistance": "Cell {c} has {v:.2f} mΩ more resistance than the others",
    "health": "Battery health is down to {v:.0f}%",
}
HEALTH_ADVICE = {
    "hot": ("Check that it has air around it.", "Cut the load and the charging if you can do it safely."),
    "heating_fast": ("Keep an eye on it.", "Cut the load and the charging if you can do it safely."),
    "probe_gap": ("One part is working harder: keep an eye on it.", "One cell may be overheating."),
    "cell_high": ("Watch whether it goes higher while charging.", "Stop charging: switch off the mains to the inverter."),
    "cell_low": ("Reduce the load.", "Switch off the load now: running a cell flat damages it for good."),
    "spread_load": ("Often the first sign of a weak cell.", "A cell is weak: contact LivGuard."),
    "sudden_drop": ("", "This can be a short inside the cell. Stop charging if you can do it safely, and contact LivGuard."),
    "low_at_full": ("It may be losing charge by itself. Watch whether it grows.", "It is losing charge by itself: contact LivGuard."),
    "resistance": ("An early sign of a wearing cell, usually months ahead.", "The cell is wearing out: contact LivGuard."),
    "health": ("Normal ageing, but worth noting.", "This is the usual end of life: plan a replacement."),
}
HEALTH_OVER = {
    "hot": "temperature is back to normal",
    "heating_fast": "no longer heating up fast",
    "probe_gap": "temperatures are even again",
    "cell_high": "cell voltage is no longer too high",
    "cell_low": "cell voltage is no longer too low",
    "spread_load": "cells are close together again under load",
    "sudden_drop": "the cell is level with the others again. Still worth reporting to LivGuard",
    "low_at_full": "the cell is level with the others again",
    "resistance": "the cell's resistance is in line with the others again",
    "health": "health reading has recovered",
}
# A failing LFP cell gives off flammable gas, often before any flame.
HEALTH_ESCAPE = (
    "If you see swelling or smoke, hear hissing, or notice a sweet solvent smell: get everyone out, "
    "don't open the battery or switch anything near it, and call the fire service."
)
HEALTH_FIRE_RISK = ("hot", "heating_fast", "probe_gap", "cell_high", "sudden_drop")

PROTECTION_HINTS = {
    "Cell under-voltage": "A cell is too low: the battery is flat.",
    "Pack under-voltage": "The battery is flat.",
    "Cell deep discharge": "A cell was run very low.",
    "Cell over-voltage": "A cell went too high while charging.",
    "Pack over-voltage": "The battery voltage went too high while charging.",
    "Too cold to charge": "Charging is blocked until it warms up.",
    "Too hot to charge": "Charging is blocked until it cools down.",
    "Too cold to discharge": "Supplying power is blocked until it warms up.",
    "Too hot to discharge": "Supplying power is blocked until it cools down.",
    "Charge over-current": "The inverter is pushing too much charging current.",
    "Peak charge current": "The inverter is pushing too much charging current.",
    "Discharge over-current": "The house is drawing more current than the battery allows: cut heavy loads.",
    "Discharge over-current (level 2)": "The house is drawing far more current than the battery allows.",
    "Discharge over-current (level 3)": "The house is drawing far more current than the battery allows.",
    "Peak discharge current": "A load surge was too big for the battery.",
    "Short circuit": "Check the inverter and battery wiring.",
    "BMS over-temperature": "The battery's switching electronics are too hot.",
    "Thermal runaway": "Possible overheating cell: check the battery now.",
    "Cell imbalance": "The cells have drifted too far apart.",
    "Reserve charge reached": "The battery is down to its reserve.",
    "Power switch failure": "The battery's power switch has failed: contact LivGuard.",
    "Temperature sensor fault": "A temperature probe is not reading: contact LivGuard.",
    "Cell measurement chip fault": "The chip that measures the cells has a fault: contact LivGuard.",
    "Unauthorised charger": "The battery rejected the charger.",
}

TRIP_TEXT = {
    "under_voltage": ("Under-voltage", "A cell dropped too low: the battery was run flat."),
    "over_voltage": ("Over-voltage", "A cell went too high while charging."),
    "discharge_under_temp": ("Too cold to discharge", "The battery was too cold to supply power."),
    "discharge_over_temp": ("Too hot to discharge", "The battery got too hot while supplying power."),
    "charge_under_temp": ("Too cold to charge", "The battery was too cold to charge."),
    "charge_over_temp": ("Too hot to charge", "The battery got too hot while charging."),
    "charge_over_current": ("Charge over-current", "The inverter pushed more charging current than the battery allows."),
    "discharge_over_current": ("Discharge over-current", "The house drew more current than the battery allows."),
    "low_soc": ("Low charge cut-off", "The battery hit its cut-off level and stopped supplying power."),
    "short_circuit": ("Short circuit", "Check the inverter and battery wiring."),
    "bms_over_temp": ("BMS over-temperature", "The battery's switching electronics overheated."),
    "cell_imbalance": ("Cell imbalance", "The cells drifted too far apart."),
}


def parse_levels(text: str) -> list[int]:
    """'40, 30, 25' -> [40, 30, 25]; raises ValueError on anything odd."""
    levels = sorted({int(p) for p in text.replace(";", ",").split(",") if p.strip()}, reverse=True)
    if not levels or any(not 1 <= lvl <= 99 for lvl in levels):
        raise ValueError(text)
    return levels


class TelegramError(Exception):
    """Telegram refused the request; `reason` is a short code for the UI."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


async def telegram_call(
    hass: HomeAssistant, token: str, method: str, data: dict[str, Any] | None = None
) -> Any:
    """Call the Telegram Bot API. Never logs or raises with the token in it."""
    session = async_get_clientsession(hass)
    url = TELEGRAM_API.format(token=token, method=method)
    try:
        async with session.post(url, data=data or {}, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            try:
                body = await resp.json(content_type=None)
            except ValueError:
                body = {}
    except (aiohttp.ClientError, TimeoutError) as err:
        raise TelegramError("cannot_connect", type(err).__name__) from None
    if not isinstance(body, dict) or not body.get("ok"):
        code = body.get("error_code") if isinstance(body, dict) else None
        detail = str(body.get("description", "")) if isinstance(body, dict) else ""
        if code in (401, 404):
            raise TelegramError("invalid_token", detail)
        if code in (400, 403):
            raise TelegramError("invalid_chat", detail)
        raise TelegramError("cannot_connect", detail)
    return body.get("result")


def _iso(ts: float) -> str:
    return dt_util.utc_from_timestamp(ts).isoformat()


def _fmt_minutes(mins: int) -> str:
    return f"{mins // 60} h {mins % 60} min" if mins >= 60 else f"{mins} min"


def _fmt_duration(secs: float) -> str:
    mins = int(secs // 60)
    return "less than a minute" if mins < 1 else _fmt_minutes(mins)


class LivGuardAlerts:
    """Turns battery readings into Telegram messages."""

    def __init__(self, hass: HomeAssistant, entry_id: str, options: dict[str, Any]) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.alerts.{entry_id}")
        self._options: dict[str, Any] = {}
        self._levels: list[int] = []
        self._clock = time.time
        self._send_lock = asyncio.Lock()
        self._unsub_summary: CALLBACK_TYPE | None = None
        self._unsub_watchdog: CALLBACK_TYPE | None = None
        self._last_data: dict[str, Any] | None = None
        # Saved across restarts.
        self._outage: dict[str, Any] | None = None
        self._balancing: dict[str, Any] | None = None
        self._trips: dict[str, Any] | None = None
        self._last_warning_sent: float | None = None
        self._last_outage: dict[str, Any] | None = None
        self._last_data_at: float | None = None  # last fresh reading (wall clock)
        self._last_charge: str | None = None
        self._no_data_sent: float | None = None  # when the "no data" alert went out
        self._data_saved_at = 0.0
        self._health = HealthMonitor()
        # Only in memory.
        self._health_seen: str | None = None
        self._neg_since: float | None = None
        self._pos_since: float | None = None
        self._flags: dict[str, list[str]] = {}
        self._flags_since: dict[str, float] = {}
        self._warn_stable: set[str] | None = None
        self._warn_pending: tuple[frozenset[str], float] | None = None
        self._bal_on_since: float | None = None
        self._bal_off_since: float | None = None
        self._load_anchor: int | None = None
        self._load_still_since: float = 0.0
        self._load_pending_since: float | None = None
        self.set_options(options)

    # ---- set-up -------------------------------------------------------

    async def async_load(self) -> None:
        saved = await self._store.async_load() or {}
        self._outage = saved.get("outage")
        self._balancing = saved.get("balancing")
        self._trips = saved.get("trips")
        self._last_warning_sent = saved.get("last_warning_sent")
        self._last_outage = saved.get("last_outage")
        self._last_data_at = saved.get("last_data_at")
        self._last_charge = saved.get("last_charge")
        self._no_data_sent = saved.get("no_data_sent")
        self._health = HealthMonitor(saved.get("health"))
        if self._unsub_watchdog is None:
            self._unsub_watchdog = async_track_time_interval(
                self.hass, self._watchdog, timedelta(seconds=NO_DATA_CHECK)
            )

    @callback
    def set_options(self, options: dict[str, Any]) -> None:
        self._options = dict(options)
        try:
            self._levels = parse_levels(options.get(CONF_LEVELS, DEFAULT_LEVELS))
        except ValueError:
            self._levels = parse_levels(DEFAULT_LEVELS)
        if self._unsub_summary:
            self._unsub_summary()
            self._unsub_summary = None
        if self.enabled and self._on(ALERT_SUMMARY):
            hh, mm, *rest = (options.get(CONF_SUMMARY_TIME) or DEFAULT_SUMMARY_TIME).split(":")
            self._unsub_summary = async_track_time_change(
                self.hass, self._daily_summary, hour=int(hh), minute=int(mm), second=int(rest[0]) if rest else 0
            )

    async def async_unload(self) -> None:
        if self._unsub_summary:
            self._unsub_summary()
            self._unsub_summary = None
        if self._unsub_watchdog:
            self._unsub_watchdog()
            self._unsub_watchdog = None
        await self._store.async_save(self._state())

    @property
    def enabled(self) -> bool:
        return bool(
            self._options.get(CONF_ENABLED) and self._options.get(CONF_TOKEN) and self._options.get(CONF_CHAT)
        )

    # ---- for the Mains power and Last power cut entities ---------------

    @property
    def in_outage(self) -> bool:
        """A power cut is going on (discharging for 20 s, not yet back for 30 s)."""
        return self._outage is not None

    @property
    def outage_info(self) -> dict[str, Any] | None:
        if self._outage is None:
            return None
        return {
            "power_cut_started": _iso(self._outage["start"]),
            "energy_used_wh": round(self._outage["wh"]),
        }

    @property
    def last_outage(self) -> dict[str, Any] | None:
        return self._last_outage

    def _on(self, key: str) -> bool:
        return self.enabled and self._options.get(key, True)

    def _state(self) -> dict[str, Any]:
        return {
            "outage": self._outage,
            "balancing": self._balancing,
            "trips": self._trips,
            "last_warning_sent": self._last_warning_sent,
            "last_outage": self._last_outage,
            "last_data_at": self._last_data_at,
            "last_charge": self._last_charge,
            "no_data_sent": self._no_data_sent,
            "health": self._health.state(),
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._state, 1)

    # ---- sending ------------------------------------------------------

    def _send(self, key: str, text: str) -> None:
        if not self._on(key):
            return
        self.hass.async_create_background_task(
            self._async_send(text, self._clock()), f"{DOMAIN} telegram alert"
        )

    async def _async_send(self, text: str, due: float) -> None:
        # One message at a time, in order: a later alert waits while an earlier one
        # is being retried.
        async with self._send_lock:
            for attempt in range(len(SEND_RETRY_DELAYS) + 1):
                body = text
                if self._clock() - due >= 60:
                    when = dt_util.as_local(dt_util.utc_from_timestamp(due)).strftime("%H:%M")
                    body = f"{text}\n(From {when}, sent late: no internet then.)"
                try:
                    await telegram_call(
                        self.hass,
                        self._options[CONF_TOKEN],
                        "sendMessage",
                        {"chat_id": self._options[CONF_CHAT], "text": body},
                    )
                    return
                except TelegramError as err:
                    # A wrong token or chat won't fix itself: only retry connection trouble.
                    if err.reason != "cannot_connect" or attempt == len(SEND_RETRY_DELAYS):
                        _LOGGER.warning("Couldn't send the Telegram alert (%s): %s", err.reason, err)
                        return
                    delay = SEND_RETRY_DELAYS[attempt]
                    _LOGGER.info("Couldn't reach Telegram (%s), trying again in %s s", err, delay)
                    await asyncio.sleep(delay)

    # ---- no data from the battery ----------------------------------------

    @callback
    def _watchdog(self, _now: datetime | None = None) -> None:
        self.check_no_data()

    @callback
    def check_no_data(self) -> None:
        """Alert once when there has been no fresh reading for NO_DATA_AFTER.

        Runs on a timer, and on every failed set-up attempt (when the integration
        can't start because the battery is out of reach), so it works even when
        no readings arrive at all.
        """
        last = self._last_data_at
        if last is None or self._no_data_sent is not None:
            return
        now = self._clock()
        danger = self._health.danger if self._on(ALERT_HEALTH) else []
        if now - last < (NO_DATA_AFTER_DANGER if danger else NO_DATA_AFTER):
            return
        self._no_data_sent = now
        self._save()
        when = dt_util.as_local(dt_util.utc_from_timestamp(last)).strftime("%H:%M")
        charge = f", battery at {self._last_charge}" if self._last_charge else ""
        if danger:
            seen = self._health_seen or "The last readings were not normal"
            self._send(
                ALERT_HEALTH,
                f"🚨 Lost contact with the battery just after a danger sign (last reading at {when}{charge}).\n"
                f"Before that: {seen}.\nGo and check on it, from a distance first. {HEALTH_ESCAPE}",
            )
            return
        self._send(
            ALERT_NO_DATA,
            f"📵 No data from the inverter battery for {_fmt_minutes(int((now - last) // 60))} "
            f"(last reading at {when}{charge}). Home Assistant can't reach it over Bluetooth: "
            "check the ESP32 proxy has power and Wi-Fi, and that the LivMonitor app isn't connected.",
        )

    def _data_arrived(self, d: dict[str, Any], now: float) -> None:
        if self._no_data_sent is not None:
            gap = now - (self._last_data_at or now)
            self._no_data_sent = None
            self._send(
                ALERT_NO_DATA,
                f"📶 Battery data is back after {_fmt_minutes(max(int(gap // 60), 1))}. "
                f"Battery at {self._charge(d)}.",
            )
            self._data_saved_at = 0.0
        self._last_data_at = now
        if d.get("soc") is not None:
            self._last_charge = self._charge(d)
        if now - self._data_saved_at >= NO_DATA_SAVE_EVERY:
            self._data_saved_at = now
            self._save()

    # ---- readings -----------------------------------------------------

    @callback
    def process(self, data: dict[str, Any] | None, ok: bool) -> None:
        """Called for every coordinator update."""
        if not ok or not data or data.get("current") is None:
            # No fresh reading: restart the debounce timers, keep everything else.
            self._neg_since = self._pos_since = None
            self._bal_on_since = self._bal_off_since = None
            return
        if data is self._last_data:
            return  # the coordinator is repeating the last reading during a Bluetooth blip
        self._last_data = data
        now = self._clock()
        self._data_arrived(data, now)
        try:
            self._power(data, now)
            self._flag_changes(data, now)
            self._warnings(data, now)
            self._cell_balancing(data, now)
            self._first_trip_snapshot(data, now)
        except Exception:  # never let an alert bug break the sensors
            _LOGGER.exception("LivGuard alert check failed")
        try:
            for event in self._health.process(data, now):
                self._health_event(event, data)
        except Exception:
            _LOGGER.exception("LivGuard health check failed")

    # Battery health: early signs of a failing cell (health.py).
    def _health_event(self, e: Event, d: dict[str, Any]) -> None:
        self._save()
        if e.level == 0:
            self._send(ALERT_HEALTH, f"✅ Battery health: {HEALTH_OVER[e.rule]}.\n{self._vitals(d)}")
            return
        what = HEALTH_TEXT[e.rule].format(v=e.value, c=e.cell)
        self._health_seen = what
        urgent = e.level == URGENT
        head = ("🚨 STILL URGENT: " if e.repeat else "🚨 URGENT: ") if urgent else "🩺 Battery health: "
        lines = [f"{head}{what}.", HEALTH_ADVICE[e.rule][1 if urgent else 0]]
        if urgent and e.rule in HEALTH_FIRE_RISK:
            lines.append(HEALTH_ESCAPE)
        lines.append(self._vitals(d))
        self._send(ALERT_HEALTH, "\n".join(lines))

    def _charge(self, d: dict[str, Any]) -> str:
        if d.get("soc_precise") is not None:
            return f"{d['soc']}% ({d['soc_precise']:.2f}%)"
        return f"{d.get('soc')}%"

    def _backup(self, d: dict[str, Any]) -> int:
        return int(d.get("backup_time") or 0)

    def _watts(self, d: dict[str, Any]) -> int:
        # The Average load sensor's value, so alerts match the dashboard.
        if d.get("load_avg") is not None:
            return int(d["load_avg"])
        return round(abs(d.get("power") or 0))

    def _vitals(self, d: dict[str, Any]) -> str:
        return (
            f"Battery at {self._charge(d)}, {d['current']:.1f} A, {d.get('temp_max')} °C, "
            f"cells {d.get('cell_min')}–{d.get('cell_max')} V."
        )

    # Power cut, power restored, battery levels.
    def _power(self, d: dict[str, Any], now: float) -> None:
        discharging = d["current"] < -THRESHOLD_A
        if discharging:
            self._pos_since = None
            self._neg_since = self._neg_since or now
        else:
            self._neg_since = None
            self._pos_since = self._pos_since or now
        load_w = max(-(d.get("power") or 0.0), 0.0)

        if self._outage is None:
            if discharging and now - self._neg_since >= CUT_AFTER:
                start = self._neg_since
                self._outage = {
                    "start": start,
                    "wh": load_w * (now - start) / 3600,
                    "last": now,
                    "last_w": load_w,
                    "level": None,
                    "load_ref": self._watts(d),
                    "load_sent": now,
                }
                self._load_anchor, self._load_pending_since = None, None
                self._save()
                text = f"⚡ Power cut. Running on the inverter battery: {self._charge(d)} left, using {self._watts(d)} W."
                if (m := self._backup(d)) > 0:
                    text += f" About {_fmt_minutes(m)} of backup."
                self._send(ALERT_POWER_CUT, text)
            return

        outage = self._outage
        gap = now - outage["last"]
        if gap < MAX_GAP:
            outage["wh"] += (outage["last_w"] + load_w) / 2 * gap / 3600
        elif gap <= GAP_FILL_MAX:
            # No readings for a while (Home Assistant restarting, Bluetooth gone):
            # assume the load stayed where it was.
            outage["wh"] += outage["last_w"] * gap / 3600
        outage["last"], outage["last_w"] = now, load_w
        if now - outage.get("saved", 0) >= OUTAGE_SAVE_EVERY:
            # Home Assistant doesn't unload integrations when it stops, so keep the
            # saved copy fresh enough that a restart loses at most a minute.
            outage["saved"] = now
            self._save()

        if discharging:
            self._load_change(d, now)
            self._battery_level(d)
        elif now - self._pos_since >= RESTORE_AFTER:
            secs = max(self._pos_since - outage["start"], 1)
            wh = outage["wh"]
            self._outage = None
            self._last_outage = {
                "minutes": round(secs / 60),
                "started": _iso(outage["start"]),
                "ended": _iso(self._pos_since),
                "energy_used_wh": round(wh),
                "average_w": round(wh / (secs / 3600)),
            }
            self._save()
            self._send(
                ALERT_RESTORED,
                f"✅ Power restored. Outage lasted {_fmt_duration(secs)}. "
                f"Used {round(wh)} Wh, average {round(wh / (secs / 3600))} W. "
                f"Battery at {self._charge(d)}.",
            )

    def _load_change(self, d: dict[str, Any], now: float) -> None:
        """During a power cut: tell when the Average load has moved by the step (default 50 W).

        Waits until the average has settled (see LOAD_SETTLE), so the message gives
        the whole change from the last announced load.
        """
        avg = self._watts(d)
        outage = self._outage
        ref = outage.get("load_ref")
        if ref is None:
            outage["load_ref"] = avg
            return
        step = float(self._options.get(CONF_LOAD_STEP, DEFAULT_LOAD_STEP))
        # Has the average stopped moving?
        if self._load_anchor is None or abs(avg - self._load_anchor) > LOAD_SETTLE_BAND:
            self._load_anchor, self._load_still_since = avg, now
        if abs(avg - ref) < step:
            self._load_pending_since = None  # no change, or a short spike that is over
            return
        self._load_pending_since = self._load_pending_since or now
        settled = now - self._load_still_since >= LOAD_SETTLE
        waited_long = now - self._load_pending_since >= LOAD_SETTLE_MAX
        if not (settled or waited_long) or now - outage.get("load_sent", 0) < LOAD_MIN_GAP:
            return
        self._load_pending_since = None
        outage["load_ref"], outage["load_sent"] = avg, now
        self._save()
        diff = round(avg - ref)
        text = (
            f"🔌 Load {'up' if diff > 0 else 'down'} {diff:+d} W: now {round(avg)} W (was {round(ref)} W). "
            f"Battery at {self._charge(d)}."
        )
        if (m := self._backup(d)) > 0:
            text += f" About {_fmt_minutes(m)} of backup left at this load."
        self._send(ALERT_LOAD, text)

    def _battery_level(self, d: dict[str, Any]) -> None:
        charge = d.get("soc")
        if charge is None:
            return
        reached = [lvl for lvl in self._levels if charge <= lvl]
        if not reached:
            return
        level = min(reached)
        last = self._outage["level"]
        if last is not None and level >= last:
            return
        self._outage["level"] = level
        self._save()
        m = self._backup(d)
        left = f" About {_fmt_minutes(m)} of backup left." if m > 0 else ""
        pct, w = self._charge(d), self._watts(d)
        if level >= 25:
            text = f"🔋 Inverter battery at {pct}, using {w} W.{left}"
        elif level >= 20:
            text = f"🪫 Inverter battery low: {pct}, using {w} W.{left} Switch off heavy loads to stretch the backup."
        else:
            text = (
                f"🚨 Inverter battery critical: {pct}, using {w} W.{left} "
                "The inverter will shut down soon: switch off everything non-essential."
            )
        self._send(ALERT_LEVELS, text)

    # Protections and faults: as soon as they switch on, and when they clear.
    def _flag_changes(self, d: dict[str, Any], now: float) -> None:
        for kind, names, label in (
            ("protections", PROTECTION_NAMES, "protection"),
            ("faults", FAULT_NAMES, "fault"),
        ):
            current = d.get(kind)
            if current is None:
                continue
            before = self._flags.get(kind)
            self._flags[kind] = list(current)
            if before is None:  # first reading: nothing to compare with
                self._flags_since[kind] = now
                continue
            started = [names.get(k, k) for k in current if k not in before]
            cleared = [names.get(k, k) for k in before if k not in current]
            if not started and not cleared:
                continue
            since = self._flags_since.get(kind, now)
            self._flags_since[kind] = now
            if started:
                head = "🛑 Battery fault: " if label == "fault" else "🚨 Battery protection on: "
                hints = "".join(f" {PROTECTION_HINTS[s]}" for s in started if s in PROTECTION_HINTS)
                onoff = lambda v: "on" if v else "off"  # noqa: E731
                self._send(
                    ALERT_PROTECTIONS,
                    f"{head}{', '.join(started)}.{hints} "
                    f"Battery switches: output {onoff(d.get('discharge_switch'))}, "
                    f"charging {onoff(d.get('charge_switch'))}.\n{self._vitals(d)}",
                )
            if cleared:
                secs = int(now - since)
                after = f" (after {secs} s)" if secs < 60 else f" (after {secs // 60} min)"
                self._send(
                    ALERT_PROTECTIONS,
                    f"✅ Battery {label} cleared: {', '.join(cleared)}{after if not current else ''}. "
                    f"Battery at {self._charge(d)}.",
                )

    # Warnings: once they've lasted a minute, at most one message per 30 minutes.
    def _warnings(self, d: dict[str, Any], now: float) -> None:
        current = d.get("warnings")
        if current is None:
            return
        active = frozenset(current)
        if self._warn_stable is None:
            self._warn_stable = set(active)
            return
        if self._warn_pending is None or self._warn_pending[0] != active:
            self._warn_pending = (active, now)
        pending, since = self._warn_pending
        if pending == self._warn_stable or now - since < WARNING_HOLD:
            return
        new = pending - self._warn_stable
        self._warn_stable = set(pending)
        if not new or (self._last_warning_sent is not None and now - self._last_warning_sent < WARNING_GAP):
            return
        self._last_warning_sent = now
        self._save()
        names = ", ".join(WARNING_NAMES.get(k, k) for k in current)
        self._send(ALERT_WARNINGS, f"⚠️ Battery warning: {names}.\n{self._vitals(d)}")

    # Cell balancing runs.
    def _cell_balancing(self, d: dict[str, Any], now: float) -> None:
        on = d.get("balancing")
        if on is None:
            return
        if on:
            self._bal_off_since = None
            self._bal_on_since = self._bal_on_since or now
            if self._balancing is not None:
                cells = set(self._balancing["cells"]) | set(d.get("balancing_cells") or [])
                self._balancing["cells"] = sorted(cells)
            elif now - self._bal_on_since >= BALANCE_START:
                self._balancing = {
                    "start": self._bal_on_since,
                    "spread": d.get("cell_spread"),
                    "cells": list(d.get("balancing_cells") or []),
                }
                self._save()
                self._send(ALERT_BALANCING, self._balancing_text(d, start=True))
            return
        self._bal_on_since = None
        self._bal_off_since = self._bal_off_since or now
        if self._balancing is not None and now - self._bal_off_since >= BALANCE_END:
            run, self._balancing = self._balancing, None
            self._save()
            self._send(ALERT_BALANCING, self._balancing_text(d, start=False, run=run, end=self._bal_off_since))

    def _balancing_text(
        self, d: dict[str, Any], start: bool, run: dict[str, Any] | None = None, end: float | None = None
    ) -> str:
        volts = [d.get(f"cell_{i}") or 0.0 for i in range(1, 9)]
        hi, lo = max(volts), min(volts)
        gap = round((hi - lo) * 1000)
        state = str(d.get("state") or "")
        balancing = d.get("balancing_cells") or []
        lines: list[str] = []
        if start:
            lines.append("⚖️ Battery is balancing its cells")
            lines.append(
                "It is full and is evening out its 8 cells. This is normal."
                if state == "fully_charged"
                else "It is evening out its 8 cells while charging. This is normal."
            )
            if balancing:
                lines.append(f"Balancing now: cell{'s' if len(balancing) != 1 else ''} {', '.join(map(str, balancing))}")
        else:
            assert run is not None and end is not None
            mins = max(round((end - run["start"]) / 60), 1)
            lines.append(f"✅ Cell balancing finished (ran {mins} min)")
            lines.append(f"Gap between highest and lowest cell: {run.get('spread')} → {gap} mV")
            if run.get("cells"):
                lines.append(f"Cells balanced: {', '.join(map(str, run['cells']))}")
        lines.append("")
        lines.append("Cell voltages:")
        for i, v in enumerate(volts, 1):
            mark = "  ⬆ highest" if v == hi else ("  ⬇ lowest" if v == lo else "")
            if start and i in balancing:
                mark += "  ⚖️ balancing"
            lines.append(f"Cell {i}:  {v:.3f} V{mark}")
        if start:
            note = " (a big gap is normal when full)" if state == "fully_charged" else ""
            lines.append(f"Gap between highest and lowest: {gap} mV{note}")
        lines.append("")
        lines.append(
            f"🔋 {self._charge(d)} · {state.replace('_', ' ').capitalize()} · "
            f"{d['current']:.1f} A · {d.get('temp_max')} °C"
        )
        return "\n".join(lines)

    # Daily protection-trip summary.
    def _trip_counts(self, d: dict[str, Any] | None) -> dict[str, int] | None:
        if not d:
            return None
        counts = {n: d.get(f"trips_{n}") for n in TRIP_COUNTERS}
        if any(v is None for v in counts.values()):
            return None
        return counts  # type: ignore[return-value]

    def _first_trip_snapshot(self, d: dict[str, Any], now: float) -> None:
        if self._trips is None and (counts := self._trip_counts(d)) is not None:
            self._trips = {"taken": now, "counts": counts}
            self._save()

    @callback
    def _daily_summary(self, _now: datetime) -> None:
        d = self._last_data
        counts = self._trip_counts(d)
        if counts is None or d is None:
            return
        before = (self._trips or {}).get("counts") or {}
        taken = (self._trips or {}).get("taken")
        lines = []
        for key, n in counts.items():
            if key in before and n > before[key]:
                name, why = TRIP_TEXT[key]
                lines.append(f"• {name} ×{n - before[key]} (total {n}): {why}")
        if lines:
            since = (
                dt_util.as_local(dt_util.utc_from_timestamp(taken)).strftime("%a %H:%M")
                if taken
                else "the last summary"
            )
            self._send(
                ALERT_SUMMARY,
                f"🛡️ Battery protection trips since {since}:\n"
                + "\n".join(lines)
                + f"\nBattery now at {self._charge(d)}, health {d.get('soh')}%.",
            )
        self._trips = {"taken": self._clock(), "counts": counts}
        self._save()
