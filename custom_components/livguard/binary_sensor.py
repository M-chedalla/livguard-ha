"""On/off sensors for the LivGuard battery.

"Charging" and "Power cut" sit on the same device as the Charge sensor, so
HomeKit Bridge links the battery level and charging state to them on its own:
in Apple Home, "Power cut" shows as a contact sensor (open = no mains) with the
battery %, charging status and low-battery warning.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import LivGuardConfigEntry
from .const import FAULT_NAMES, PROTECTION_NAMES, WARNING_NAMES
from .coordinator import LivGuardCoordinator

# Same threshold as the power-cut alerts: current below -0.5 A = discharging.
THRESHOLD_A = 0.5


@dataclass(frozen=True, kw_only=True)
class LivGuardBinaryDescription(BinarySensorEntityDescription):
    is_on: Callable[[dict[str, Any]], bool]
    attrs: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    needs: str = "current"


def _flag(group: str, key: str, name: str) -> LivGuardBinaryDescription:
    k = f"{group}_{key}"
    return LivGuardBinaryDescription(
        key=k, name=f"{group.capitalize()}: {name}", device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC, is_on=lambda d: d[k], needs=k,
    )


def _balancing_attrs(d: dict[str, Any]) -> dict[str, Any]:
    cells = d.get("balancing_cells", [])
    return {
        "cells": cells,
        "cell_voltages": {c: d.get(f"cell_{c}") for c in cells},
        "spread_mv": d.get("cell_spread"),
        "enabled": d.get("balancing_enabled"),
    }


BINARY_SENSORS = (
    LivGuardBinaryDescription(
        key="charging",
        name="Charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        is_on=lambda d: d["current"] > THRESHOLD_A,
    ),
    LivGuardBinaryDescription(
        key="power_cut",
        name="Power cut",
        # "opening" makes HomeKit show it as a contact sensor: open during a power cut.
        device_class=BinarySensorDeviceClass.OPENING,
        icon="mdi:transmission-tower-off",
        is_on=lambda d: d["current"] < -THRESHOLD_A,
    ),
    LivGuardBinaryDescription(
        key="cell_balancing", name="Cell balancing", device_class=BinarySensorDeviceClass.RUNNING,
        icon="mdi:scale-balance", is_on=lambda d: d["balancing"], attrs=_balancing_attrs,
        needs="balancing",
    ),
    LivGuardBinaryDescription(
        key="charge_switch", name="Charge switch", device_class=BinarySensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC, is_on=lambda d: d["charge_switch"],
        needs="charge_switch",
    ),
    LivGuardBinaryDescription(
        key="discharge_switch", name="Discharge switch", device_class=BinarySensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC, is_on=lambda d: d["discharge_switch"],
        needs="discharge_switch",
    ),
    LivGuardBinaryDescription(
        key="immobilised", name="Immobilised", device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC, icon="mdi:lock",
        is_on=lambda d: d["immobilised_charge"] or d["immobilised_discharge"],
        needs="immobilised_charge",
    ),
    *(_flag("protection", k, n) for k, n in PROTECTION_NAMES.items()),
    *(_flag("warning", k, n) for k, n in WARNING_NAMES.items()),
    *(_flag("fault", k, n) for k, n in FAULT_NAMES.items()),
)


class LivGuardMainsSensor(CoordinatorEntity[LivGuardCoordinator], BinarySensorEntity):
    """Mains power on/off, debounced like the alerts: off after 20 s of discharging,
    on again after 30 s without. While off, says when the cut started and the Wh used."""

    _attr_has_entity_name = True
    _attr_name = "Mains power"
    _attr_device_class = BinarySensorDeviceClass.POWER

    def __init__(self, coordinator: LivGuardCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_mains_power"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name="LivGuard Battery",
            manufacturer="LivGuard",
            model="Lithium inverter battery",
        )

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None or self.coordinator.alerts is None:
            return None
        return not self.coordinator.alerts.in_outage

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        alerts = self.coordinator.alerts
        return alerts.outage_info if alerts is not None else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LivGuardConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [*(LivGuardBinarySensor(coordinator, d) for d in BINARY_SENSORS), LivGuardMainsSensor(coordinator)]
    )


class LivGuardBinarySensor(CoordinatorEntity[LivGuardCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    entity_description: LivGuardBinaryDescription

    def __init__(self, coordinator: LivGuardCoordinator, description: LivGuardBinaryDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.address}_{description.key}"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name="LivGuard Battery",
            manufacturer="LivGuard",
            model="Lithium inverter battery",
        )

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if not data or data.get(self.entity_description.needs) is None:
            return None
        return self.entity_description.is_on(data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        if not data or self.entity_description.attrs is None:
            return None
        return self.entity_description.attrs(data)
