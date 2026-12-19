/* Render tests consume the actual Python backend contract, not duplicated JS policy. */
const fs=require('node:fs'),path=require('node:path'),{execFileSync}=require('node:child_process');
const root=path.join(__dirname,'../..');
const python=[process.env.PYTHON,path.join(root,'.venv/Scripts/python.exe'),path.join(root,'.venv/bin/python')]
  .find(value=>value&&fs.existsSync(value))??'python';
const script=`import json,sys
from datetime import datetime,timezone
from custom_components.eos_energiezentrale.energy.accounting.report_values import amount_values,current_day_values
from custom_components.eos_energiezentrale.energy.views.status import view_state
from custom_components.eos_energiezentrale.energy.views.presentation import daily_pv_forecast,plan_events,node_problems
from custom_components.eos_energiezentrale.energy.views.charge import charge_plan
from custom_components.eos_energiezentrale.energy.views.pv import pv_effects,pv_hours,pv_now,weather_days
from custom_components.eos_energiezentrale.energy.measurements.diagnostics import source_diagnostics
args=json.load(sys.stdin)
now=datetime.fromtimestamp(args.get('now',0)/1000,timezone.utc)
op=args['operation']
if op=='amount': result=amount_values(args['data'])
elif op=='report': result=current_day_values(args['data'],args.get('historical'),args.get('consumers',['house','heat','car']))
elif op=='view': result=view_state(args['data'],now)
elif op=='dailySolar': result=daily_pv_forecast(args['data'],now,args['zone'])
elif op=='planEvents': result=plan_events(args['data'],now)
elif op=='chargePlan': result=charge_plan(args['data'],now,args.get('pv_price_ct'))
elif op=='pvHours': result=pv_hours(args['data'],args.get('weather'),now,args['zone'])
elif op=='pvDays': result=weather_days(args.get('weather'),args['data'],args.get('measured'),now,args['zone'])
elif op=='pvEffects': result=pv_effects(args['data'],now)
elif op=='pvNow': result=pv_now(args['data'],now)
elif op=='nodeProblems': result=node_problems(args['data'],args.get('vehicles',[]))
elif op=='sourceDiagnostics': result=source_diagnostics(args['data'],now)
elif op=='overviewValues':
    from zoneinfo import ZoneInfo
    from custom_components.eos_energiezentrale.energy.views.overview_layout import live_values,tile_values,validate_layout
    layout=validate_layout(args['data']);local=now.astimezone(ZoneInfo(args.get('zone','Europe/Berlin')))
    result={**live_values(layout,args.get('snapshot',{}),now),**tile_values(layout,args.get('reports',{}),args.get('previous'),local)}
elif op=='appliances':
    import tempfile
    from pathlib import Path
    from zoneinfo import ZoneInfo
    from custom_components.eos_energiezentrale.energy.control.appliances import Appliances
    class Home:
        def state(self,_): return {'state':'on'}
    with tempfile.TemporaryDirectory() as directory:
        appliances=Appliances(Path(directory),ZoneInfo('Europe/Berlin'));appliances.load()
        for row in args['data']:
            identity=appliances.configure(row['config'],now);action=row.get('action')
            if action: appliances.schedule(identity,now)
            if action=='start': appliances.start(identity,Home(),now);appliances.tick(Home(),None,now)
        def rows(name,hours):
            from datetime import timedelta
            return [{'type':'DDBCInstruction','resource_id':name,'execution_time':(now+timedelta(hours=at)).isoformat(),'operation_mode_id':mode,
                     'operation_mode_factor':1} for at,mode in ((-.1,'OFF'),(hours[0],'RUN'),(hours[1],'OFF'))]
        names=list(appliances.devices())
        plan={'generated_at':now.isoformat(),'instructions':[item for index,name in enumerate(names) if args.get('planned',[])[index:index+1] for item in rows(name,args['planned'][index])]}
        result=appliances.view(plan,now)
elif op=='balancedDiagnostics':
    from custom_components.eos_energiezentrale.energy.measurements.consumption import ConsumptionBalance,apply_balance
    data=args['data'];data['live']=apply_balance(dict(data['live']),ConsumptionBalance().update(data['live'],now))
    result=source_diagnostics(data,now)
elif op=='profileCurves':
    from custom_components.eos_energiezentrale.energy.eos.profile_view import curve_views,standard_curves
    item=args['data'];kind=item['device_type'];row=item['row'];reference=item.get('reference');peers=item.get('peers',[])
    result={'curves':curve_views(kind,item['document'],row,peers=peers),
            'reference':{'curves':curve_views(kind,reference,row,peers=peers),'standard':standard_curves(kind,reference,row,peers)} if reference else None}
elif op=='profileCurve':
    from custom_components.eos_energiezentrale.bridge.profiles import validated
    from custom_components.eos_energiezentrale.energy.eos.profile_view import curve_view
    item=args['data'];request=validated(item['request'])
    result=curve_view(request['device_type'],request['key'],request['document'],item['row'],request['value'],request['cleared'],request['points'],request['shown'],item.get('peers',[]))
elif op=='operatingView':
    from custom_components.eos_energiezentrale.energy.eos.profile_maps import operating_point_view
    result=operating_point_view(args['data']['document'])
elif op=='profileCheck':
    from custom_components.eos_energiezentrale.bridge.profiles import run_check,validated
    result=run_check(validated(args['data']))
elif op=='profileRequests':
    from custom_components.eos_energiezentrale.bridge.profiles import validated
    result=[]
    for item in args['data']:
        try: validated(item);result.append(True)
        except ValueError: result.append(False)
else: raise ValueError('Unknown test operation')
print(json.dumps(result,allow_nan=False))`;
const cache=new Map();
module.exports=(operation,data,options={})=>{
  const input=JSON.stringify({operation,data,...options});
  if(!cache.has(input))cache.set(input,execFileSync(python,['-X','utf8','-c',script],{cwd:root,input,encoding:'utf8'}));
  return JSON.parse(cache.get(input));
};
