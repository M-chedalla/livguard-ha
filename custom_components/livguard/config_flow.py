"""Set up a LivGuard battery from Bluetooth discovery or by picking it."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

from .alerts import (
    ALERT_KEYS,
    ALERT_SUMMARY,
    CONF_CHAT,
    CONF_ENABLED,
    CONF_LEVELS,
    CONF_LOAD_STEP,
    CONF_SUMMARY_TIME,
    CONF_TOKEN,
    DEFAULT_LEVELS,
    DEFAULT_LOAD_STEP,
    DEFAULT_SUMMARY_TIME,
    TelegramError,
    parse_levels,
    telegram_call,
)
from .const import (
    CONF_HISTORY_DAYS,
    CONF_LOSSES,
    CONF_RESERVE,
    DEFAULT_HISTORY_DAYS,
    DEFAULT_LOSSES,
    DEFAULT_RESERVE,
    DOMAIN,
    NAME_PREFIX,
)
from .history import recorder_keep_days
from .protocol import SERVICE_UUID


def _looks_like_battery(info: BluetoothServiceInfoBleak) -> bool:
    return SERVICE_UUID in info.service_uuids or (info.name or "").startswith(NAME_PREFIX)


class LivGuardConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return LivGuardOptionsFlow()

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._found: dict[str, str] = {}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(format_mac(discovery_info.address))
        self._abort_if_unique_id_configured()
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": discovery_info.name or discovery_info.address}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._discovery is not None
        if user_input is not None:
            return self.async_create_entry(
                title="LivGuard Battery", data={CONF_ADDRESS: self._discovery.address}
            )
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": self._discovery.name or self._discovery.address},
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip().upper()
            await self.async_set_unique_id(format_mac(address), raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="LivGuard Battery", data={CONF_ADDRESS: address})

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if format_mac(info.address) in configured or not _looks_like_battery(info):
                continue
            self._found[info.address] = f"{info.name or 'Battery'} ({info.address})"

        if self._found:
            schema = vol.Schema({vol.Required(CONF_ADDRESS): vol.In(self._found)})
        else:
            # Nothing recognised nearby: let the user type the Bluetooth address.
            schema = vol.Schema({vol.Required(CONF_ADDRESS): str})
        return self.async_show_form(step_id="user", data_schema=schema)


class LivGuardOptionsFlow(OptionsFlow):
    """Configure: Telegram alerts on or off, then which alerts to send."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["alerts", "backup", "history"])

    async def async_step_backup(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(
                data={
                    **options,
                    CONF_RESERVE: int(user_input[CONF_RESERVE]),
                    CONF_LOSSES: int(user_input[CONF_LOSSES]),
                }
            )
        pct = lambda hi: NumberSelector(  # noqa: E731
            NumberSelectorConfig(min=0, max=hi, step=1, unit_of_measurement="%", mode=NumberSelectorMode.BOX)
        )
        return self.async_show_form(
            step_id="backup",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_RESERVE, default=options.get(CONF_RESERVE, DEFAULT_RESERVE)): pct(90),
                    vol.Required(CONF_LOSSES, default=options.get(CONF_LOSSES, DEFAULT_LOSSES)): pct(50),
                }
            ),
        )

    async def async_step_history(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(
                data={**options, CONF_HISTORY_DAYS: int(user_input[CONF_HISTORY_DAYS])}
            )
        keep = recorder_keep_days(self.hass)
        return self.async_show_form(
            step_id="history",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HISTORY_DAYS, default=options.get(CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=1, max=3650, step=1, unit_of_measurement="days", mode=NumberSelectorMode.BOX
                        )
                    )
                }
            ),
            description_placeholders={"recorder_days": str(keep) if keep is not None else "?"},
        )

    async def async_step_alerts(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        if user_input is not None:
            if not user_input[CONF_ENABLED]:
                return self.async_create_entry(data={**options, CONF_ENABLED: False})
            return await self.async_step_telegram()
        return self.async_show_form(
            step_id="alerts",
            data_schema=vol.Schema(
                {vol.Required(CONF_ENABLED, default=options.get(CONF_ENABLED, False)): bool}
            ),
        )

    async def async_step_telegram(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = dict(self.config_entry.options)
        errors: dict[str, str] = {}
        if user_input is not None:
            alerts = user_input.get("alerts", {})
            token = user_input[CONF_TOKEN].strip()
            chat = str(user_input.get(CONF_CHAT) or "").strip()
            levels = alerts.get(CONF_LEVELS, DEFAULT_LEVELS)
            try:
                levels = ", ".join(str(lvl) for lvl in parse_levels(levels))
            except ValueError:
                errors["base"] = "invalid_levels"
            if not errors:
                try:
                    await telegram_call(self.hass, token, "getMe")
                    if not chat:
                        chat = await self._latest_chat(token)
                        if not chat:
                            errors["base"] = "no_chat"
                    if chat and user_input.get("send_test"):
                        await telegram_call(
                            self.hass,
                            token,
                            "sendMessage",
                            {"chat_id": chat, "text": "✅ LivGuard battery alerts are set up for this chat."},
                        )
                except TelegramError as err:
                    errors["base"] = err.reason
            if not errors:
                return self.async_create_entry(
                    data={
                        **options,
                        CONF_ENABLED: True,
                        CONF_TOKEN: token,
                        CONF_CHAT: chat,
                        **{k: bool(alerts.get(k, True)) for k in ALERT_KEYS},
                        CONF_LEVELS: levels,
                        CONF_LOAD_STEP: int(alerts.get(CONF_LOAD_STEP, DEFAULT_LOAD_STEP)),
                        CONF_SUMMARY_TIME: alerts.get(CONF_SUMMARY_TIME) or DEFAULT_SUMMARY_TIME,
                    }
                )
            # Show the form again with what was typed.
            options = {
                **options,
                CONF_TOKEN: token,
                CONF_CHAT: chat,
                **{k: alerts.get(k, True) for k in ALERT_KEYS},
                CONF_LEVELS: alerts.get(CONF_LEVELS, DEFAULT_LEVELS),
                CONF_LOAD_STEP: alerts.get(CONF_LOAD_STEP, DEFAULT_LOAD_STEP),
                CONF_SUMMARY_TIME: alerts.get(CONF_SUMMARY_TIME) or DEFAULT_SUMMARY_TIME,
            }

        alert_fields: dict[Any, Any] = {}
        for key in ALERT_KEYS:
            alert_fields[vol.Required(key, default=options.get(key, True))] = bool
            if key == "alert_load_changes":
                alert_fields[
                    vol.Required(CONF_LOAD_STEP, default=options.get(CONF_LOAD_STEP, DEFAULT_LOAD_STEP))
                ] = NumberSelector(
                    NumberSelectorConfig(min=10, max=2000, step=10, unit_of_measurement="W", mode=NumberSelectorMode.BOX)
                )
            if key == "alert_battery_levels":
                alert_fields[vol.Required(CONF_LEVELS, default=options.get(CONF_LEVELS, DEFAULT_LEVELS))] = str
        alert_fields[
            vol.Required(CONF_SUMMARY_TIME, default=options.get(CONF_SUMMARY_TIME, DEFAULT_SUMMARY_TIME))
        ] = TimeSelector()
        assert ALERT_SUMMARY in ALERT_KEYS
        schema = vol.Schema(
            {
                vol.Required(CONF_TOKEN, default=options.get(CONF_TOKEN, "")): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_CHAT, description={"suggested_value": options.get(CONF_CHAT, "")}): str,
                vol.Required("alerts"): section(vol.Schema(alert_fields), {"collapsed": False}),
                vol.Required("send_test", default=True): bool,
            }
        )
        return self.async_show_form(step_id="telegram", data_schema=schema, errors=errors)

    async def _latest_chat(self, token: str) -> str | None:
        """The chat that most recently messaged the bot, if Telegram still has it."""
        updates = await telegram_call(self.hass, token, "getUpdates") or []
        for update in reversed(updates):
            for key in ("message", "edited_message", "channel_post", "my_chat_member"):
                chat = (update.get(key) or {}).get("chat")
                if chat and "id" in chat:
                    return str(chat["id"])
        return None
