"""Sensors for the LivGuard battery."""

from __future__ import annotations

import time
from dataclasses import dataclass

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import LivGuardConfigEntry
from .coordinator import LivGuardCoordinator
from .const import FAULT_NAMES, PROTECTION_NAMES, WARNING_NAMES
from .protocol import STATES, TRIP_COUNTERS

V, A, W = UnitOfElectricPotential.VOLT, UnitOfElectricCurrent.AMPERE, UnitOfPower.WATT
MEAS = SensorStateClass.MEASUREMENT
DIAG = EntityCategory.DIAGNOSTIC


def _volt(key: str, name: str, precision: int = 3, **kw) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key, name=name, native_unit_of_measurement=V, device_class=SensorDeviceClass.VOLTAGE,
        state_class=MEAS, suggested_display_precision=precision, **kw,
    )


def _temp(key: str, name: str, **kw) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key, name=name, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE, state_class=MEAS, **kw,
    )


def _minutes(key: str, name: str) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key, name=name, native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION, state_class=MEAS,
    )


# Names for the protection-trip counters (page 0x06), in TRIP_COUNTERS order.
TRIP_NAMES = {
    "under_voltage": "Under-voltage trips",
    "over_voltage": "Over-voltage trips",
    "discharge_under_temp": "Too cold to discharge trips",
    "discharge_over_temp": "Too hot to discharge trips",
    "charge_under_temp": "Too cold to charge trips",
    "charge_over_temp": "Too hot to charge trips",
    "charge_over_current": "Charge over-current trips",
    "discharge_over_current": "Discharge over-current trips",
    "low_soc": "Low charge cut-offs",
    "short_circuit": "Short-circuit trips",
    "bms_over_temp": "BMS over-temperature trips",
    "cell_imbalance": "Cell imbalance trips",
}


def _trips(key: str, name: str) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key, name=name, state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:shield-alert-outline", entity_category=DIAG,
    )


def _hours(key: str, name: str) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key, name=name, native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION, state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1, entity_category=DIAG,
    )


def _lifetime_kwh(key: str, name: str) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key, name=name, native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY, state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1, entity_category=DIAG,
    )


SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="soc", name="Charge", native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY, state_class=MEAS,
    ),
    _volt("voltage", "Voltage", 2),
    SensorEntityDescription(
        key="current", name="Current", native_unit_of_measurement=A,
        device_class=SensorDeviceClass.CURRENT, state_class=MEAS, suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="power", name="Power", native_unit_of_measurement=W,
        device_class=SensorDeviceClass.POWER, state_class=MEAS, suggested_display_precision=0,
    ),
    SensorEntityDescription(
        # Load on the battery during a power cut, averaged over the last minute. The
        # backup time and every Telegram alert use this same figure.
        key="load_avg", name="Average load", native_unit_of_measurement=W,
        device_class=SensorDeviceClass.POWER, state_class=MEAS, suggested_display_precision=0,
        icon="mdi:home-lightning-bolt-outline",
    ),
    SensorEntityDescription(
        key="state", name="State", device_class=SensorDeviceClass.ENUM,
        options=[*STATES.values(), "unknown"], icon="mdi:battery-sync",
    ),
    _minutes("time_to_full", "Time to full"),
    _minutes("backup_time", "Backup time left"),
    SensorEntityDescription(
        key="backup_time_bms", name="Backup time left (battery's own)",
        native_unit_of_measurement=UnitOfTime.MINUTES, device_class=SensorDeviceClass.DURATION,
        state_class=MEAS, entity_category=DIAG,
    ),
    SensorEntityDescription(
        key="remaining_capacity", name="Remaining capacity", native_unit_of_measurement="Ah",
        state_class=MEAS, suggested_display_precision=1, icon="mdi:battery-50",
    ),
    SensorEntityDescription(
        key="soh", name="Health", native_unit_of_measurement=PERCENTAGE, state_class=MEAS,
        icon="mdi:heart-pulse",
    ),
    SensorEntityDescription(
        key="cycles", name="Cycles", state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:battery-sync",
    ),
    _temp("temp_max", "Temperature max"),
    _temp("temp_min", "Temperature min"),
    _temp("bms_temp", "BMS temperature", entity_category=DIAG),
    _temp("pcb_temp", "Board temperature", entity_category=DIAG),
    _temp("afe_temp", "Measurement chip temperature", entity_category=DIAG),
    SensorEntityDescription(
        key="soc_precise", name="Charge (precise)", native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY, state_class=MEAS, suggested_display_precision=2,
    ),
    _volt("cell_max", "Cell voltage max"),
    _volt("cell_min", "Cell voltage min"),
    _volt("cell_avg", "Cell voltage average"),
    SensorEntityDescription(
        key="cell_spread", name="Cell voltage spread", native_unit_of_measurement="mV",
        state_class=MEAS, icon="mdi:arrow-expand-vertical",
    ),
    *(_volt(f"cell_{i}", f"Cell {i}") for i in range(1, 9)),
    SensorEntityDescription(
        key="soc_raw", name="Charge (BMS raw)", native_unit_of_measurement=PERCENTAGE,
        state_class=MEAS, entity_category=DIAG,
    ),
    SensorEntityDescription(
        key="lifetime_charged", name="Lifetime charged", native_unit_of_measurement="Ah",
        state_class=SensorStateClass.TOTAL_INCREASING, suggested_display_precision=1,
        entity_category=DIAG,
    ),
    SensorEntityDescription(
        key="lifetime_discharged", name="Lifetime discharged", native_unit_of_measurement="Ah",
        state_class=SensorStateClass.TOTAL_INCREASING, suggested_display_precision=1,
        entity_category=DIAG,
    ),
    _lifetime_kwh("lifetime_energy_charged", "Lifetime energy charged"),
    _lifetime_kwh("lifetime_energy_discharged", "Lifetime energy discharged"),
    _hours("charging_hours", "Hours charging"),
    _hours("discharging_hours", "Hours on backup"),
    _trips("trips_total", "Protection trips"),
    *(_trips(f"trips_{n}", TRIP_NAMES[n]) for n in TRIP_COUNTERS),
    SensorEntityDescription(
        key="firmware_version", name="Firmware", icon="mdi:chip", entity_category=DIAG,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LivGuardConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [LivGuardSensor(coordinator, d) for d in SENSORS]
    entities += [
        LivGuardActiveSensor(coordinator, "protections", "Active protections", PROTECTION_NAMES, "mdi:shield-alert"),
        LivGuardActiveSensor(coordinator, "warnings", "Active warnings", WARNING_NAMES, "mdi:alert"),
        LivGuardActiveSensor(coordinator, "faults", "Active faults", FAULT_NAMES, "mdi:alert-octagon"),
        LivGuardEnergySensor(coordinator, "energy_charged", "Energy charged", 1),
        LivGuardEnergySensor(coordinator, "energy_discharged", "Energy discharged", -1),
        LivGuardLastPowerCutSensor(coordinator),
    ]
    async_add_entities(entities)


class _Base(CoordinatorEntity[LivGuardCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: LivGuardCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_{key}"
        data = coordinator.data or {}
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name="LivGuard Battery",
            manufacturer="LivGuard",
            model="Lithium inverter battery",
            serial_number=data.get("battery_serial"),
            sw_version=data.get("firmware_version"),
            hw_version=data.get("hardware_version"),
        )


class LivGuardSensor(_Base):
    def __init__(self, coordinator: LivGuardCoordinator, description: SensorEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get(self.entity_description.key)

    @property
    def extra_state_attributes(self):
        # The charge as the app shows it, with the battery's own precise figure: "48% (51.24%)".
        data = self.coordinator.data or {}
        key = self.entity_description.key
        if key == "soc_raw" and data.get("eatron_raw"):
            # Raw Eatron algorithm values, unscaled (meaning still being worked out).
            return {f"eatron_{k}": v for k, v in data["eatron_raw"].items()}
        if key in ("time_to_full", "backup_time", "backup_time_bms"):
            # "45 min" under an hour, "19 h 21 min" from an hour up.
            mins = data.get(key)
            if mins is None:
                return None
            mins = int(mins)
            return {"display": f"{mins // 60} h {mins % 60} min" if mins >= 60 else f"{mins} min"}
        if key != "soc" or data.get("soc_precise") is None:
            return None
        return {"display": f"{data['soc']}% ({data['soc_precise']:.2f}%)"}


class LivGuardActiveSensor(_Base):
    """Comma-separated names of the flags that are on right now, or "None"."""

    _attr_entity_category = DIAG

    def __init__(self, coordinator, key: str, name: str, names: dict[str, str], icon: str) -> None:
        super().__init__(coordinator, f"active_{key}")
        self._key, self._names = key, names
        self._attr_name = name
        self._attr_icon = icon

    @property
    def native_value(self):
        active = (self.coordinator.data or {}).get(self._key)
        if active is None:
            return None
        return ", ".join(self._names[k] for k in active) or "None"


class LivGuardEnergySensor(_Base, RestoreSensor):
    """kWh into (+1) or out of (-1) the battery, for the Energy dashboard."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 3

    def __init__(self, coordinator: LivGuardCoordinator, key: str, name: str, sign: int) -> None:
        super().__init__(coordinator, key)
        self._attr_name = name
        self._sign = sign
        self._attr_native_value = 0.0
        self._last: tuple[float, float] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is not None and last.native_value is not None:
            self._attr_native_value = float(last.native_value)

    @callback
    def _handle_coordinator_update(self) -> None:
        data = self.coordinator.data
        now = time.monotonic()
        if self.coordinator.last_update_success and data and "power" in data:
            power = max(self._sign * data["power"], 0.0)
            if self._last is not None:
                then, last_power = self._last
                elapsed = now - then
                if elapsed < 120:  # skip gaps from lost connections
                    self._attr_native_value += (last_power + power) / 2 * elapsed / 3_600_000
            self._last = (now, power)
        else:
            self._last = None
        super()._handle_coordinator_update()


class LivGuardLastPowerCutSensor(_Base):
    """Length of the last finished power cut, with when, Wh used and average W."""

    _attr_name = "Last power cut"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_icon = "mdi:transmission-tower-off"

    def __init__(self, coordinator: LivGuardCoordinator) -> None:
        super().__init__(coordinator, "last_power_cut")

    def _last(self) -> dict | None:
        alerts = self.coordinator.alerts
        return alerts.last_outage if alerts is not None else None

    @property
    def native_value(self):
        last = self._last()
        return last["minutes"] if last else None

    @property
    def extra_state_attributes(self):
        last = self._last()
        return {k: v for k, v in last.items() if k != "minutes"} if last else None
