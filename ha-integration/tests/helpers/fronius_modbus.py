"""Shared test helpers (fronius_modbus); no tests are defined here."""
from contextlib import contextmanager
import socketserver
import struct
from threading import Thread
from unittest.mock import patch

from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS

from helpers.common import NOW


def receive(connection, count):
    result = b""
    while len(result) < count:
        chunk = connection.recv(count - len(result))
        if not chunk:
            raise ConnectionError("Incomplete test request")
        result += chunk
    return result


class Inverter(socketserver.ThreadingMixIn, socketserver.TCPServer):
    # Kept client connections must not block other clients of the same test device.
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, model_address):
        super().__init__(("127.0.0.1", 0), Request)
        self.registers = {40000: 0x5375, 40001: 0x6E53,
                          40002: 1, 40003: 65,
                          40069: 160, 40070: 88,
                          40159: 113, 40160: 60,
                          40221: 999, 40222: model_address - 40223,
                          model_address: 124, model_address + 1: 24,
                          model_address + 26: 65535, model_address + 27: 0}
        self.mppt = 40069
        self.base = model_address + 2
        manufacturer = b"Fronius".ljust(32, b"\0")
        self.registers.update({40004 + index: value for index, value in enumerate(struct.unpack(">16H", manufacturer))})
        self.registers.update({self.base + index: 0 for index in range(24)})
        self.registers.update({self.base: 5000, self.base + 23: 65534,
                               self.base + 6: 5500, self.base + 20: 65534})
        self.registers.update({40071 + index: 0 for index in range(88)})
        self.registers[40077] = 4
        self.registers[40181], self.registers[40182] = struct.unpack('>HH', struct.pack('>f', 500.))
        for index in range(4):
            start = 40079 + index * 20
            self.registers[start] = index + 1
            self.registers[start + 11] = (900, 1100, 1500, 0)[index]
        self.writes = []
        self.reject = False
        self.ignore_writes = False
        # A device that applies a written value only after this many further reads.
        self.apply_after_reads = 0
        self.pending = []
        self.meters = {200: {40000:0x5375,40001:0x6E53,40002:1,40003:65,
                            40069:203,40070:105,40087:1000,40091:0}}
        self.read_units = []
        self.requests = []
        self.connections = 0
        # Close the connection instead of answering after this many requests (idle close).
        self.drop_after_requests = None


class Request(socketserver.BaseRequestHandler):
    def handle(self):
        # Like a real Modbus server, one connection serves requests until the client closes it.
        self.server.connections += 1
        self.request.settimeout(1)
        while True:
            try:
                header = self.request.recv(7)
            except OSError:
                return
            if not header:
                return
            if self.server.drop_after_requests is not None:
                self.server.drop_after_requests -= 1
                if self.server.drop_after_requests < 0:
                    self.server.drop_after_requests = None
                    return
            self.answer(header + receive(self.request, 7 - len(header)) if len(header) < 7 else header)

    def answer(self, header):
        transaction, protocol, length, unit = struct.unpack(">HHHB", header)
        request = receive(self.request, length - 1)
        function = request[0]
        address, count = struct.unpack(">HH", request[1:5])
        self.server.requests.append((function,unit,address,count))
        self.server.read_units.append(unit)
        registers = self.server.registers if unit == 1 else self.server.meters.get(unit, {})
        if self.server.reject:
            pdu = bytes([function | 128, 3])
        elif function == 3:
            for item in list(self.server.pending):
                item[0] -= 1
                if item[0] < 0:
                    self.server.registers.update(item[1])
                    self.server.pending.remove(item)
            words = [registers.get(address + offset, 0) for offset in range(count)]
            pdu = bytes([3, count * 2]) + struct.pack(">" + "H" * count, *words)
        else:
            assert function == 16 and request[5] == count * 2
            values = list(struct.unpack(">" + "H" * count, request[6:]))
            self.server.writes.append((address, values))
            update = {address + index: value for index, value in enumerate(values)}
            if self.server.apply_after_reads:
                self.server.pending.append([self.server.apply_after_reads, update])
            elif not self.server.ignore_writes:
                self.server.registers.update(update)
            pdu = bytes([16]) + request[1:5]
        response = struct.pack(">HHHB", transaction, protocol, len(pdu) + 1, unit) + pdu
        # Fragment responses to exercise TCP stream framing, not packet assumptions.
        self.request.sendall(response[:4])
        self.request.sendall(response[4:])


@contextmanager
def inverter(address=40342, export=False):
    # Separate Solar API simulation; the TCP server below serves SunSpec only.
    with Inverter(address) as server, patch(
        'custom_components.eos_energiezentrale.energy.plugins._transport.fronius_backup.request',
        return_value={'Head':{'Status':{'Code':0}, 'Timestamp':NOW.isoformat()},
                      'Body':{'Data':{'Site':{'BackupMode':False}}}}):
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        params = {"host": "127.0.0.1", "port": server.server_address[1],
                  "grid_discharge_supported": export}
        driver = BATTERY_DRIVERS["fronius_modbus"](None, params)
        try:
            yield driver, server
        finally:
            server.shutdown()
            thread.join(timeout=2)
