"""LivGuard lithium battery BLE protocol (as used by the LivMonitor 360 app).

Frames: 0x23 cmd page 0x00 len data[len] checksum 0x7E
  checksum = -(sum of bytes from cmd up to the last data byte) & 0xFF
  cmd 0x01 = request, 0x02 = reply.
  page 0x00 = live status, 0x06 = serials/counters, 0x0B = charge/backup time.

Login: after notifications are enabled the battery sends b"LM$" + digit
bytes + b"#"; the client answers with b"LM$" + 6 ASCII digits + b"#".
"""

from __future__ import annotations

import struct
from typing import Any

SERVICE_UUID = "18424398-7cbc-11e9-8f9e-2a86e4085a59"
WRITE_UUID = "2d86686a-53dc-25b3-0c4a-f0e10c8dee20"
NOTIFY_UUID = "15005991-b131-3396-014c-664c9867b917"

PAGE_STATUS = 0x00
PAGE_WARRANTY = 0x06
PAGE_TIMES = 0x0B

# Page 0x06 (the app's "warranty" data): how many times each protection has
# tripped, as u32 counts at data offset 40 onwards, in this order.
TRIP_COUNTERS = (
    "under_voltage",
    "over_voltage",
    "discharge_under_temp",
    "discharge_over_temp",
    "charge_under_temp",
    "charge_over_temp",
    "charge_over_current",
    "discharge_over_current",
    "low_soc",
    "short_circuit",
    "bms_over_temp",
    "cell_imbalance",
)

# Live flags in the status reply (page 0): (data byte, bit) -> key.
# Mapped from the LivMonitor app's own parser (CommandData.getStatus).
PROTECTIONS = {
    "cell_under_voltage": (62, 0),
    "cell_over_voltage": (62, 1),
    "pack_under_voltage": (62, 2),
    "pack_over_voltage": (62, 3),
    "charge_under_temp": (62, 4),
    "charge_over_temp": (62, 5),
    "discharge_under_temp": (62, 6),
    "discharge_over_temp": (62, 7),
    "cell_imbalance": (63, 0),
    "charge_over_current": (63, 2),
    "discharge_over_current": (63, 3),
    "bms_over_temp": (63, 6),
    "reserve_charge": (63, 7),
    "peak_charge_current": (68, 5),
    "peak_discharge_current": (68, 6),
    "short_circuit": (68, 7),
    "latch": (77, 0),
    "thermal_runaway": (77, 1),
    "discharge_over_current_2": (77, 6),
    "discharge_over_current_3": (77, 7),
    "deep_discharge": (83, 4),
    "over_current_latch": (83, 5),
}
WARNINGS = {
    "low_charge": (63, 1),
    "cell_under_voltage": (63, 4),
    "cell_over_voltage": (63, 5),
    "pack_under_voltage": (64, 2),
    "pack_over_voltage": (64, 3),
    "charge_under_temp": (64, 4),
    "charge_over_temp": (64, 5),
    "discharge_under_temp": (64, 6),
    "discharge_over_temp": (64, 7),
}
FAULTS = {
    "switch_failure": (64, 0),
    "temp_sensor": (64, 1),
    "measurement_chip": (77, 2),
    "unauthorised_charging": (83, 7),
}
STATUS_BITS = {
    "precharge_switch": (68, 0),
    "charge_switch": (68, 1),
    "discharge_switch": (68, 2),
    "reserve_mode": (68, 3),
    "balancing_enabled": (83, 0),
    "immobilised_charge": (83, 1),
    "immobilised_discharge": (83, 2),
    "buzzer": (83, 3),
}

STATES = {
    0x01: "idle",
    0x02: "charging",
    0x03: "fully_charged",
    0x04: "discharging",
    0x05: "reserve",
    0x06: "fully_discharged",
    0x07: "sleep",
    0x08: "immobilised",
    0x09: "regen",
    0x20: "battery_fault",
    0x40: "hardware_fault",
}


def _java_int(value: int) -> int:
    """Wrap to a signed 32-bit int, like Java arithmetic."""
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value & 0x80000000 else value


def is_challenge(data: bytes) -> bool:
    return len(data) >= 9 and data[:3] == b"LM$" and data[-1:] == b"#"


def auth_reply(challenge: bytes) -> bytes:
    """Login code for a challenge (same maths as the app's getAuthKey)."""
    digits = "".join(str(b) for b in challenge[3:-1])
    n = _java_int(int(digits))
    d2, d3, d4 = int(digits[2]), int(digits[3]), int(digits[4])
    value = _java_int(d2 ^ _java_int(d3 * _java_int(d4 + (n >> 2))))
    text = str(value)
    text = text[-6:] if len(text) > 6 else text.rjust(6, "0")
    return f"LM${text}#".encode()


def poll(page: int) -> bytes:
    return bytes(
        [0x23, 0x01, page, 0x00, 0x06, 0, 0, 0, 0, 0, 0, (-(0x07 + page)) & 0xFF, 0x7E]
    )


class FrameAssembler:
    """Joins notification chunks into whole, checksum-valid frames."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def reset(self) -> None:
        self._buf.clear()

    def feed(self, chunk: bytes) -> bytes | None:
        if chunk[:1] == b"\x23":
            self._buf.clear()
        elif not self._buf:
            return None
        self._buf += chunk
        if len(self._buf) < 5:
            return None
        need = self._buf[4] + 7
        if len(self._buf) < need:
            return None
        frame = bytes(self._buf[:need])
        self._buf.clear()
        if frame[-1] != 0x7E or (-sum(frame[1:-2])) & 0xFF != frame[-2]:
            return None
        return frame


def parse_status(frame: bytes) -> dict[str, Any] | None:
    if len(frame) < 5 or frame[1] != 0x02 or frame[2] != PAGE_STATUS or frame[4] < 93:
        return None
    d = frame[5:]
    u16 = lambda o: struct.unpack_from(">H", d, o)[0]  # noqa: E731
    u32 = lambda o: struct.unpack_from(">I", d, o)[0]  # noqa: E731
    soc_raw = d[54]
    voltage = u16(44) / 1000
    current = struct.unpack_from(">i", d, 40)[0] / 1000
    data: dict[str, Any] = {
        "voltage": voltage,
        "current": current,
        "power": round(voltage * current, 1),
        "soc": (((soc_raw - 5) * 1000) // 95 + 2) // 10 if soc_raw > 5 else 0,
        "soc_raw": soc_raw,
        "remaining_capacity": u32(55) / 1000,
        "soh": d[59],
        "cycles": u16(46),
        "temp_max": struct.unpack_from(">b", d, 48)[0],
        "temp_min": struct.unpack_from(">b", d, 49)[0],
        "bms_temp": struct.unpack_from(">b", d, 60)[0],
        "cell_max": u16(32) / 1000,
        "cell_min": u16(34) / 1000,
        "cell_avg": u16(36) / 1000,
        "cell_max_id": d[38],
        "cell_min_id": d[39],
        "cell_spread": u16(52),
        "state": STATES.get(d[61], "unknown"),
        "lifetime_charged": u32(85) / 1000,
        "lifetime_discharged": u32(89) / 1000,
    }
    for i in range(8):
        data[f"cell_{i + 1}"] = u16(2 * i) / 10000
    if frame[4] >= 150:
        bit = lambda pos: bool(d[pos[0]] >> pos[1] & 1)  # noqa: E731
        for group, table in (("protection", PROTECTIONS), ("warning", WARNINGS), ("fault", FAULTS)):
            for key, pos in table.items():
                data[f"{group}_{key}"] = bit(pos)
            data[f"{group}s"] = [k for k, pos in table.items() if bit(pos)]
        for key, pos in STATUS_BITS.items():
            data[key] = bit(pos)
        mask = u16(66)
        data["balancing_cells"] = [i + 1 for i in range(16) if mask >> i & 1]
        data["balancing"] = mask != 0
        data["soc_precise"] = u16(105) / 100
        # Eatron (third-party SoC/SoH algorithm) fields: raw numbers, units not yet known.
        data["eatron_raw"] = {
            "battery_soc": u16(143),
            "soc_for_cell": u16(139),
            "min_cell_soc": u16(127),
            "max_cell_soc": u16(131),
            "soh_for_cell": d[141],
            "min_cell_soh": d[129],
            "max_cell_soh": d[133],
            "cell_soh_capacity_est": u16(145),
            "resistance_rise_signal": d[134],
            "soc_id": d[148],
            "soh_id": d[149],
            "debug1": d[130],
            "algorithm_version": d[142],
        }
        data["pcb_temp"] = struct.unpack_from(">b", d, 80)[0]
        data["afe_temp"] = struct.unpack_from(">b", d, 81)[0]
    return data


def parse_times(frame: bytes) -> dict[str, Any] | None:
    if len(frame) < 9 or frame[1] != 0x02 or frame[2] != PAGE_TIMES or frame[4] < 4:
        return None
    charge, backup = struct.unpack_from(">HH", frame, 5)
    return {"time_to_full": charge, "backup_time": backup}


def _ascii(raw: bytes) -> str | None:
    text = raw.split(b"\x00")[0].decode("ascii", "replace").strip()
    return text or None


def parse_warranty(frame: bytes) -> dict[str, Any] | None:
    """Serials, protection-trip counters, lifetime totals and versions (page 0x06)."""
    if len(frame) < 5 or frame[1] != 0x02 or frame[2] != PAGE_WARRANTY or frame[4] < 120:
        return None
    d = frame[5:]
    u32 = lambda o: struct.unpack_from(">I", d, o)[0]  # noqa: E731
    data: dict[str, Any] = {
        "bms_serial": _ascii(d[0:15]),
        "battery_serial": _ascii(d[15:30]),
        # Lifetime totals as the battery itself counts them (Wh, mAh, h + s).
        "lifetime_energy_charged": u32(88) / 1000,
        "lifetime_energy_discharged": u32(92) / 1000,
        "charging_hours": round(u32(104) + u32(112) / 3600, 2),
        "discharging_hours": round(u32(108) + u32(116) / 3600, 2),
    }
    for i, name in enumerate(TRIP_COUNTERS):
        data[f"trips_{name}"] = u32(40 + 4 * i)
    data["trips_total"] = sum(data[f"trips_{n}"] for n in TRIP_COUNTERS)
    if len(d) >= 187:
        data["config_version"] = _ascii(d[176:179])
        data["hardware_version"] = _ascii(d[179:182])
        data["firmware_version"] = _ascii(d[182:187])
    return data
