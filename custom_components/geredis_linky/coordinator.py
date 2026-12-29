"""Lecture périodique du portail et import dans les statistiques."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfApparentPower, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.unit_conversion import (
    ApparentPowerConverter,
    BaseUnitConverter,
    EnergyConverter,
    PowerConverter,
)

from .api import (
    PARIS,
    DayEnergy,
    GeredisAuthError,
    GeredisClient,
    GeredisError,
    MaxPower,
    Measures,
    Meter,
    Readings,
    curve_by_day,
    day_start,
    merge_energy,
    power_by_hour,
    split_tempo,
)
from .const import DOMAIN, HISTORY_DAYS, REFRESH_DAYS, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type GeredisConfigEntry = ConfigEntry[GeredisCoordinator]


def _today() -> date:
    return dt_util.utcnow().astimezone(PARIS).date()


@dataclass
class MeterData:
    """Dernières mesures connues d'un compteur."""

    meter: Meter
    measures: Measures = field(default_factory=Measures)
    production: Readings = field(default_factory=Readings)
    curve: dict[date, dict[datetime, float]] = field(default_factory=dict)
    # Codes d'état de la courbe de charge.
    collection: str | None = None
    recording: str | None = None
    today: date = field(default_factory=_today)

    @property
    def last_month(self) -> tuple[int, int]:
        """Mois précédent."""
        day = self.today.replace(day=1) - timedelta(days=1)
        return day.year, day.month

    def month_energy(self, month: tuple[int, int]) -> float | None:
        """Consommation d'un mois, en kWh."""
        if (value := self.measures.monthly.get(month)) is not None:
            return value
        return self._sum_days(lambda day: (day.year, day.month) == month)

    def year_energy(self, year: int) -> float | None:
        """Consommation d'une année, en kWh."""
        if (value := self.measures.yearly.get(year)) is not None:
            return value
        return self._sum_days(lambda day: day.year == year)

    def _sum_days(self, keep: Callable[[date], bool]) -> float | None:
        totals = [
            sum(slots.values())
            for day, slots in self.measures.main.daily.items()
            if keep(day)
        ]
        return sum(totals) if totals else None

    def max_power(self, keep: Callable[[date], bool]) -> MaxPower | None:
        """Plus forte puissance parmi les jours retenus."""
        return max(
            (power for power in self.measures.max_powers if keep(power.day)),
            key=lambda power: power.volt_amperes,
            default=None,
        )


class GeredisCoordinator(DataUpdateCoordinator[dict[str, MeterData]]):
    """Coordonne les lectures du portail pour un compte."""

    config_entry: GeredisConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: GeredisConfigEntry, client: GeredisClient
    ) -> None:
        """Initialiser le coordinateur."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self._client = client

    @property
    def fields(self) -> dict[str, list[str]]:
        """Noms des champs renvoyés par le portail."""
        return self._client.fields

    async def _async_update_data(self) -> dict[str, MeterData]:
        try:
            # La session précédente a expiré depuis longtemps.
            await self._client.login()
            return {
                meter.reference: await self._update_meter(meter)
                for meter in await self._client.get_meters()
            }
        except GeredisAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except GeredisError as err:
            raise UpdateFailed(str(err)) from err

    async def _update_meter(self, meter: Meter) -> MeterData:
        prefix = f"{DOMAIN}:{slugify(meter.reference)}"
        name = f"Linky {meter.reference}"
        total_id = f"{prefix}_consumption"
        power_id = f"{prefix}_power"

        # L'historique complet sert aux totaux du mois et de l'année.
        history_start = day_start(_today() - timedelta(days=HISTORY_DAYS))
        measures = await self._client.get_measures(meter, history_start)
        first_day = min(
            await self._first_day(total_id), await self._first_day(power_id)
        )
        points = await self._client.get_load_curve(meter, day_start(first_day))
        curve, power = await self.hass.async_add_executor_job(
            lambda: (curve_by_day(points), power_by_hour(points))
        )
        production = await self._optional(
            self._client.get_production(meter, history_start)
        )
        # Garde-fou : un portail qui ignorerait le filtre renverrait la
        # consommation, à ne surtout pas compter comme production.
        if production is None or production.daily == measures.main.daily:
            production = Readings()
        _LOGGER.debug(
            "%d jours de consommation, %d de courbe, %d de production",
            len(measures.main.daily),
            len(curve),
            len(production.daily),
        )

        await self._import(total_id, name, merge_energy(measures.main.daily, curve))
        await self._import_slots(
            prefix,
            name,
            measures.main.daily,
            split_tempo(measures.main.daily, curve),
        )
        if _slot_names(measures.distributor.daily) - _slot_names(measures.main.daily):
            await self._import_slots(
                f"{prefix}_grd", f"{name} distributeur", measures.distributor.daily
            )
        await self._import(
            f"{prefix}_production",
            f"{name} production",
            merge_energy(production.daily, {}),
        )
        await self._import_power(
            power_id, f"{name} puissance", UnitOfPower.WATT, PowerConverter, power
        )
        await self._import_power(
            f"{prefix}_max_power",
            f"{name} puissance maximale",
            UnitOfApparentPower.VOLT_AMPERE,
            ApparentPowerConverter,
            {
                day_start(peak.day): (peak.volt_amperes,) * 3
                for peak in measures.max_powers
            },
        )
        return MeterData(
            meter,
            measures,
            production,
            curve,
            collection=await self._optional(
                self._client.get_load_curve_state(meter, "determinerEtatCollecte")
            ),
            recording=await self._optional(
                self._client.get_load_curve_state(meter, "determinerEtatEnregistrement")
            ),
        )

    async def _optional[T](self, request: Awaitable[T]) -> T | None:
        """Lire une donnée secondaire sans bloquer les consommations."""
        try:
            return await request
        except GeredisAuthError:
            raise
        except GeredisError as err:
            _LOGGER.debug("Donnée secondaire indisponible : %s", err)
            return None

    async def _first_day(self, statistic_id: str) -> date:
        """Choisir le premier jour à importer pour une statistique."""
        today = _today()
        oldest = today - timedelta(days=HISTORY_DAYS)
        last = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, statistic_id, True, {"mean", "sum"}
        )
        if not last:
            return oldest
        last_start = dt_util.utc_from_timestamp(last[statistic_id][0]["start"])
        last_day = last_start.astimezone(PARIS).date()
        return max(oldest, min(last_day, today - timedelta(days=REFRESH_DAYS)))

    async def _import_slots(
        self,
        prefix: str,
        name: str,
        daily: dict[date, dict[str, float]],
        hourly: dict[date, dict[str, dict[datetime, float]]] | None = None,
    ) -> None:
        """Importer chaque poste, par heure si possible, sinon par jour."""
        slots: dict[str, dict[date, DayEnergy]] = {}
        for day, values in daily.items():
            for slot, energy in values.items():
                slots.setdefault(slot, {})[day] = DayEnergy(
                    {day_start(day): energy}, False
                )
        for day, split in (hourly or {}).items():
            for slot, hours in split.items():
                if slot in slots:
                    slots[slot][day] = DayEnergy(hours, True)
        for slot, days in slots.items():
            await self._import(f"{prefix}_{slugify(slot)}", f"{name} {slot}", days)

    async def _import_power(
        self,
        statistic_id: str,
        name: str,
        unit: str,
        converter: type[BaseUnitConverter],
        hours: dict[datetime, tuple[float, float, float]],
    ) -> None:
        """Importer des puissances (min, moyenne, max)."""
        if not hours:
            return
        start = day_start(await self._first_day(statistic_id))
        async_add_external_statistics(
            self.hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.ARITHMETIC,
                has_sum=False,
                name=name,
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=converter.UNIT_CLASS,
                unit_of_measurement=unit,
            ),
            [
                StatisticData(start=hour, min=low, mean=mean, max=high)
                for hour, (low, mean, high) in sorted(hours.items())
                if hour >= start
            ],
        )

    async def _import(
        self,
        statistic_id: str,
        name: str,
        days: dict[date, DayEnergy],
    ) -> None:
        """Fusionner les jours lus avec l'existant et recalculer les cumuls."""
        if not days:
            return
        first_day = await self._first_day(statistic_id)
        start = day_start(first_day)
        days = {day: energy for day, energy in days.items() if day >= first_day}
        if not days:
            return
        recorder = get_instance(self.hass)
        rows = (
            await recorder.async_add_executor_job(
                statistics_during_period,
                self.hass,
                start,
                None,
                {statistic_id},
                "hour",
                None,
                {"state", "sum"},
            )
        ).get(statistic_id, [])

        hours = {
            dt_util.utc_from_timestamp(row["start"]): row["state"] or 0.0
            for row in rows
        }
        if rows:
            total = (rows[0]["sum"] or 0.0) - (rows[0]["state"] or 0.0)
        else:
            last = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, statistic_id, True, {"sum"}
            )
            total = (last[statistic_id][0]["sum"] or 0.0) if last else 0.0

        for energy in days.values():
            # Ne pas écraser un détail horaire déjà importé par un simple total.
            if not energy.detailed and (
                sum(1 for hour in energy.hours if hours.get(hour)) > 1
            ):
                continue
            hours.update(energy.hours)

        statistics = []
        for hour, state in sorted(hours.items()):
            total += state
            statistics.append(StatisticData(start=hour, state=state, sum=total))

        async_add_external_statistics(
            self.hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=name,
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            ),
            statistics,
        )


def _slot_names(daily: dict[date, dict[str, float]]) -> set[str]:
    return {slot for values in daily.values() for slot in values}
