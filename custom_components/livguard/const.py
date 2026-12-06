"""Constants for the LivGuard battery integration."""

from datetime import timedelta

DOMAIN = "livguard"
NAME_PREFIX = "MU"
UPDATE_INTERVAL = timedelta(seconds=8)

# Backup time estimate (Configure -> Backup time estimate).
CONF_RESERVE = "backup_reserve"  # % of charge kept back, not counted as backup
CONF_LOSSES = "backup_losses"  # % taken off for inverter losses
DEFAULT_RESERVE = 20
DEFAULT_LOSSES = 15
NOMINAL_CELL_V = 3.2  # LFP
CONF_HISTORY_DAYS = "history_days"  # detailed history to keep for this battery
DEFAULT_HISTORY_DAYS = 60
LOAD_AVERAGE_SECONDS = 60  # one load figure for everything: the average over the last minute

# Human names for the battery's live flags (see protocol.PROTECTIONS etc.).
PROTECTION_NAMES = {
    "cell_under_voltage": "Cell under-voltage",
    "cell_over_voltage": "Cell over-voltage",
    "pack_under_voltage": "Pack under-voltage",
    "pack_over_voltage": "Pack over-voltage",
    "charge_under_temp": "Too cold to charge",
    "charge_over_temp": "Too hot to charge",
    "discharge_under_temp": "Too cold to discharge",
    "discharge_over_temp": "Too hot to discharge",
    "cell_imbalance": "Cell imbalance",
    "charge_over_current": "Charge over-current",
    "discharge_over_current": "Discharge over-current",
    "bms_over_temp": "BMS over-temperature",
    "reserve_charge": "Reserve charge reached",
    "peak_charge_current": "Peak charge current",
    "peak_discharge_current": "Peak discharge current",
    "short_circuit": "Short circuit",
    "latch": "Latched protection",
    "thermal_runaway": "Thermal runaway",
    "discharge_over_current_2": "Discharge over-current (level 2)",
    "discharge_over_current_3": "Discharge over-current (level 3)",
    "deep_discharge": "Cell deep discharge",
    "over_current_latch": "Over-current latch",
}
WARNING_NAMES = {
    "low_charge": "Low charge",
    "cell_under_voltage": "Cell voltage low",
    "cell_over_voltage": "Cell voltage high",
    "pack_under_voltage": "Pack voltage low",
    "pack_over_voltage": "Pack voltage high",
    "charge_under_temp": "Cold for charging",
    "charge_over_temp": "Hot for charging",
    "discharge_under_temp": "Cold for discharging",
    "discharge_over_temp": "Hot for discharging",
}
FAULT_NAMES = {
    "switch_failure": "Power switch failure",
    "temp_sensor": "Temperature sensor fault",
    "measurement_chip": "Cell measurement chip fault",
    "unauthorised_charging": "Unauthorised charger",
}
