"""LivGuard lithium battery over Bluetooth."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .alerts import LivGuardAlerts
from .coordinator import LivGuardCoordinator
from .history import async_setup_history_trim

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]

type LivGuardConfigEntry = ConfigEntry[LivGuardCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: LivGuardConfigEntry) -> bool:
    coordinator = LivGuardCoordinator(hass, entry, entry.data[CONF_ADDRESS])
    entry.async_on_unload(coordinator.async_disconnect)

    # Optional Telegram alerts (Configure dialog). They watch every reading.
    alerts = LivGuardAlerts(hass, entry.entry_id, dict(entry.options))
    await alerts.async_load()
    coordinator.alerts = alerts
    entry.async_on_unload(alerts.async_unload)
    entry.async_on_unload(
        coordinator.async_add_listener(
            lambda: alerts.process(coordinator.data, coordinator.last_update_success)
        )
    )
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    entry.async_on_unload(async_setup_history_trim(hass, entry))

    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        # Home Assistant retries the set-up on its own. Meanwhile, tell the user if
        # the battery has been out of reach for too long (the timer stops with
        # this failed attempt, so check here too).
        alerts.check_no_data()
        raise
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: LivGuardConfigEntry) -> None:
    # New alert settings take effect straight away, without reconnecting to the battery.
    entry.runtime_data.alerts.set_options(dict(entry.options))


async def async_unload_entry(hass: HomeAssistant, entry: LivGuardConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
