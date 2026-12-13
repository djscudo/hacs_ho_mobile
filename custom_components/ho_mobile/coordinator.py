"""Example integration using DataUpdateCoordinator."""

from datetime import timedelta
import asyncio
import logging

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .ho_mobile import HoMobileError, HoMobileAuthError

from .const import CONF_COOKIES, DOMAIN, UPDATE_INTERVAL_S

_LOGGER = logging.getLogger(__name__)


class HoMobileCoordinator(DataUpdateCoordinator):

    def __init__(self, hass, device):
        super().__init__(
            hass,
            _LOGGER,
            # Name of the data. For logging purposes.
            name=DOMAIN,
            # Polling interval. Will only be polled if there are subscribers.
            update_interval=timedelta(seconds=UPDATE_INTERVAL_S),
            # Set always_update to `False` if the data returned from the
            # api can be compared via `__eq__` to avoid duplicate updates
            # being dispatched to listeners
            always_update=True
        )
        self._device = device

    @property
    def device(self):
        return self._device

    async def _async_update_data(self):
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """
        try:
            # Limite complessivo: ognuna delle richieste ha gia' un proprio timeout di 10 secondi.
            # Note: asyncio.TimeoutError and aiohttp.ClientError are already
            # handled by the data update coordinator.
            async with asyncio.timeout(60):
                # Grab active context variables to limit data required to be fetched from API
                # Note: using context is not required if there is no need or ability to limit
                # data retrieved from API.
                data = await self.device.fetch_data()

            self._save_cookies()
            return data
        except HoMobileAuthError as err:
            # Raising ConfigEntryAuthFailed will cancel future updates
            # and start a config flow with SOURCE_REAUTH (async_step_reauth)
            raise ConfigEntryAuthFailed(str(err)) from err
        except HoMobileError as err:
            raise UpdateFailed(f"{err}")

    def _save_cookies(self):
        """Salva i cookie aggiornati, per non richiedere un nuovo SMS dopo un riavvio"""
        entry = self.config_entry
        cookies = self.device.cookies
        if entry is not None and entry.data.get(CONF_COOKIES) != cookies:
            self.hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_COOKIES: cookies})
