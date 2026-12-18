"""Shared test helpers (deye_modbus); no tests are defined here."""
from contextlib import contextmanager

from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS

from helpers.fronius_modbus import inverter


def put32(server,low,high,value):
    server.registers[low]=value & 65535
    server.registers[high]=(value>>16) & 65535


@contextmanager
def deye(enabled=True,export=False,grid=True):
    with inverter() as (_,server):
        server.registers={address:0 for address in range(0,1122)}
        server.registers.update({0:0x0500,1:1,20:120000 & 65535,21:120000>>16,22:0x0203,
            98:1,108:240,109:240,212:100,213:100,587:5200,588:60,590:600,
            672:2000,673:3000})
        put32(server,625,690,1200)
        put32(server,636,694,5400)
        put32(server,653,659,6600)
        params={'host':'127.0.0.1','port':server.server_address[1],
                'remote_control':enabled,'grid_discharge_supported':export,'grid_meter_enabled':grid}
        driver=BATTERY_DRIVERS['deye_modbus'](None,params)
        yield driver,server,params
