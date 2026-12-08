"""Keeps a Bluetooth connection to the battery and polls it."""

from __future__ import annotations

import asyncio
from collections import deque
import logging
import time
from typing import Any

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import LOAD_AVERAGE_SECONDS
from .estimate import backup_minutes
from .const import DOMAIN, UPDATE_INTERVAL
from .session import LivGuardError, LivGuardSession

_LOGGER = logging.getLogger(__name__)

# A failed read is retried once straight away, on a fresh connection.
RETRY_DELAY = 1.0
# If that fails too, the last good reading is kept for up to this long before the
# sensors go unavailable, so short Bluetooth blips don't show up on the dashboard.
STALE_GRACE = 60.0
# Serials, protection-trip counters and lifetime totals change rarely.
WARRANTY_INTERVAL = 60.0
# Hard limits, so a stuck Bluetooth stack can never hang an update (or Home
# Assistant's start-up): connecting and logging in, one set of reads, disconnecting.
CONNECT_TIMEOUT = 40.0
READ_TIMEOUT = 20.0
DISCONNECT_TIMEOUT = 10.0


class LivGuardCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, address: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {address}",
            update_interval=UPDATE_INTERVAL,
        )
        self.address = address
        self._client: BleakClientWithServiceCache | None = None
        self._session: LivGuardSession | None = None
        self._lock = asyncio.Lock()
        self._last_ok: float | None = None
        self._warranty: dict[str, Any] = {}
        self._warranty_at: float | None = None
        self.alerts: Any = None  # LivGuardAlerts, set up in __init__.py
        self._load: deque[tuple[float, float]] = deque()

    async def _async_update_data(self) -> dict[str, Any]:
        async with self._lock:
            error: Exception | None = None
            for attempt in (1, 2):
                try:
                    if self._session is None:
                        # Close what is left of a dropped link first (see _on_disconnect).
                        await self.async_disconnect()
                        async with asyncio.timeout(CONNECT_TIMEOUT):
                            await self._connect()
                    # The battery can drop the connection at any moment, which clears
                    # self._session, so work with our own reference to it.
                    session = self._session
                    if session is None:
                        raise LivGuardError("battery disconnected")
                    async with asyncio.timeout(READ_TIMEOUT):
                        data = await session.read()
                        await self._maybe_read_warranty(session)
                except (BleakError, TimeoutError, LivGuardError, UpdateFailed) as err:
                    error = err
                    await self.async_disconnect()
                    if attempt == 1:
                        _LOGGER.debug("Read failed (%s), retrying on a new connection", err)
                        await asyncio.sleep(RETRY_DELAY)
                    continue
                self._last_ok = time.monotonic()
                data = {**self._warranty, **data}
                self._add_backup_estimate(data)
                return data

            if (
                self.data is not None
                and self._last_ok is not None
                and time.monotonic() - self._last_ok < STALE_GRACE
            ):
                _LOGGER.debug("Read failed again (%s), keeping the last reading", error)
                return self.data
            raise UpdateFailed(f"Could not read the battery: {error}") from error

    def _add_backup_estimate(self, data: dict[str, Any]) -> None:
        """Replace the battery's backup time with our own estimate.

        The battery's figure counts the charge down to empty and tops out at 999 min.
        Ours keeps a reserve (default 20 %) and takes off inverter losses (default 15 %):

            usable Ah  = full Ah x (charge % - reserve %) / 100
            usable Wh  = usable Ah x nominal voltage (3.2 V x cells)
            minutes    = usable Wh x (1 - losses %) / average load W x 60

        The load is the battery's own power reading, averaged over the last minute of
        discharging, and published as "load_avg" (the Average load sensor). The
        sensors, dashboard and Telegram alerts all use these same two numbers.
        Not discharging: load 0 and backup 0, as the battery reports.
        """
        data["backup_time_bms"] = data.get("backup_time")
        options = self.config_entry.options if self.config_entry else {}
        now = time.monotonic()
        current, power = data.get("current"), data.get("power")
        if current is None or power is None or current >= -0.5:
            self._load.clear()
            data["load_avg"] = 0
            data["backup_time"] = 0
            return
        self._load.append((now, -power))
        while self._load and now - self._load[0][0] > LOAD_AVERAGE_SECONDS:
            self._load.popleft()
        load_w = sum(w for _, w in self._load) / len(self._load)
        data["load_avg"] = round(load_w)
        data["backup_time"] = backup_minutes(data, load_w, options)

    async def _maybe_read_warranty(self, session: LivGuardSession) -> None:
        now = time.monotonic()
        if self._warranty_at is not None and now - self._warranty_at < WARRANTY_INTERVAL:
            return
        try:
            self._warranty = await session.read_warranty()
        except LivGuardError as err:
            # Not worth losing the live reading over; try again next time.
            _LOGGER.debug("Could not read counters: %s", err)
            return
        self._warranty_at = now

    async def _connect(self) -> None:
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            raise UpdateFailed(
                f"Battery {self.address} is not in Bluetooth range (or the LivMonitor app is connected to it)"
            )
        client = await establish_connection(
            BleakClientWithServiceCache,
            ble_device,
            ble_device.name or self.address,
            disconnected_callback=self._on_disconnect,
        )
        session = LivGuardSession(client)
        try:
            await session.start()
        except BaseException:
            try:
                async with asyncio.timeout(DISCONNECT_TIMEOUT):
                    await client.disconnect()
            except (BleakError, TimeoutError):
                pass
            raise
        self._client, self._session = client, session

    def _on_disconnect(self, _client: Any) -> None:
        _LOGGER.debug("Battery %s disconnected", self.address)
        # Keep self._client: when the battery drops the link, bleak still holds its
        # own D-Bus connection until disconnect() is called on it. Forgetting the
        # client here leaked one per drop, until the system's limit of 256 was hit
        # and no Bluetooth device could connect at all.
        self._session = None

    async def async_disconnect(self) -> None:
        client, self._client, self._session = self._client, None, None
        if client is not None:
            try:
                async with asyncio.timeout(DISCONNECT_TIMEOUT):
                    await client.disconnect()
            except (BleakError, TimeoutError):
                pass
