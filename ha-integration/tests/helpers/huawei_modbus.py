"""Shared test helpers (huawei_modbus); no tests are defined here."""
from contextlib import contextmanager
from unittest.mock import patch

from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS
from custom_components.eos_energiezentrale.energy.plugins import huawei_modbus

from helpers.fronius_modbus import inverter


def put32(server,address,value):
    value&=0xFFFFFFFF
    server.registers[address]=value>>16
    server.registers[address+1]=value & 65535


def load(server):
    server.registers={}
    name=b'SUN2000-10KTL-M1'.ljust(30,b'\0')
    server.registers.update({30000+index:int.from_bytes(name[2*index:2*index+2],'big') for index in range(15)})
    server.registers[30071]=2
    put32(server,30073,10000)
    # PV1 400.0 V x 5.00 A, PV2 350.0 V x 10.00 A.
    server.registers.update({32016:4000,32017:500,32018:3500,32019:1000})
    put32(server,32080,4000)
    server.registers[37100]=1
    put32(server,37113,-1200)  # The meter reports import as negative.
    server.registers[37760]=605
    server.registers[37762]=2
    put32(server,37765,-1500)  # Negative storage power discharges.
    put32(server,37046,5000)
    put32(server,37048,4500)
    server.registers[47000]=2
    put32(server,47075,5000)
    put32(server,47077,4500)
    server.registers.update({47083:0,47086:2,47087:1,47100:0,47246:0})
    put32(server,47247,0)
    put32(server,47249,0)


@contextmanager
def huawei(enabled=True,export=False,grid=True,invert=False):
    with inverter() as (_,server),patch.object(huawei_modbus,'CONNECT_DELAY_S',0):
        load(server)
        params={'host':'127.0.0.1','port':server.server_address[1],'remote_control':enabled,
                'grid_discharge_supported':export,'grid_meter_enabled':grid,'grid_meter_invert':invert}
        driver=BATTERY_DRIVERS['huawei_modbus'](None,params)
        yield driver,server,params
