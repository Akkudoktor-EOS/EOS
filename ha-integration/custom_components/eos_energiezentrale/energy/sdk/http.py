"""Bounded HTTP transport: no redirects, response size limit and a total deadline per peer."""
from contextlib import contextmanager
import json
import logging
from threading import Lock, RLock, Thread
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from weakref import WeakValueDictionary


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class RequestDeadline:
    """Bound a complete HTTP exchange, including DNS, slow headers and bodies.

    Socket timeouts only limit inactivity: a peer sending a byte shortly before
    each timeout could otherwise hold a poll and the control lock for hours.
    urllib offers no per-receive deadline (unlike the Modbus client), so the
    exchange runs in a daemon worker and the caller fails after the deadline.
    Abandoned exchanges are counted per peer: once ``open_limit`` are still
    open, further requests fail fast instead of accumulating workers. Inside
    ``priority()`` one additional exchange is allowed, so a stop request is
    still sent while an abandoned poll is open.
    """

    def __init__(self, name, open_limit=1):
        self.name = name
        self.open_limit = open_limit
        self._abandoned = []
        self._guard = Lock()
        self._priority = 0

    @property
    def open_exchanges(self):
        with self._guard:
            self._abandoned = [worker for worker in self._abandoned if worker.is_alive()]
            return len(self._abandoned)

    @contextmanager
    def priority(self):
        with self._guard:
            self._priority += 1
        try:
            yield
        finally:
            with self._guard:
                self._priority -= 1

    def run(self, function, seconds):
        with self._guard:
            self._abandoned = [worker for worker in self._abandoned if worker.is_alive()]
            if len(self._abandoned) >= self.open_limit + (1 if self._priority else 0):
                raise TimeoutError("Previous request is still open")
        outcome = {}

        def exchange():
            try:
                outcome["value"] = function()
            except BaseException as error:  # Re-raised in the calling thread.
                outcome["error"] = error

        worker = Thread(target=exchange, name=self.name, daemon=True)
        worker.start()
        worker.join(max(0, seconds))
        if worker.is_alive():
            with self._guard:
                self._abandoned.append(worker)
            raise TimeoutError("Request exceeded its total deadline")
        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]


OPENER = build_opener(NoRedirect())
MAX_RESPONSE = 8_000_000
BACKEND_DEADLINE_S = 30  # Minimum total EOS/InfluxDB/Fronius Solar API exchange time.
BACKEND_TIMEOUT_S = 5  # Socket inactivity for InfluxDB and the Fronius Solar API.


_configuration_locks = WeakValueDictionary()
_configuration_locks_guard = Lock()
_backend_deadlines = {}
_backend_deadlines_guard = Lock()
_backend_timeouts = {}
_LOGGER = logging.getLogger(__name__)


def configuration_lock(url):
    """Share a lock between clients addressing the same EOS instance."""
    parsed = urlsplit(url)
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    key = (parsed.scheme.lower(), parsed.hostname.lower(), port)
    with _configuration_locks_guard:
        lock = _configuration_locks.get(key)
        if lock is None:
            lock = RLock()
            _configuration_locks[key] = lock
        return lock


def _peer(url):
    parsed = urlsplit(url)
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    return (parsed.scheme.lower(), (parsed.hostname or "").lower(), port)


def set_backend_timeout(url, seconds):
    """Socket inactivity timeout for every request to this peer (the configured EOS)."""
    with _backend_deadlines_guard:
        _backend_timeouts[_peer(url)] = seconds


def backend_timeout(url):
    with _backend_deadlines_guard:
        return _backend_timeouts.get(_peer(url), BACKEND_TIMEOUT_S)


def backend_deadline(url):
    """One deadline per backend peer: an abandoned exchange (possibly a
    configuration write) blocks further requests to that peer until it ends."""
    with _backend_deadlines_guard:
        return _backend_deadlines.setdefault(_peer(url), RequestDeadline("eos-backend-request"))


def base_url(value):
    if not isinstance(value, str) or any(c.isspace() for c in value):
        raise ValueError("Ungültige API-Adresse")
    url = urlsplit(value)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
            or url.query or url.fragment or url.path not in {"", "/"}):
        raise ValueError("API-Adresse muss aus Schema, Host und optional Port bestehen")
    _ = url.port
    return value.rstrip("/")


def request(url, *, method="GET", payload=None, headers=None, timeout=None):
    headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if payload is not None:
        data = json.dumps(payload, allow_nan=False).encode()
        headers["Content-Type"] = "application/json"
    operation = {'/v1/config':'eos_config', '/v1/config/devices/batteries':'eos_battery_config',
        '/v1/config/devices/electric_vehicles':'eos_vehicle_config', '/v1/energy-management/plan':'eos_plan', '/v1/energy-management/run':'eos_run',
        '/v1/config/devices/home_appliances':'eos_appliance_config', '/v1/config/devices/max_home_appliances':'eos_appliance_config',
        '/v1/energy-management/optimization/solution/OHMRAKEL42':'eos_solution_native',
        '/v1/energy-management/optimization/solution':'eos_solution_curves',
        '/v1/energy-management/optimization/solution/GENETIC':'eos_solution', '/v1/health':'eos_health',
        '/v1/measurement/keys':'eos_measurement_keys', '/v1/measurement/value':'eos_measurement',
        '/v1/prediction/series':'eos_prediction_series', '/v1/prediction/overview':'eos_forecast_overview',
        '/query':'influx_history'}.get(urlsplit(url).path, 'eos_profile' if urlsplit(url).path.startswith('/v1/profile') else 'http')
    if timeout is None:
        timeout = backend_timeout(url)
    verb = method if method in {'GET','PUT','POST','PATCH','DELETE'} else 'HTTP'
    started = monotonic()
    _LOGGER.debug('Backend request started: operation=%s method=%s', operation, verb)
    try:
        def exchange():
            with OPENER.open(Request(url, data=data, headers=headers, method=method), timeout=timeout) as response:
                return response.read(MAX_RESPONSE + 1)
        # A longer inactivity timeout (EOS) extends the total time for connect and response.
        body = backend_deadline(url).run(exchange, BACKEND_DEADLINE_S + 2 * max(0, timeout - BACKEND_TIMEOUT_S))
        if len(body) > MAX_RESPONSE:
            raise ValueError("Antwort zu groß")
        result = json.loads(body)
    except Exception as error:
        _LOGGER.debug('Backend request failed: operation=%s exception=%s elapsed_ms=%d',
                      operation, type(error).__name__, (monotonic()-started)*1000)
        raise
    _LOGGER.debug('Backend request completed: operation=%s elapsed_ms=%d', operation, (monotonic()-started)*1000)
    return result
