import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, OptionsFlow, CONN_CLASS_CLOUD_POLL
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from .const import DOMAIN, CONF_PHONE_NUMBER, CONF_PASSWORD, CONF_EMAIL
from .ho_mobile import HoMobileAuthError
from .ho_mobile_device import HoMobileDevice

import logging
_LOGGER = logging.getLogger(__name__)


def _get_schema(values):
    """Form con email e numero di telefono facoltativi (ne serve almeno uno)"""

    # suggested_value (e non default) permette all'utente di svuotare il campo
    def optional(key):
        return vol.Optional(key, description={"suggested_value": values.get(key)})

    return vol.Schema({
        optional(CONF_EMAIL): cv.string,
        optional(CONF_PHONE_NUMBER): cv.string,
        vol.Required(CONF_PASSWORD, default=values.get(CONF_PASSWORD, vol.UNDEFINED)): cv.string,
    })


async def _async_validate(user_input):
    """Prova il login. Ritorna (dati da salvare, titolo, errori)"""

    email = (user_input.get(CONF_EMAIL) or "").strip()
    phone_number = (user_input.get(CONF_PHONE_NUMBER) or "").replace(" ", "")
    password = user_input[CONF_PASSWORD]

    if not email and not phone_number:
        return None, None, {"base": "missing_input"}

    device = HoMobileDevice(params={
        CONF_EMAIL: email,
        CONF_PHONE_NUMBER: phone_number,
        CONF_PASSWORD: password
    })

    try:
        if not await device.test_connection():
            return None, None, {"base": "cannot_connect"}
    except HoMobileAuthError as err:
        _LOGGER.warning("Login failed: %s", err)
        return None, None, {"base": "invalid_auth"}
    except Exception:
        _LOGGER.exception("Connection test failed")
        return None, None, {"base": "cannot_connect"}

    # Se l'utente ha indicato solo l'email, il numero e' quello ricavato dal login:
    # va salvato perche' identifica il dispositivo e i sensori
    data = {
        CONF_PHONE_NUMBER: device.phone_number,
        CONF_PASSWORD: password
    }
    if email:
        data[CONF_EMAIL] = email

    return data, await device.get_title(), {}


class HoMobileConfigFlow(ConfigFlow, domain=DOMAIN):
    """Gestisce il flusso di configurazione per la SIM Ho-Mobile"""

    VERSION = 1
    CONNECTION_CLASS = CONN_CLASS_CLOUD_POLL

    async def async_step_user(self, user_input=None):
        """Primo passo: richiedi email e/o numero di telefono e la password dell'account"""
        errors = {}

        if user_input is not None:
            data, title, errors = await _async_validate(user_input)
            if not errors:
                return self.async_create_entry(title=title, data=data)

        # Se non ci sono input o ci sono errori, mostra il form
        return self.async_show_form(
            step_id="user",
            data_schema=_get_schema(user_input or {}),
            errors=errors
        )

    async def async_step_reauth(self, entry_data):
        """Avviato da Home Assistant quando il login viene rifiutato"""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Richiedi la nuova password"""
        errors = {}
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])

        if user_input is not None:
            data, _, errors = await _async_validate({**entry.data, **user_input})
            if not errors:
                return self.async_update_reload_and_abort(entry, data=data, reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): cv.string}),
            errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return HoMobileOptionsFlow(config_entry)


class HoMobileOptionsFlow(OptionsFlow):
    """Modifica delle credenziali della SIM Ho-Mobile"""

    def __init__(self, config_entry):
        # self.config_entry e' in sola lettura nelle versioni recenti di Home Assistant
        self._entry = config_entry

    async def async_step_init(self, user_input=None):
        """Gestisci le opzioni aggiuntive."""
        return await self.async_step_user()

    async def async_step_user(self, user_input=None):
        """Mostra il form delle opzioni."""
        errors = {}

        if user_input is not None:
            data, _, errors = await _async_validate(user_input)
            if not errors:
                self.hass.config_entries.async_update_entry(self._entry, data=data)
                self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
                return self.async_create_entry(title="", data=None)

        return self.async_show_form(
            step_id="user",
            data_schema=_get_schema(user_input or self._entry.data),
            errors=errors
        )
