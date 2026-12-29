"""Capteurs Geredis Linky."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import UnitOfApparentPower, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import GeredisConfigEntry, GeredisCoordinator, MeterData


@dataclass(frozen=True, kw_only=True)
class GeredisSensorDescription(SensorEntityDescription):
    """Description d'un capteur."""

    value_fn: Callable[[MeterData], float | date | None]


# Pas de state_class : ces valeurs concernent un jour passé. L'historique exact
# est importé directement dans les statistiques par le coordinateur.
SENSORS = (
    GeredisSensorDescription(
        key="last_day_energy",
        translation_key="last_day_energy",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda data: data.last_day_energy,
    ),
    GeredisSensorDescription(
        key="last_day",
        translation_key="last_day",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda data: data.last_day,
    ),
    GeredisSensorDescription(
        key="max_power",
        translation_key="max_power",
        device_class=SensorDeviceClass.APPARENT_POWER,
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        suggested_display_precision=0,
        value_fn=lambda data: data.max_power and data.max_power.volt_amperes,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GeredisConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Créer les capteurs de chaque compteur."""
    async_add_entities(
        GeredisSensor(entry.runtime_data, reference, description)
        for reference in entry.runtime_data.data
        for description in SENSORS
    )


class GeredisSensor(CoordinatorEntity[GeredisCoordinator], SensorEntity):
    """Mesure du dernier jour disponible."""

    _attr_has_entity_name = True
    entity_description: GeredisSensorDescription

    def __init__(
        self,
        coordinator: GeredisCoordinator,
        reference: str,
        description: GeredisSensorDescription,
    ) -> None:
        """Initialiser le capteur."""
        super().__init__(coordinator)
        self.entity_description = description
        self._reference = reference
        self._attr_unique_id = f"{reference}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, reference)},
            name=f"Linky {reference}",
            manufacturer="Geredis",
            model="Linky",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def available(self) -> bool:
        """Indiquer si le compteur est toujours présent sur le compte."""
        return super().available and self._reference in self.coordinator.data

    @property
    def native_value(self) -> float | date | None:
        """Renvoyer la mesure."""
        return self.entity_description.value_fn(self.coordinator.data[self._reference])
