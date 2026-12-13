import asyncio
import aiohttp
import time
from datetime import datetime
from http.cookies import SimpleCookie
from yarl import URL
from .const import (
    CONF_PHONE_NUMBER,
    CONF_PASSWORD,
    CONF_EMAIL,
    CONF_COOKIES,
    SENSOR_THRESHOLD,
    SENSOR_RESIDUAL,
    SENSOR_RENEWAL
)

# ----------------------------------------------------------------------------------------------------------------------
#
# Ho Mobile
#
# L'accesso avviene in due passaggi, come sul sito:
#   1. login() con email (o numero di telefono) e password, poi send_otp() per ricevere il codice via SMS
#   2. check_otp() con il codice ricevuto
# Da quel momento fetch_data() riusa i cookie della sessione, senza rifare il login. Quando la sessione scade
# viene sollevato HoMobileAuthError: serve un nuovo accesso da parte dell'utente.
#
# ----------------------------------------------------------------------------------------------------------------------

class HoMobile:

    # Minimo tempo che deve trascorre tra due interrogazioni successive al cloud
    MIN_INTERVAL_S = 2

    # Timeout di ogni singola richiesta
    REQUEST_TIMEOUT_S = 10

    BASE_URL = "https://www.ho-mobile.it/"
    COOKIE_DOMAIN = "ho-mobile.it"

    def __init__(
        self,
        params = {}
    ):
        self._phone_number = params.get(CONF_PHONE_NUMBER) or None
        self._password = params.get(CONF_PASSWORD)
        self._email = params.get(CONF_EMAIL) or None

        # Il login avviene con l'email oppure con il numero di telefono, mai con entrambi (come sul sito).
        # Se sono presenti entrambi, si accede con l'email e il numero indica la SIM da leggere.
        self._login_phone_number = None if self._email else self._phone_number

        self._session = None
        self._cookies = dict(params.get(CONF_COOKIES) or {})
        self._last_update_timestamp = None

        self._otp_order_id = None
        self._sim_data = None

    @property
    def phone_number(self):
        return self._phone_number

    @property
    def email(self):
        return self._email

    @property
    def cookies(self):
        """ Cookie della sessione, da salvare per riusarla dopo un riavvio """
        return dict(self._cookies)

    def debug(self, msg):
        print(msg)

    def info(self, msg):
        print(msg)

    def warning(self, msg):
        print(msg)

    def error(self, msg):
        print(msg)

    # ------------------------------------------------------------------------------------------------------------------
    # Accesso in due passaggi
    # ------------------------------------------------------------------------------------------------------------------

    async def login(self):
        """ Primo passaggio: verifica le credenziali """

        # Sessione nuova: i vecchi cookie non servono piu'
        self._cookies = {}

        try:
            await self._request("GET", "", 100)

            account = await self._request("POST", "leanfe/restAPI/LoginService/checkAccount", 200, {
                "email": self._email,
                "phoneNumber": self._login_phone_number,
                "channel": "WEB"
            })
            error = self._get_operation_error(account)
            if error is not None:
                raise HoMobileAuthError(f"Account check failed - {error}", 203)

            login = await self._request("POST", "leanfe/restAPI/LoginService/login", 300, {
                "accountId": account.get("accountId"),
                "email": self._email,
                "phoneNumber": self._login_phone_number,
                "password": self._password,
                "channel": "WEB",
                "isRememberMe": False
            })
            error = self._get_operation_error(login)
            if error is not None:
                raise HoMobileAuthError(f"Login failed - {error}", 303)
        finally:
            await self._async_close_session()

        numbers = [item for item in login.get("customerPhoneNumberList") or [] if item.get("phoneNumber")]
        if not numbers:
            raise HoMobileError("No phone number associated with this account", 304)

        # Al primo accesso l'invio del codice attiverebbe la verifica in due passaggi sull'account:
        # e' una scelta che l'utente deve fare sul sito
        if not login.get("is2Fa"):
            raise HoMobileTwoFactorSetupError("Two-factor authentication is not set up for this account", 305)

        # Il codice viene inviato al numero principale
        primary = next((item for item in numbers if item.get("primary")), numbers[0])
        self._otp_order_id = primary.get("orderId")

        # Se non e' noto il numero della SIM da leggere, usa il primo tra quelli associati all'account
        if self._phone_number is None:
            self._phone_number = str(numbers[0]["phoneNumber"])

        self.debug("Login successful, waiting for the SMS code")

    async def send_otp(self):
        """ Invia il codice via SMS """
        try:
            response = await self._request("POST", "leanfe/login/sendOtp", 600, {
                "channel": "WEB",
                "orderId": self._otp_order_id
            })
        finally:
            await self._async_close_session()

        error = self._get_operation_error(response)
        if error is not None:
            raise HoMobileError(f"SMS code not sent - {error}", 603)

    async def check_otp(self, otp):
        """ Secondo passaggio: verifica il codice ricevuto via SMS """
        try:
            response = await self._request("POST", "leanfe/login/checkOtp", 700, {
                "channel": "WEB",
                "otp": otp
            })
        finally:
            await self._async_close_session()

        error = self._get_operation_error(response)
        if error is not None:
            raise HoMobileAuthError(f"SMS code rejected - {error}", 703)

        self.debug("SMS code accepted")

    # ------------------------------------------------------------------------------------------------------------------
    # Lettura dei dati
    # ------------------------------------------------------------------------------------------------------------------

    async def fetch_data(self):

        if self._last_update_timestamp is None or time.time() > self._last_update_timestamp + self.MIN_INTERVAL_S:

            if not self._cookies:
                raise HoMobileAuthError("No active session: a new login is required", 800)

            try:
                product_id = await self._get_product_id()
                self._sim_data = await self._get_counters(product_id)
            finally:
                await self._async_close_session()

            self._last_update_timestamp = time.time()

        return self._sim_data

    async def _get_product_id(self):

        response = await self._request(
            "POST", "leanfe/restAPI/CatalogInfoactivationService/getCatalogInfoactivation", 400, {
                "channel": "WEB",
                "phoneNumber": self._phone_number
            }
        )

        try:
            return response['activeOffer']['productList'][0]['productId']
        except (KeyError, IndexError, TypeError) as err:
            raise HoMobileError(f"No active offer found - {self._get_operation_error(response)}", 403) from err

    async def _get_counters(self, product_id):

        response = await self._request("POST", "leanfe/restAPI/CountersService/getCounters", 500, {
            "channel": "WEB",
            "phoneNumber": self._phone_number,
            "productId": product_id
        })

        residual = None
        threshold = None

        try:
            counters = response['countersList'][0]

            for item in counters['countersDetailsList']:
                if item['residualUnit'] in ['GB', 'MB']:
                    # M/Gbyte residui e totali
                    residual = item['residual']
                    threshold = item['threshold']

            # Unix Timestamp in millisecondi (ad es. 1698184800000)
            renewal = datetime.fromtimestamp(counters['productNextRenewalDate'] / 1000).date()
        except (KeyError, IndexError, TypeError) as err:
            raise HoMobileError(f"No counters found - {self._get_operation_error(response)}", 504) from err

        if residual is None or threshold is None:
            raise HoMobileError(f"Residual: {residual}, Threshold: {threshold}, Renewal: {renewal}", 503)

        data = {
            SENSOR_THRESHOLD: threshold,
            SENSOR_RESIDUAL: residual,
            SENSOR_RENEWAL: renewal
        }
        self.debug(f"Data retrieved: {data}")
        return data

    # ------------------------------------------------------------------------------------------------------------------
    # Richieste e sessione
    # ------------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _get_operation_error(response_json):
        """ Il servizio risponde HTTP 200 anche in caso di errore: l'esito e' in operationStatus """
        operation_status = response_json.get("operationStatus") or {}
        if operation_status.get("status") == "OK":
            return None
        return (f"errorCode: {operation_status.get('errorCode')} - "
                f"diagnostic: {operation_status.get('diagnostic')}")

    async def _request(self, method, path, code, json=None):
        """
        Esegue una richiesta. Ritorna il JSON della risposta (None per le GET).
        Codici di errore: code = timeout, code + 1 = connessione, code + 2 = risposta HTTP non valida
        """
        url = self.BASE_URL + path

        try:
            async with asyncio.timeout(self.REQUEST_TIMEOUT_S):
                self._init_session()
                async with self._session.request(
                    method, url, json=json, headers={"Referer": self.BASE_URL}
                ) as response:
                    if response.status in (401, 403):
                        raise HoMobileAuthError(f"Access denied {url}: {response.status}", code + 2)
                    if response.status != 200:
                        raise HoMobileError(f"Request error {url}: {response.status}", code + 2)
                    return await response.json() if method == "POST" else None
        except (aiohttp.ClientError, ValueError) as err:
            raise HoMobileError(f"Connection error {url}: {err}", code + 1) from err
        except asyncio.TimeoutError as err:
            raise HoMobileError(f"Connection timeout {url}", code) from err

    def _init_session(self):
        """ Apre la sessione, ripristinando i cookie salvati """
        if self._session is None:
            # quote_cookie=False: i valori vanno rimandati esattamente come sono stati ricevuti
            jar = aiohttp.CookieJar(quote_cookie=False)
            saved = SimpleCookie()
            for name, value in self._cookies.items():
                saved[name] = value
                saved[name]["domain"] = self.COOKIE_DOMAIN
                saved[name]["path"] = "/"
            jar.update_cookies(saved, URL(self.BASE_URL))
            self._session = aiohttp.ClientSession(cookie_jar=jar)

    async def _async_close_session(self):
        """ Chiude la sessione, conservandone i cookie """
        if self._session:
            cookies = self._session.cookie_jar.filter_cookies(URL(self.BASE_URL + "leanfe/restAPI/"))
            self._cookies = {name: morsel.value for name, morsel in cookies.items()}
            await self._session.close()
            self._session = None


class HoMobileAuthError(Exception):
    """Eccezione personalizzata che accetta un messaggio e un codice di errore."""

    def __init__(self, message, code):
        # Chiama il costruttore della classe base (Exception) con il messaggio di errore
        super().__init__(message)
        self.code = code

    def __str__(self):
        # Ritorna una rappresentazione stringa dell'errore, includendo il codice
        return f"[Ho-mobile Authentication Error {self.code}]: {self.args[0]}"


class HoMobileError(Exception):
    """Eccezione personalizzata che accetta un messaggio e un codice di errore."""

    def __init__(self, message, code):
        # Chiama il costruttore della classe base (Exception) con il messaggio di errore
        super().__init__(message)
        self.code = code

    def __str__(self):
        # Ritorna una rappresentazione stringa dell'errore, includendo il codice
        return f"[Ho-mobile Error {self.code}]: {self.args[0]}"


class HoMobileTwoFactorSetupError(HoMobileError):
    """La verifica in due passaggi non e' ancora stata attivata sull'account"""
