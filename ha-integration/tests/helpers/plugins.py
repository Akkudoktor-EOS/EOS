"""Shared test helpers (plugins); no tests are defined here."""
from types import SimpleNamespace

from helpers.common import NOW


class EntityHA:
    def __init__(self,rows): self.rows=rows;self.commands=[]
    def state(self,entity): return self.rows.get(entity,{})
    def set(self,entity,value):
        self.commands.append((entity,value))
        self.rows[entity]['state']='on' if value is True else 'off' if value is False else str(value)


def row(value,unit=None,**attributes):
    return {'state':str(value),'last_reported':NOW.isoformat(),'attributes':{**attributes,**({'unit_of_measurement':unit} if unit else {})}}


def generic_wallbox():
    params={'power':'sensor.ev_w','plugged':'binary_sensor.ev_plugged','enable':'input_boolean.ev_enable',
            'current':'input_number.ev_current','phases':'sensor.ev_phases','phase_switching':False}
    rows={'sensor.ev_w':row(0,'W'),'binary_sensor.ev_plugged':row('on'),
          'input_boolean.ev_enable':row('off'),'input_number.ev_current':row(6,'A',step=.1,max=16),
          'sensor.ev_phases':row(3)}
    return params,EntityHA(rows)


def storage():
    params={'soc':'sensor.soc','charge_power':'sensor.charge','discharge_power':'sensor.discharge',
            'mode':'input_select.mode','charge_limit':'input_number.charge','discharge_limit':'input_number.discharge',
            'solar':'sensor.pv','inverter_ac':'sensor.ac'}
    states={'sensor.soc':row(80,'%'),'sensor.charge':row(0,'W'),'sensor.discharge':row(0,'W'),
            'sensor.pv':row(1000,'W'),'sensor.ac':row(900,'W'),
            'input_select.mode':row('auto',options=['auto','limits','block_discharge','grid_charge','grid_discharge']),
            'input_number.charge':row(0,'W',min=0,max=2000,step=1),
            'input_number.discharge':row(0,'W',min=0,max=2000,step=1)}
    return {'id':'storage','name':'Other battery','kind':'battery','plugin':'generic','parameters':params,
            'capacity_wh':20000,'charge_w':2000,'discharge_w':2000},EntityHA(states)


def primary(server):
    return {'id':'main','name':'Main inverter','kind':'battery','plugin':'fronius_modbus',
            'parameters':{'host':'127.0.0.1','port':server.server_address[1]},
            'capacity_wh':10000,'charge_w':5000,'discharge_w':5000,'grid_source':True}


def provider(keys=('grid',)):
    return SimpleNamespace(measurement_keys=keys,info=SimpleNamespace(name='Test plugin'))
