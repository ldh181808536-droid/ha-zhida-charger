"""Manual refresh button for Zhida Charger."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ZhidaCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: ZhidaCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([ZhidaRefreshButton(coordinator, entry)])


class ZhidaRefreshButton(CoordinatorEntity[ZhidaCoordinator], ButtonEntity):
    """Trigger an immediate poll of the charger."""

    _attr_has_entity_name = True
    _attr_name = "立即刷新"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: ZhidaCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_manual_refresh"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.pile_code or entry.entry_id)},
            manufacturer="Zhida",
            model="Home EV Charger",
            name=coordinator.display_name,
        )

    async def async_press(self) -> None:
        await self.coordinator.async_manual_refresh()
