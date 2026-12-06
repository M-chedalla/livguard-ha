"""LivGuard lithium battery over Bluetooth."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant

from .coordinator import LivGuardCoordinator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]

type LivGuardConfigEntry = ConfigEntry[LivGuardCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: LivGuardConfigEntry) -> bool:
    coordinator = LivGuardCoordinator(hass, entry, entry.data[CONF_ADDRESS])
    entry.async_on_unload(coordinator.async_disconnect)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LivGuardConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
