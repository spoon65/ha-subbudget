"""SubBudget: subscription payment reminders in CHF and THB."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .export import async_register_view, remove_legacy_files
from .const import CONF_REMINDER_TIME, DEFAULT_REMINDER_TIME, DOMAIN, STORAGE_VERSION
from .entity import async_register_parent_devices
from .manager import SubBudgetManager, RateCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.SENSOR,
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.NUMBER,
    Platform.TODO,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.DATE,
]

type SubBudgetConfigEntry = ConfigEntry[SubBudgetManager]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services and the export download view."""
    async_setup_services(hass)
    await async_register_view(hass)
    return True


def _store(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")


async def async_setup_entry(hass: HomeAssistant, entry: SubBudgetConfigEntry) -> bool:
    """Set up from a config entry."""
    manager = SubBudgetManager(hass, entry, _store(hass, entry))
    await manager.async_load()

    manager.coordinator = RateCoordinator(hass, entry, manager)
    # Don't block setup if the rate API is down; conversions fall back to the last rate.
    await manager.coordinator.async_refresh()

    async_register_parent_devices(manager)
    entry.runtime_data = manager
    # The reminder field is a select since v2.12.3: drop the old number entity.
    ent_reg = er.async_get(hass)
    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if (ent.domain, ent.unique_id.rsplit("_form_", 1)[-1]) in (("number", "reminder_days"), ("select", "abo")):
            ent_reg.async_remove(ent.entity_id)
    # Exports of v2.6.0/2.6.1 were in the public www folder: remove them.
    await hass.async_add_executor_job(remove_legacy_files, hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    hour, minute, second = (
        int(p) for p in entry.options.get(CONF_REMINDER_TIME, DEFAULT_REMINDER_TIME).split(":")
    )
    entry.async_on_unload(
        async_track_time_change(
            hass, manager.async_daily_check, hour=hour, minute=minute, second=second
        )
    )
    entry.async_on_unload(
        async_track_time_change(hass, manager.async_midnight, hour=0, minute=0, second=5)
    )
    if manager.rate_entity:
        # Wise rate sensor: refresh conversions whenever it changes
        @callback
        def _rate_changed(event: Event[EventStateChangedData]) -> None:
            manager.signal()

        entry.async_on_unload(
            async_track_state_change_event(hass, manager.rate_entity, _rate_changed)
        )
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: SubBudgetConfigEntry) -> None:
    """Reload when options or subscriptions change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SubBudgetConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete stored state when the integration is removed."""
    await _store(hass, entry).async_remove()
