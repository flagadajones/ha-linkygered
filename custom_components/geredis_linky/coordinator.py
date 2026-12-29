"""Lecture périodique du portail et import dans les statistiques."""

from __future__ import annotations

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
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.unit_conversion import EnergyConverter

from .api import (
    PARIS,
    DayEnergy,
    GeredisAuthError,
    GeredisClient,
    GeredisError,
    MaxPower,
    Meter,
    curve_by_day,
    day_start,
    merge_energy,
)
from .const import DOMAIN, HISTORY_DAYS, REFRESH_DAYS, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type GeredisConfigEntry = ConfigEntry[GeredisCoordinator]


@dataclass
class MeterData:
    """Dernières mesures connues d'un compteur."""

    meter: Meter
    daily: dict[date, dict[str, float]] = field(default_factory=dict)
    curve: dict[date, dict[datetime, float]] = field(default_factory=dict)
    max_power: MaxPower | None = None

    @property
    def last_day(self) -> date | None:
        """Dernier jour mesuré."""
        return max(self.daily, default=None)

    @property
    def last_day_energy(self) -> float | None:
        """Consommation totale du dernier jour mesuré, en kWh."""
        if (day := self.last_day) is None:
            return None
        return round(sum(self.daily[day].values()), 3)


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
        total_id = f"{prefix}_consumption"
        first_day = await self._first_day(total_id)
        start = day_start(first_day)

        measures = await self._client.get_measures(meter, start)
        points = await self._client.get_load_curve(meter, start)
        curve = await self.hass.async_add_executor_job(curve_by_day, points)
        daily = {d: v for d, v in measures.daily.items() if d >= first_day}
        curve = {d: v for d, v in curve.items() if d >= first_day}
        _LOGGER.debug(
            "%d jours de consommation, %d jours de courbe", len(daily), len(curve)
        )

        name = f"Linky {meter.reference}"
        await self._import(total_id, name, start, merge_energy(daily, curve))

        slots: dict[str, dict[date, DayEnergy]] = {}
        for day, values in daily.items():
            for slot, energy in values.items():
                slots.setdefault(slot, {})[day] = DayEnergy(
                    {day_start(day): energy}, False
                )
        for slot, days in slots.items():
            await self._import(
                f"{prefix}_{slugify(slot)}", f"{name} {slot}", start, days
            )
        return MeterData(meter, daily, curve, measures.max_power)

    async def _first_day(self, statistic_id: str) -> date:
        """Choisir le premier jour à relire."""
        today = dt_util.utcnow().astimezone(PARIS).date()
        oldest = today - timedelta(days=HISTORY_DAYS)
        last = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, statistic_id, True, {"sum"}
        )
        if not last:
            return oldest
        last_start = dt_util.utc_from_timestamp(last[statistic_id][0]["start"])
        last_day = last_start.astimezone(PARIS).date()
        return max(oldest, min(last_day, today - timedelta(days=REFRESH_DAYS)))

    async def _import(
        self,
        statistic_id: str,
        name: str,
        start: datetime,
        days: dict[date, DayEnergy],
    ) -> None:
        """Fusionner les jours lus avec l'existant et recalculer les cumuls."""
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
