"""Tests dans un vrai Home Assistant, avec sa base de statistiques."""

from datetime import timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.geredis_linky import api
from custom_components.geredis_linky.const import DOMAIN
from custom_components.geredis_linky.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import PASSWORD

TOTAL = f"{DOMAIN}:17000000000001_consumption"
LOGIN = {CONF_USERNAME: "a@b.c", CONF_PASSWORD: PASSWORD}


@pytest.fixture
async def entry(recorder_mock, hass, portal):
    config_entry = MockConfigEntry(domain=DOMAIN, data=LOGIN, unique_id="a@b.c")
    config_entry.add_to_hass(hass)
    return config_entry


async def setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await async_wait_recording_done(hass)
    assert entry.state is ConfigEntryState.LOADED


async def refresh(hass, entry):
    await entry.runtime_data.async_refresh()
    await async_wait_recording_done(hass)
    assert entry.runtime_data.last_update_success


async def read(hass, statistic_id=TOTAL):
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {statistic_id},
        "hour",
        None,
        {"state", "sum"},
    )
    rows = stats.get(statistic_id, [])
    total = 0
    for row in rows:
        total += row["state"]
        assert row["sum"] == pytest.approx(total)
    return rows


async def read_power(hass, key):
    statistic_id = f"{DOMAIN}:17000000000001_{key}"
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {statistic_id},
        "hour",
        None,
        {"min", "mean", "max"},
    )
    return stats.get(statistic_id, [])


def state(hass, key):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"17000000000001_{key}"
    )
    return hass.states.get(entity_id).state if entity_id else None


async def test_first_import(hass, entry, portal, today):
    portal.daily = {today - timedelta(days=n): (10, 6) for n in range(700, 0, -1)}
    portal.curve_days = [today - timedelta(days=n) for n in range(5, 0, -1)]
    await setup(hass, entry)

    rows = await read(hass)
    hours = (api.day_start(today) - api.day_start(today - timedelta(days=5))) / api.HOUR
    assert rows[-1]["sum"] == pytest.approx(695 * 16 + hours)
    assert (await read(hass, f"{DOMAIN}:17000000000001_hp"))[-1]["sum"] == 7000
    assert (await read(hass, f"{DOMAIN}:17000000000001_hc"))[-1]["sum"] == 4200

    yesterday = today - timedelta(days=1)
    assert state(hass, "last_day_energy") == "16.0"
    assert state(hass, "last_day") == yesterday.isoformat()
    assert float(state(hass, "max_power")) == 6500
    assert state(hass, "max_power_day") == yesterday.isoformat()
    last_month = (today.replace(day=1) - timedelta(days=1)).day
    assert float(state(hass, "last_month_energy")) == last_month * 16
    assert float(state(hass, "index_hp")) == 1000 + yesterday.toordinal()
    assert state(hass, "last_day_hc") == "6.0"
    assert state(hass, "distributor_index_hpb") is not None
    assert state(hass, "calendar") == "Heures creuses"
    assert state(hass, "contract_status") == "en service"
    assert state(hass, "voltage") == "BT"
    assert state(hass, "contract_start") == "2020-01-01"
    assert state(hass, "reading_nature") == "real"
    assert state(hass, "curve_collection") == "active"
    assert state(hass, "curve_recording") == "activating"
    assert state(hass, "production_last_day_energy") is None

    power = await read_power(hass, "power")
    assert len(power) == hours
    assert (power[0]["min"], power[0]["mean"], power[0]["max"]) == (1000,) * 3
    assert len(await read_power(hass, "max_power")) == 700
    assert await read(hass, f"{DOMAIN}:17000000000001_production") == []
    distributor = await read(hass, f"{DOMAIN}:17000000000001_grd_hpb")
    assert distributor[-1]["sum"] == 7000

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert "17000000000001" not in str(diagnostics)
    assert "a@b.c" not in str(diagnostics)


async def test_updates_do_not_double_count(hass, entry, portal, today):
    portal.daily = {today - timedelta(days=n): (10, 6) for n in range(60, 2, -1)}
    await setup(hass, entry)
    first = await read(hass)
    await refresh(hass, entry)
    assert await read(hass) == first
    assert first[-1]["sum"] == 58 * 16

    # Nouveau jour, correction d'un jour récent, puis courbe tardive.
    portal.daily[today - timedelta(days=2)] = (20, 0)
    portal.daily[today - timedelta(days=5)] = (11, 6)
    await refresh(hass, entry)
    assert (await read(hass))[-1]["sum"] == 58 * 16 + 20 + 1

    late = today - timedelta(days=10)
    portal.curve_days = [late]
    await refresh(hass, entry)
    hours = (api.day_start(late + timedelta(days=1)) - api.day_start(late)) / api.HOUR
    expected = 58 * 16 + 21 - 16 + hours
    assert (await read(hass))[-1]["sum"] == pytest.approx(expected)

    # Une courbe ou un jour momentanément absent n'efface pas l'existant.
    portal.curve_days = []
    del portal.daily[today - timedelta(days=5)]
    await refresh(hass, entry)
    assert (await read(hass))[-1]["sum"] == pytest.approx(expected)


async def test_tempo_hours_replace_daily_total(hass, entry, portal, today):
    portal.slots = ("BUHP", "BUHC")
    portal.daily = {today - timedelta(days=n): (16, 8) for n in range(60, 0, -1)}
    await setup(hass, entry)
    peak = f"{DOMAIN}:17000000000001_buhp"
    assert len([r for r in await read(hass, peak) if r["state"]]) == 60

    # La courbe arrive ensuite : le détail remplace le total, sans l'ajouter.
    day = today - timedelta(days=3)
    portal.curve_days = [day]
    await refresh(hass, entry)
    rows = await read(hass, peak)
    start = api.day_start(day).timestamp()
    end = api.day_start(day + timedelta(days=1)).timestamp()
    used = [r for r in rows if start <= r["start"] < end and r["state"]]
    assert [r["state"] for r in used] == [1] * 16
    assert rows[-1]["sum"] == 60 * 16


async def test_production(hass, entry, portal, today):
    portal.daily = {today - timedelta(days=n): (10, 6) for n in range(3, 0, -1)}
    portal.ignore_groups = True
    await setup(hass, entry)
    production = f"{DOMAIN}:17000000000001_production"
    assert await read(hass, production) == []

    # La production apparaît après coup : capteurs et historique complet.
    portal.ignore_groups = False
    portal.production = {today - timedelta(days=n): (4, 1) for n in range(90, 0, -1)}
    await refresh(hass, entry)
    assert (await read(hass, production))[-1]["sum"] == 450
    assert (await read(hass))[-1]["sum"] == 48
    assert state(hass, "production_last_day_energy") == "5.0"
    assert state(hass, "production_index_hp") is not None


async def test_optional_data_failure_does_not_block(hass, entry, portal, today):
    portal.daily = {today - timedelta(days=1): (12, 6)}
    portal.optional_status = 500
    await setup(hass, entry)
    assert (await read(hass))[-1]["sum"] == 18
    assert state(hass, "curve_collection") == "unknown"
    assert float(state(hass, "max_power")) == 8250


async def test_outage_keeps_data(hass, entry, portal, today):
    portal.daily = {today - timedelta(days=1): (10, 6)}
    await setup(hass, entry)
    before = await read(hass)
    portal.curve_status = 503
    await entry.runtime_data.async_refresh()
    await async_wait_recording_done(hass)
    assert not entry.runtime_data.last_update_success
    assert await read(hass) == before


async def test_account_without_data(hass, entry, portal):
    await setup(hass, entry)
    assert await read(hass) == []


async def test_config_flow(recorder_mock, hass, portal):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**LOGIN, CONF_PASSWORD: "faux"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["reason"] == "already_configured"


async def test_wrong_password_starts_reauth(hass, entry, portal):
    hass.config_entries.async_update_entry(entry, data={**LOGIN, CONF_PASSWORD: "x"})
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = hass.config_entries.flow.async_progress()
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_PASSWORD: PASSWORD}
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
