"""Intégration Geredis Linky."""

from __future__ import annotations

from aiohttp import CookieJar

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import GeredisClient
from .coordinator import GeredisConfigEntry, GeredisCoordinator

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: GeredisConfigEntry) -> bool:
    """Configurer un compte Geredis."""
    client = GeredisClient(
        async_create_clientsession(hass, cookie_jar=CookieJar(quote_cookie=False)),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    coordinator = GeredisCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GeredisConfigEntry) -> bool:
    """Décharger un compte Geredis."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
