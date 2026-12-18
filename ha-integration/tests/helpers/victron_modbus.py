"""Shared test helpers (victron_modbus); no tests are defined here."""
from contextlib import contextmanager
import struct

from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS

from helpers.fronius_modbus import inverter


@contextmanager
def gx(**options):
    with inverter() as (_,server):
        server.registers={800+i:value for i,value in enumerate(struct.unpack('>6H',b'c0619ab01234'))}
        server.registers.update({834:0x0350,835:0,840:500,841:0,842:0,843:60,850:2000,826:1,2700:50,
            2704:450,2705:60,2716:0,2717:50,2900:10,2901:200,2902:1,5423:0})
        for address in range(808,823):server.registers[address]=0
        server.registers.update({808:400,811:600,817:1000,818:2000,819:3000,820:1000})
        server.meters[100]=server.registers
        params={'host':'127.0.0.1','port':server.server_address[1],'control_enabled':True,
            'release_charge_current':60,'release_discharge_power':4500,
            'charge_efficiency':1,'discharge_efficiency':1,**options}
        driver=BATTERY_DRIVERS['victron_modbus'](None,params)
        yield driver,server,params


def command(mode='limits',charge=5000,discharge=3000,**extra):
    return BatteryCommand(mode,charge,discharge,min_soc=20,max_soc=90,**extra)


def target(server):
    if server.registers[834]<0x0350:
        raw=server.registers[2700]
        return raw-65536 if raw>=32768 else raw
    raw=server.registers[2716]<<16|server.registers[2717]
    return raw-2**32 if raw>=2**31 else raw
