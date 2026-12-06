"""How long the detailed battery history is kept (Configure -> History to keep).

Home Assistant's recorder keeps everything for its own number of days (10 by
default, `recorder: purge_keep_days`). Once a day this trims the LivGuard
entities' detailed history to the configured number of days (default 60).
Hourly averages and energy totals (long-term statistics) are never trimmed.

Keeping LivGuard history longer than Home Assistant's own setting isn't
possible from here: raise `purge_keep_days` in configuration.yaml for that.
"""

from __future__ import annotations

import logging
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_change

from .const import CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS

_LOGGER = logging.getLogger(__name__)
PURGE_TIME = (3, 17, 0)  # quiet time of night


def recorder_keep_days(hass: HomeAssistant) -> int | None:
    """Home Assistant's own history length, if the recorder is running."""
    if "recorder" not in hass.config.components:
        return None
    from homeassistant.components.recorder import get_instance  # noqa: PLC0415

    try:
        return int(get_instance(hass).keep_days)
    except (KeyError, AttributeError, ValueError):
        return None


@callback
def async_setup_history_trim(hass: HomeAssistant, entry: ConfigEntry) -> CALLBACK_TYPE:
    async def _trim(_now: datetime | None = None) -> None:
        await async_trim_history(hass, entry)

    hh, mm, ss = PURGE_TIME
    return async_track_time_change(hass, _trim, hour=hh, minute=mm, second=ss)


async def async_trim_history(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Drop this battery's detailed history older than the setting. True if it ran."""
    days = int(entry.options.get(CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS))
    keep = recorder_keep_days(hass)
    if keep is None or days >= keep:
        return False  # Home Assistant already deletes it sooner (or there's no recorder)
    if not hass.services.has_service("recorder", "purge_entities"):
        return False
    entity_ids = [e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)]
    if not entity_ids:
        return False
    await hass.services.async_call(
        "recorder",
        "purge_entities",
        {"entity_id": entity_ids, "keep_days": days},
        blocking=True,
    )
    _LOGGER.debug("Trimmed LivGuard history to %s days (%s entities)", days, len(entity_ids))
    return True
