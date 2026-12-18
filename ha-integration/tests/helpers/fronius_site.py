"""Shared test helpers (fronius_site); no tests are defined here."""
from contextlib import contextmanager, ExitStack
import struct

from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS

from helpers.fronius_modbus import inverter


def ac(server,value):
    server.registers[40181],server.registers[40182]=struct.unpack('>HH',struct.pack('>f',value))


def pv_only(server,mppt=True):
    server.registers[server.base-2]=65535  # No storage model 124.
    if mppt:
        server.registers[40070]=48
        server.registers[40077]=2
        server.registers[40119],server.registers[40120]=999,38
        server.registers[40090],server.registers[40110]=500,700
    else:
        server.registers[40069]=999
        server.registers[40197],server.registers[40198]=struct.unpack('>HH',struct.pack('>f',1200.))
    ac(server,1200)


@contextmanager
def site(multiple_batteries=False,mppt=True,export=False):
    with ExitStack() as stack:
        _,primary=stack.enter_context(inverter())
        _,pv=stack.enter_context(inverter())
        pv_only(pv,mppt)
        params={'host':'127.0.0.1','port':primary.server_address[1],
                'battery_capacity_wh':10000,'grid_discharge_supported':export,
                'additional_inverters':{'roof':{'host':'127.0.0.1','port':pv.server_address[1]}}}
        battery=None
        if multiple_batteries:
            _,battery=stack.enter_context(inverter())
            params['additional_inverters']['garage']={'host':'127.0.0.1','port':battery.server_address[1],
                                                       'battery':True,'capacity_wh':20000}
        driver=BATTERY_DRIVERS['fronius_modbus'](None,params)
        yield driver,primary,pv,battery
