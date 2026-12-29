"""Configuration de l'intégration depuis l'interface."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from aiohttp import CookieJar
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import GeredisAccountError, GeredisAuthError, GeredisClient, GeredisError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)
USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): PASSWORD,
    }
)
REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD})


class GeredisConfigFlow(ConfigFlow, domain=DOMAIN):
    """Assistant de configuration."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Demander les identifiants du portail."""
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip().lower()
            await self.async_set_unique_id(username)
            self._abort_if_unique_id_configured()
            data = {
                CONF_USERNAME: username,
                CONF_PASSWORD: user_input[CONF_PASSWORD],
            }
            if not (errors := await self._validate(data)):
                return self.async_create_entry(title="Geredis Linky", data=data)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA,
                {CONF_USERNAME: (user_input or {}).get(CONF_USERNAME)},
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Démarrer la mise à jour du mot de passe."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Demander le nouveau mot de passe."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            if not (errors := await self._validate(data)):
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders={CONF_USERNAME: entry.data[CONF_USERNAME]},
            errors=errors,
        )

    async def _validate(self, data: Mapping[str, Any]) -> dict[str, str]:
        """Essayer les identifiants et renvoyer les erreurs du formulaire."""
        session = async_create_clientsession(
            self.hass, cookie_jar=CookieJar(quote_cookie=False)
        )
        client = GeredisClient(session, data[CONF_USERNAME], data[CONF_PASSWORD])
        try:
            meters = await client.get_meters()
        except GeredisAccountError:
            return {"base": "account_action_required"}
        except GeredisAuthError:
            return {"base": "invalid_auth"}
        except GeredisError as err:
            _LOGGER.warning("Connexion au portail impossible : %s", err)
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Erreur inattendue")
            return {"base": "unknown"}
        return {} if meters else {"base": "no_meter"}
