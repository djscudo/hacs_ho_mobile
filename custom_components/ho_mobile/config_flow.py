import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, OptionsFlow, CONN_CLASS_CLOUD_POLL
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from .const import DOMAIN, CONF_PHONE_NUMBER, CONF_PASSWORD, CONF_EMAIL, CONF_OTP, CONF_COOKIES
from .ho_mobile import HoMobileAuthError, HoMobileTwoFactorSetupError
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


class HoMobileLoginMixin:
    """Accesso in due passaggi (credenziali e codice SMS), comune a tutti i flussi"""

    _device = None
    _data = None
    _otp_accepted = False

    async def _async_start_login(self, user_input):
        """Verifica le credenziali e fa inviare il codice SMS. Ritorna gli errori"""

        email = (user_input.get(CONF_EMAIL) or "").strip()
        phone_number = (user_input.get(CONF_PHONE_NUMBER) or "").replace(" ", "")
        password = user_input[CONF_PASSWORD]

        if not email and not phone_number:
            return {"base": "missing_input"}

        device = HoMobileDevice(params={
            CONF_EMAIL: email,
            CONF_PHONE_NUMBER: phone_number,
            CONF_PASSWORD: password
        })

        try:
            await device.login()
            await device.send_otp()
        except HoMobileAuthError as err:
            _LOGGER.warning("Login failed: %s", err)
            return {"base": "invalid_auth"}
        except HoMobileTwoFactorSetupError as err:
            _LOGGER.warning("Login failed: %s", err)
            return {"base": "two_factor_not_configured"}
        except Exception:
            _LOGGER.exception("Login failed")
            return {"base": "cannot_connect"}

        # Se l'utente ha indicato solo l'email, il numero e' quello ricavato dal login:
        # va salvato perche' identifica il dispositivo e i sensori
        self._data = {
            CONF_PHONE_NUMBER: device.phone_number,
            CONF_PASSWORD: password
        }
        if email:
            self._data[CONF_EMAIL] = email

        self._device = device
        self._otp_accepted = False
        return {}

    async def async_step_otp(self, user_input=None):
        """Secondo passaggio: richiedi il codice ricevuto via SMS"""
        errors = {}

        if user_input is not None:
            try:
                # Un codice vale una volta sola: se e' gia' stato accettato si riprova solo la lettura dei dati
                if not self._otp_accepted:
                    await self._device.check_otp(user_input[CONF_OTP].strip())
                    self._otp_accepted = True
                await self._device.fetch_data()
            except HoMobileAuthError as err:
                _LOGGER.warning("SMS verification failed: %s", err)
                errors["base"] = "cannot_connect" if self._otp_accepted else "invalid_otp"
            except Exception:
                _LOGGER.exception("Unable to read data")
                errors["base"] = "cannot_connect"
            else:
                return await self._async_login_completed({**self._data, CONF_COOKIES: self._device.cookies})

        return self.async_show_form(
            step_id="otp",
            data_schema=vol.Schema({vol.Required(CONF_OTP): cv.string}),
            errors=errors
        )

    async def _async_login_completed(self, data):
        """Salva i dati del nuovo accesso"""
        raise NotImplementedError


class HoMobileConfigFlow(HoMobileLoginMixin, ConfigFlow, domain=DOMAIN):
    """Gestisce il flusso di configurazione per la SIM Ho-Mobile"""

    VERSION = 1
    CONNECTION_CLASS = CONN_CLASS_CLOUD_POLL

    _reauth_entry = None

    async def async_step_user(self, user_input=None):
        """Primo passo: richiedi email e/o numero di telefono e la password dell'account"""
        errors = {}

        if user_input is not None:
            errors = await self._async_start_login(user_input)
            if not errors:
                return await self.async_step_otp()

        # Se non ci sono input o ci sono errori, mostra il form
        return self.async_show_form(
            step_id="user",
            data_schema=_get_schema(user_input or {}),
            errors=errors
        )

    async def async_step_reauth(self, entry_data):
        """Avviato da Home Assistant quando la sessione scade"""
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Conferma la password: l'SMS parte solo quando l'utente invia il form"""
        errors = {}
        entry = self._reauth_entry

        if user_input is not None:
            errors = await self._async_start_login({**entry.data, **user_input})
            if not errors:
                return await self.async_step_otp()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({
                vol.Required(CONF_PASSWORD, default=entry.data[CONF_PASSWORD]): cv.string
            }),
            errors=errors
        )

    async def _async_login_completed(self, data):
        if self._reauth_entry is not None:
            return self.async_update_reload_and_abort(self._reauth_entry, data=data, reason="reauth_successful")
        return self.async_create_entry(title=await self._device.get_title(), data=data)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return HoMobileOptionsFlow(config_entry)


class HoMobileOptionsFlow(HoMobileLoginMixin, OptionsFlow):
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
            errors = await self._async_start_login(user_input)
            if not errors:
                return await self.async_step_otp()

        return self.async_show_form(
            step_id="user",
            data_schema=_get_schema(user_input or self._entry.data),
            errors=errors
        )

    async def _async_login_completed(self, data):
        self.hass.config_entries.async_update_entry(self._entry, data=data)
        self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
        return self.async_create_entry(title="", data=None)
