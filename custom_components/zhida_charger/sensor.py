"""Sensor platform for the Zhida Charger integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ZhidaCoordinator


@dataclass(frozen=True, kw_only=True)
class ZhidaSensorDescription(SensorEntityDescription):
    """Describe a Zhida sensor."""

    value_fn: Callable[[ZhidaCoordinator], Any]


SENSORS: tuple[ZhidaSensorDescription, ...] = (
    ZhidaSensorDescription(
        key="status",
        translation_key="status",
        icon="mdi:ev-station",
        value_fn=lambda coordinator: coordinator.status_text,
    ),
    ZhidaSensorDescription(
        key="soc",
        translation_key="soc",
        icon="mdi:battery",
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coordinator: coordinator.soc,
    ),
    ZhidaSensorDescription(
        key="share_status",
        translation_key="share_status",
        icon="mdi:share-variant",
        value_fn=lambda coordinator: coordinator.share_status_name,
    ),
    ZhidaSensorDescription(
        key="shared_month_energy",
        translation_key="shared_month_energy",
        icon="mdi:flash",
        native_unit_of_measurement="kWh",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coordinator: coordinator.shared_month_energy,
    ),
    ZhidaSensorDescription(
        key="shared_month_fee",
        translation_key="shared_month_fee",
        icon="mdi:currency-cny",
        native_unit_of_measurement="CNY",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coordinator: coordinator.shared_month_fee,
    ),
    ZhidaSensorDescription(
        key="shared_month_count",
        translation_key="shared_month_count",
        icon="mdi:counter",
        native_unit_of_measurement="次",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda coordinator: coordinator.shared_month_count,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Zhida sensors from a config entry."""
    coordinator: ZhidaCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities(
        ZhidaSensor(coordinator, entry, description) for description in SENSORS
    )


class ZhidaSensor(CoordinatorEntity[ZhidaCoordinator], SensorEntity):
    """Representation of a Zhida sensor."""

    entity_description: ZhidaSensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ZhidaCoordinator,
        entry: ConfigEntry,
        description: ZhidaSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.pile_code or entry.entry_id)},
            manufacturer="Zhida",
            model="Home EV Charger",
            name=coordinator.display_name,
        )

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self.entity_description.key != "status":
            return {}
        coordinator = self.coordinator
        return {
            "pile_code": coordinator.pile_code,
            "pile_name": coordinator.display_name,
            "online": coordinator.online,
            "charging": coordinator.is_charging,
            "reservation_on": coordinator.reservation_on,
            "start_time": coordinator.start_time,
            "end_time": coordinator.end_time,
            "repeat": coordinator.repeat,
            "charge_type": coordinator.charge_type,
            "power": coordinator.current_power,
            "voltage": coordinator.current_voltage,
            "current": coordinator.current_current,
            "energy_kwh": coordinator.energy,
            "soc": coordinator.soc,
            "updated_at": coordinator.updated_at,
            "share_status": coordinator.share_status_code,
            "share_status_name": coordinator.share_status_name,
            "share_enabled": coordinator.share_enabled,
            "share_month": coordinator.h5_month,
            "shared_month_energy": coordinator.shared_month_energy,
            "shared_month_fee": coordinator.shared_month_fee,
            "shared_month_count": coordinator.shared_month_count,
            "shared_month_duration_min": coordinator.shared_month_duration_min,
            "shared_month_last_day": coordinator.shared_month_last_day,
        }
