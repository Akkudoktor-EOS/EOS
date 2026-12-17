"""Shared test helpers (nrgkick); no tests are defined here."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from custom_components.eos_energiezentrale.energy.control.drivers import WALLBOX_DRIVERS


class API(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.info = {"general":{"model_type":"NRGkick Gen2","rated_current":32},
                     "connector":{"phase_count":3,"max_current":32},"grid":{"phases":7,"voltage":230}}
        self.control = {"current_set":6.,"charge_pause":1,"phase_count":3,"energy_limit":12345}
        self.values = {"general":{"status":2,"charge_permitted":0,"relay_state":0,
                                  "error_code":0,"rcd_trigger":0},"powerflow":{"total_active_power":0.}}
        self.writes, self.requests = [], []
        self.ignore = set()
        # Settings the device takes over only later, as with a phase switch: kept in
        # ``deferred`` until a test applies them.
        self.delayed, self.deferred = set(), {}
        self.fail = set()
        self.authorization = None
        self.redirect = False
        self.invalid_json = False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        target = urlsplit(self.path)
        self.server.requests.append(self.path)
        if self.server.authorization and self.headers.get("Authorization") != self.server.authorization:
            self.send_error(401)
            return
        if self.server.redirect:
            self.send_response(302)
            self.send_header("Location", "/trap")
            self.end_headers()
            return
        if target.path in self.server.fail:
            self.send_error(500)
            return
        if target.path == "/control":
            changes = {key:values[0] for key,values in parse_qs(target.query).items()}
            if changes:
                self.server.writes.append(changes)
                for key,value in changes.items():
                    value = float(value) if key == "current_set" else int(value)
                    if key in self.server.delayed:
                        self.server.deferred[key] = value
                    elif key not in self.server.ignore:
                        self.server.control[key] = value
            body = self.server.control
        elif target.path == "/info":
            body = self.server.info
        elif target.path == "/values":
            body = self.server.values
        else:
            self.send_error(404)
            return
        data = b"bad json" if self.server.invalid_json else json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def api(**parameters):
    with API() as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval":.01}, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        driver = WALLBOX_DRIVERS['nrgkick_local'](None,{"url":url,**parameters})
        try:
            yield driver,server
        finally:
            server.shutdown()
            thread.join(timeout=2)
