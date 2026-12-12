/* Read-only native HA card. Uses HA state updates only; no service calls or polling. */
class EosEnergyCard extends HTMLElement {
  setConfig(config) {
    if (!config.entity && !config.demo) throw new Error('EOS: entity is required');
    if (config.demo && !['valid','future','expired','missing','offline'].includes(config.demo)) throw new Error('EOS: unknown demo state');
    this.config = config;
    if (!this.shadowRoot) this.attachShadow({mode: 'open'});
    this.render();
  }
  set hass(value) { this._hass = value; this.render(); }
  getCardSize() { return 5; }
  render() {
    if (!this.config || !this._hass) return;
    const de = (this.config.language || this._hass.language || 'de').startsWith('de');
    const t = (a,b) => de ? a : b;
    const demo = this.config.demo;
    let entity = this._hass.states[this.config.entity];
    const now = Date.now();
    if (demo) {
      const future = demo === 'future', expired = demo === 'expired';
      entity = {state: demo === 'offline' ? 'offline' : 'online', attributes: {
        checked_at: new Date(now).toISOString(), ems_mode: 'DISABLED', plan_http_status:demo === 'missing' ? 404 : 200,
        plan: demo === 'missing' ? null : {
          generated_at:new Date(now-60000).toISOString(),
          valid_from:new Date(now+(future?3600000:-3600000)).toISOString(),
          valid_until:new Date(now+(expired?-1000:7200000)).toISOString(),
          instructions:[{resource_id:'Beispiel-Akku',type:'FRBCInstruction',execution_time:new Date(now+(future?3600000:-3600000)).toISOString(),operation_mode_id:'SELF_CONSUMPTION'}]
        }
      }};
    }
    const a=entity?.attributes || {}, plan=a.plan;
    const checked=Date.parse(a.checked_at), start=Date.parse(plan?.valid_from), end=Date.parse(plan?.valid_until);
    const fresh=Number.isFinite(checked) && now>=checked && now-checked<=120000;
    const online=entity?.state==='online' && fresh;
    const modes={SELF_CONSUMPTION:t('Solarstrom selbst nutzen','Use solar energy at home'),FORCED_CHARGE:t('Akku laden','Charge battery'),FORCED_DISCHARGE:t('Akku entladen','Discharge battery'),IDLE:t('Akku bereithalten','Battery standby'),OFF:t('Ausschalten','Switch off')};
    let title=t('Kein Energieplan vorhanden','No energy plan available'), current=[];
    if (!online) title=t('EOS nicht erreichbar oder Status veraltet','EOS unavailable or status stale');
    else if (!plan && Number(a.plan_http_status)!==404) title=t('Energieplan nicht abrufbar','Energy plan could not be retrieved');
    else if (plan && (!Array.isArray(plan.instructions) || !Number.isFinite(start)||!Number.isFinite(end)||end<=start)) title=t('Plangültigkeit unbekannt','Plan validity unknown');
    else if (plan && now<start) title=t('Plan beginnt später','Plan starts later');
    else if (plan && now>=end) title=t('Plan abgelaufen','Plan expired');
    else if (plan) {
      title=t('Empfehlung jetzt','Recommendation now');
      const byDevice=new Map();
      for (const i of plan.instructions || []) {
        if (!i || typeof i !== 'object') continue;
        const ts=Date.parse(i.execution_time), id=i.resource_id || (typeof i.id === 'string' ? i.id.split('@')[0] : null);
        if (id && ts<=now && ts>=start && (!byDevice.has(id)||Date.parse(byDevice.get(id).execution_time)<ts)) byDevice.set(id,i);
      }
      current=[...byDevice].map(([id,i])=>`${id}: ${i.type==='FRBCInstruction' && !i.abnormal_condition ? (modes[i.operation_mode_id] || t('Unbekannte Empfehlung','Unknown recommendation')) : t('Details im Energieplan prüfen','Check energy plan details')}`);
    }
    const detailsOpen=!!this.shadowRoot.querySelector('details[open]');
    this.shadowRoot.innerHTML=`<style>
      ha-card{padding:22px;color:var(--primary-text-color);background:var(--ha-card-background,var(--card-background-color));border-radius:var(--ha-card-border-radius,16px)}
      h2{font-size:1.15rem;margin:14px 0}p{line-height:1.5;margin:10px 0;overflow-wrap:anywhere}.badge{display:inline-block;padding:5px 10px;border:1px solid currentColor;border-radius:20px;font-size:.8rem} .hero{font-size:1.3rem;font-weight:650}summary,a{min-height:44px;display:flex;align-items:center}a{color:var(--primary-color)}:focus-visible{outline:3px solid var(--primary-color);outline-offset:3px}.muted{color:var(--secondary-text-color)}
      </style><ha-card></ha-card>`;
    const card=this.shadowRoot.querySelector('ha-card');
    const add=(tag,text,cls)=>{const el=document.createElement(tag);el.textContent=text;if(cls)el.className=cls;card.append(el);return el;};
    add('span',demo?t('SIMULATION · Beispielwerte','SIMULATION · sample data'):(this.config.test ? t('TESTANSICHT · nur lesend','TEST VIEW · read only') : t('LIVE · nur lesend','LIVE · read only')),'badge');
    add('h2',this.config.title||t('Dein Energieplan','Your energy plan'));
    add('p',title,'hero');
    current.forEach(text=>add('p',text,'hero'));
    if (online && plan && title===t('Empfehlung jetzt','Recommendation now') && !current.length) add('p',t('Für jetzt liegt keine Anweisung vor.','No instruction for the current time.'));
    const fmt=v=>Number.isFinite(Date.parse(v))?new Intl.DateTimeFormat(de?'de-DE':'en-GB',{dateStyle:'short',timeStyle:'short',timeZone:this._hass.config?.time_zone||'UTC'}).format(new Date(v)):t('Unbekannt','Unknown');
    if (plan) {
      add('p',t('Gültig: ','Valid: ')+fmt(plan.valid_from)+' – '+fmt(plan.valid_until));
      add('p',t('Berechnet: ','Calculated: ')+fmt(plan.generated_at));
    }
    add('p',t('Messwertalter unbekannt · Steuerausführung nicht nachgewiesen','Measurement age unknown · execution not verified'),'muted');
    add('p',t('Betriebsmodus: ','Operating mode: ')+({OPTIMIZATION:t('Energieplanung','Energy planning'),PREDICTION:t('Nur Vorhersagen','Forecasts only'),DISABLED:t('Automatische Planung aus','Automatic planning off')}[a.ems_mode]||t('Unbekannt','Unknown')));
    const details=document.createElement('details'), summary=document.createElement('summary');summary.textContent=t('Quelle und Diagnose','Source and diagnostics');details.append(summary);details.open=detailsOpen;
    const info=document.createElement('p');info.textContent=(demo?t('Künstliche Testdaten, keine Live-Messung.','Synthetic test data, not a live measurement.'):t('Quelle: EOS-Statussensor, ausschließlich lesend. Abgefragt: ','Source: EOS status sensor, read-only. Queried: ')+fmt(a.checked_at))+t(' Ein berechneter Plan belegt keine Gerätesteuerung.',' A calculated plan does not prove device control.');details.append(info);card.append(details);
    if (this.config.url && this.config.url.startsWith('/') && !this.config.url.startsWith('//') && !this.config.url.includes('\\')) {const link=add('a',t('EOS öffnen','Open EOS'));link.href=this.config.url;}
  }
}
if (!customElements.get('eos-energy-card')) customElements.define('eos-energy-card',EosEnergyCard);
window.customCards=window.customCards||[];window.customCards.push({type:'eos-energy-card',name:'EOS energy overview',description:'Read-only EOS status, validity and recommendations.'});
