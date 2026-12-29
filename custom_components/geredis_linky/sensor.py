"""Capteurs Geredis Linky."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfApparentPower, UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .api import MaxPower, Readings
from .const import DOMAIN
from .coordinator import GeredisConfigEntry, GeredisCoordinator, MeterData


type Value = float | date | str | None

# Codes du portail pour la nature des relevés et l'état de la courbe de charge.
READING_NATURES = {
    "1": "real",
    "2": "estimated",
    "3": "estimated",
    "6": "real",
    "7": "missing",
    "8": "customer_card",
    "9": "estimated",
    "41": "real",
    "42": "estimated",
    "51": "real",
    "52": "estimated",
}
CURVE_STATES = {"0": "active", "1": "inactive", "2": "deactivating", "3": "activating"}


@dataclass(frozen=True, kw_only=True)
class GeredisSensorDescription(SensorEntityDescription):
    """Description d'un capteur."""

    value_fn: Callable[[MeterData], Value]


# Pas de state_class : ces valeurs concernent une période passée. L'historique
# exact est importé directement dans les statistiques par le coordinateur.
def _energy(
    key: str,
    value_fn: Callable[[MeterData], Value],
    translation_key: str | None = None,
) -> GeredisSensorDescription:
    return GeredisSensorDescription(
        key=key,
        translation_key=translation_key or key,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=value_fn,
    )


def _power(
    key: str, peak_fn: Callable[[MeterData], MaxPower | None]
) -> tuple[GeredisSensorDescription, GeredisSensorDescription]:
    """Décrire une puissance maximale et le jour où elle a été atteinte."""

    def volt_amperes(data: MeterData) -> Value:
        return peak.volt_amperes if (peak := peak_fn(data)) else None

    def day(data: MeterData) -> Value:
        return peak.day if (peak := peak_fn(data)) else None

    return (
        GeredisSensorDescription(
            key=key,
            translation_key=key,
            device_class=SensorDeviceClass.APPARENT_POWER,
            native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
            suggested_display_precision=0,
            value_fn=volt_amperes,
        ),
        GeredisSensorDescription(
            key=f"{key}_day",
            translation_key=f"{key}_day",
            device_class=SensorDeviceClass.DATE,
            value_fn=day,
        ),
    )


def _text(
    key: str, value_fn: Callable[[MeterData], Value], **kwargs: Any
) -> GeredisSensorDescription:
    return GeredisSensorDescription(
        key=key,
        translation_key=key,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=value_fn,
        **kwargs,
    )


def _enum(
    key: str, codes: dict[str, str], code_fn: Callable[[MeterData], str | None]
) -> GeredisSensorDescription:
    return _text(
        key,
        lambda data: codes.get(code_fn(data) or ""),
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(codes.values())),
    )


def _last_day(readings: Readings) -> date | None:
    return max(readings.daily, default=None)


def _last_day_energy(readings: Readings) -> float | None:
    if (day := _last_day(readings)) is None:
        return None
    return round(sum(readings.daily[day].values()), 3)


SENSORS = (
    _energy("last_day_energy", lambda data: _last_day_energy(data.measures.main)),
    GeredisSensorDescription(
        key="last_day",
        translation_key="last_day",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda data: _last_day(data.measures.main),
    ),
    _energy(
        "month_energy",
        lambda data: data.month_energy((data.today.year, data.today.month)),
    ),
    _energy("last_month_energy", lambda data: data.month_energy(data.last_month)),
    _energy("year_energy", lambda data: data.year_energy(data.today.year)),
    _energy("last_year_energy", lambda data: data.year_energy(data.today.year - 1)),
    *_power(
        "max_power",
        lambda data: data.measures.max_powers[-1] if data.measures.max_powers else None,
    ),
    *_power(
        "month_max_power",
        lambda data: data.max_power(
            lambda day: (day.year, day.month) == (data.today.year, data.today.month)
        ),
    ),
    *_power(
        "year_max_power",
        lambda data: data.max_power(lambda day: day.year == data.today.year),
    ),
    _text("calendar", lambda data: data.measures.main.calendar),
    _text("distributor_calendar", lambda data: data.measures.distributor.calendar),
    _text("contract_status", lambda data: data.meter.status),
    _text("voltage", lambda data: data.meter.voltage),
    _text(
        "contract_start",
        lambda data: data.meter.contract_start,
        device_class=SensorDeviceClass.DATE,
    ),
    _enum("reading_nature", READING_NATURES, lambda data: data.measures.reading_nature),
    _enum("curve_collection", CURVE_STATES, lambda data: data.collection),
    _enum("curve_recording", CURVE_STATES, lambda data: data.recording),
)


def _slot_sensors(data: MeterData) -> Iterator[tuple[GeredisSensorDescription, str]]:
    """Décrire les capteurs qui dépendent des postes du contrat."""
    readings_of: dict[str, Callable[[MeterData], Readings]] = {
        "": lambda data: data.measures.main,
        "production_": lambda data: data.production,
    }
    # Inutile de répéter les postes du distributeur s'ils sont identiques.
    if data.measures.distributor.indexes.keys() - data.measures.main.indexes.keys():
        readings_of["distributor_"] = lambda data: data.measures.distributor

    for kind, readings_fn in readings_of.items():
        for slot in readings_fn(data).indexes:

            def index(
                data: MeterData, slot: str = slot, readings_fn: Any = readings_fn
            ) -> Value:
                value = readings_fn(data).indexes.get(slot)
                return value.energy if value else None

            def energy(
                data: MeterData, slot: str = slot, readings_fn: Any = readings_fn
            ) -> Value:
                readings = readings_fn(data)
                day = _last_day(readings)
                return readings.daily[day].get(slot) if day else None

            suffix = slugify(slot)
            yield _energy(f"{kind}index_{suffix}", index, f"{kind}index"), slot
            yield (
                _energy(f"{kind}last_day_{suffix}", energy, f"{kind}last_day_slot"),
                slot,
            )
    if data.production.daily:
        yield (
            _energy(
                "production_last_day_energy",
                lambda data: _last_day_energy(data.production),
            ),
            "",
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GeredisConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Créer les capteurs, y compris pour les postes apparus plus tard."""
    coordinator = entry.runtime_data
    known: set[tuple[str, str]] = set()

    @callback
    def add_new_sensors() -> None:
        entities = []
        for reference, data in coordinator.data.items():
            described = [(description, "") for description in SENSORS]
            for description, slot in (*described, *_slot_sensors(data)):
                if (reference, description.key) not in known:
                    known.add((reference, description.key))
                    entities.append(
                        GeredisSensor(coordinator, reference, description, slot)
                    )
        if entities:
            async_add_entities(entities)

    add_new_sensors()
    entry.async_on_unload(coordinator.async_add_listener(add_new_sensors))


class GeredisSensor(CoordinatorEntity[GeredisCoordinator], SensorEntity):
    """Donnée lue sur le portail."""

    _attr_has_entity_name = True
    entity_description: GeredisSensorDescription

    def __init__(
        self,
        coordinator: GeredisCoordinator,
        reference: str,
        description: GeredisSensorDescription,
        slot: str,
    ) -> None:
        """Initialiser le capteur."""
        super().__init__(coordinator)
        self.entity_description = description
        self._reference = reference
        if slot:
            self._attr_translation_placeholders = {"slot": slot}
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
    def native_value(self) -> Value:
        """Renvoyer la mesure."""
        return self.entity_description.value_fn(self.coordinator.data[self._reference])
