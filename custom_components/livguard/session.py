"""Talks to a connected LivGuard battery: login, then request/reply polling.

Independent of Home Assistant; takes any connected BleakClient-like object.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .protocol import (
    NOTIFY_UUID,
    PAGE_STATUS,
    PAGE_TIMES,
    PAGE_WARRANTY,
    WRITE_UUID,
    FrameAssembler,
    auth_reply,
    is_challenge,
    parse_status,
    parse_times,
    parse_warranty,
    poll,
)

_LOGGER = logging.getLogger(__name__)


class LivGuardError(Exception):
    """The battery did not behave as expected."""


class LivGuardSession:
    def __init__(self, client: Any, timeout: float = 5.0) -> None:
        self._client = client
        self._timeout = timeout
        self._assembler = FrameAssembler()
        self._challenge = asyncio.Event()
        self._challenge_data: bytes | None = None
        self._waiters: dict[int, asyncio.Future[bytes]] = {}

    def _on_notify(self, _sender: Any, data: bytearray) -> None:
        data = bytes(data)
        if is_challenge(data):
            self._challenge_data = data
            self._challenge.set()
            self._assembler.reset()
            return
        frame = self._assembler.feed(data)
        if frame is None:
            return
        waiter = self._waiters.pop(frame[2], None)
        if waiter is not None and not waiter.done():
            waiter.set_result(frame)

    async def start(self) -> None:
        """Subscribe to replies and log in."""
        await self._client.start_notify(NOTIFY_UUID, self._on_notify)
        try:
            await asyncio.wait_for(self._challenge.wait(), self._timeout)
        except TimeoutError:
            # Not pushed; the characteristic value holds the challenge too.
            data = bytes(await self._client.read_gatt_char(NOTIFY_UUID))
            if not is_challenge(data):
                raise LivGuardError("battery sent no login challenge") from None
            self._challenge_data = data
        await self._client.write_gatt_char(
            WRITE_UUID, auth_reply(self._challenge_data), response=True
        )
        _LOGGER.debug("Logged in to battery")

    async def _request(self, page: int) -> bytes:
        waiter = asyncio.get_running_loop().create_future()
        self._waiters[page] = waiter
        try:
            await self._client.write_gatt_char(WRITE_UUID, poll(page), response=True)
            return await asyncio.wait_for(waiter, self._timeout)
        finally:
            self._waiters.pop(page, None)

    async def read(self) -> dict[str, Any]:
        """Fetch one full set of readings."""
        try:
            status = parse_status(await self._request(PAGE_STATUS))
        except TimeoutError:
            raise LivGuardError("battery did not answer (login rejected?)") from None
        if status is None:
            raise LivGuardError("unexpected status reply")
        try:
            times = parse_times(await self._request(PAGE_TIMES)) or {}
        except TimeoutError:
            times = {}
        return {**status, **times}

    async def read_warranty(self) -> dict[str, Any]:
        """Fetch serials, protection-trip counters and versions (changes rarely)."""
        try:
            data = parse_warranty(await self._request(PAGE_WARRANTY))
        except TimeoutError:
            raise LivGuardError("battery did not send its counters") from None
        if data is None:
            raise LivGuardError("unexpected counters reply")
        return data
