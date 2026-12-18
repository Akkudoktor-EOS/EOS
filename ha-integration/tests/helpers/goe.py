"""Shared test helpers (goe); no tests are defined here."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from custom_components.eos_energiezentrale.energy.control.drivers import WALLBOX_DRIVERS


class API(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self):
        super().__init__(('127.0.0.1',0),Handler)
        self.data={'car':3,'err':0,'frc':1,'alw':False,'amp':6,'ama':32,'adi':False,
                   'cbl':32,'var':22,'psm':2,'pnp':3,'fsp':False,'mca':6,
                   'nrg':[230,231,229,0,0.,0.,0.,0.,0.,0.,0.,0.],
                   'pha':[True,True,True,False,False,False]}
        self.requests=[];self.writes=[]
        self.reject=set();self.ignore=set();self.pending={};self.delay=0
        # Status reads that keep alw=false (modelStatus 22) after a release with sua on.
        self.simulate=0
        # Next status reads answered with an error, as a slow charger would.
        self.fail_status=0;self.fail_after_write=0
        self.redirect=self.bad_json=self.meter_down=self.down=False


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        self.server.requests.append(self.path)
        target=urlsplit(self.path);query=parse_qs(target.query)
        if self.server.redirect:
            self.send_response(302);self.send_header('Location','/trap');self.end_headers();return
        if self.server.down or self.server.meter_down and 'nrg' in query.get('filter',[''])[0]:
            self.send_error(503);return
        if target.path=='/api/status' and self.server.fail_status:
            self.server.fail_status-=1
            self.send_error(503);return
        if target.path=='/api/status':
            for key,(value,count) in tuple(self.server.pending.items()):
                if count==0:
                    self.server.data[key]=value
                    del self.server.pending[key]
                else: self.server.pending[key]=(value,count-1)
            keys=query.get('filter',[''])[0].split(',')
            body={key:self.server.data[key] for key in keys if key in self.server.data}
        elif target.path=='/api/set':
            changes={key:json.loads(value[0]) for key,value in query.items()}
            self.server.fail_status,self.server.fail_after_write=self.server.fail_status+self.server.fail_after_write,0
            self.server.writes.append(changes)
            body={key:'denied' if key in self.server.reject else True for key in changes}
            for key,value in changes.items():
                if key in self.server.reject or key in self.server.ignore: continue
                if self.server.delay and key=='amp': self.server.pending[key]=(value,self.server.delay)
                else: self.server.data[key]=value
                if key=='frc':
                    self.server.data['alw']=value==2
                    if value==1 and self.server.data['car']==2: self.server.data['car']=3
                    if value==2 and self.server.data.get('sua') is True and self.server.simulate:
                        # The charger first simulates unplugging, then allows charging.
                        self.server.data.update(alw=False,modelStatus=22)
                        self.server.pending.update(alw=(True,self.server.simulate),modelStatus=(3,self.server.simulate))
        else:
            self.send_error(404);return
        raw=b'invalid' if self.server.bad_json else json.dumps(body).encode()
        self.send_response(200);self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)


@contextmanager
def api(**params):
    with API() as server:
        thread=Thread(target=server.serve_forever,kwargs={'poll_interval':.01},daemon=True);thread.start()
        url=f'http://127.0.0.1:{server.server_port}'
        driver=WALLBOX_DRIVERS['goe_http_v2'](None,{'url':url,**params})
        try: yield driver,server
        finally: server.shutdown();thread.join(timeout=2)
