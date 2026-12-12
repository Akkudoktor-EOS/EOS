/*
 * EOS Energieplan – Lovelace-Karte für die Home-Assistant-Integration „eos“.
 * Eigenständig (kein Build, keine Bibliotheken). Findet den Energieplan-Sensor selbst
 * (oder nimmt die konfigurierte Entity) und liest die Attribute slots/geraete/quellen/zusammenfassung.
 *
 * Aufbau der Grafik: mehrere schmale Felder mit gemeinsamer Zeitachse statt zweier
 * y-Achsen in einem Feld (kWh und % mischen sich nicht) – so bleibt jedes Feld für sich lesbar.
 * Farben: Text, Flächen und Linien kommen aus den HA-Variablen; die Reihenfarben haben je
 * einen Ton für hell und dunkel (umgeschaltet über hass.themes.darkMode).
 */

// EOS-Modus -> Gruppe (bestimmt Farbe/Muster im Plan-Band)
const MODE_GROUP = {
  SELF_CONSUMPTION: "normal",
  PEAK_SHAVING: "normal",
  RAMP_RATE_CONTROL: "normal",
  FREQUENCY_REGULATION: "normal",
  FORCED_CHARGE: "charge",
  GRID_SUPPORT_IMPORT: "charge",
  NON_EXPORT: "hold",
  IDLE: "hold",
  RESERVE_BACKUP: "hold",
  OUTAGE_SUPPLY: "hold",
  FAULT: "hold",
  FORCED_DISCHARGE: "discharge",
  GRID_SUPPORT_EXPORT: "discharge",
};

const pad2 = (n) => String(n).padStart(2, "0");

const STR = {
  de: {
    locale: "de-DE",
    title: "Energieplan",
    loading: "Der Energieplan wird geladen …",
    notFound: "Der Energieplan wurde nicht gefunden. Ist die Integration „EOS“ schon eingerichtet?",
    noPlan: "Noch kein Plan da – EOS rechnet gerade. Das dauert meist nur wenige Minuten.",
    updated: (t) => `Berechnet um ${t}`,
    stale: "Plan veraltet",
    staleHint: "Der Plan ist älter als 3 Stunden. Die Geräte laufen solange im Normalbetrieb.",
    clock: (d) => (d.getMinutes() ? `${d.getHours()}:${pad2(d.getMinutes())} Uhr` : `${d.getHours()} Uhr`),
    range: (a, b) => {
      const p = (d) => (d.getMinutes() ? `${d.getHours()}:${pad2(d.getMinutes())}` : `${d.getHours()}`);
      return `${p(a)}–${p(b)} Uhr`;
    },
    today: "heute",
    tomorrow: "morgen",
    now: "Jetzt",
    chartLabel: "Energieplan je Stunde: Sonne, Verbrauch, Ladestände, Strompreis und was Akku und Auto tun. Mit den Pfeiltasten lassen sich die Stunden einzeln ablesen.",
    sunAll: "Die Sonne reicht heute für den ganzen restlichen Verbrauch.",
    sunShare: (p) => `Die Sonne deckt heute noch rund ${p} % des Verbrauchs.`,
    sunLittle: "Heute kommt nur noch wenig Sonne.",
    sunNone: (kwh) =>
      kwh ? `Heute kommt keine Sonne mehr – morgen werden etwa ${kwh} kWh erwartet.` : "Heute kommt keine Sonne mehr.",
    batChargeNow: (n) => `${n} lädt gerade günstig aus dem Netz.`,
    batCharge: (n, t) => `${n} lädt ab ${t} günstig aus dem Netz.`,
    batSellNow: (n) => `${n} verkauft gerade Strom ins Netz.`,
    batSell: (n, t) => `${n} verkauft ab ${t} Strom ins Netz.`,
    batNormal: (n) => `${n} arbeitet ganz normal.`,
    evUnplugged: (n) => `${n} ist nicht angesteckt.`,
    evCharge: (n, t, goal, dep) =>
      `${n} lädt ${t ? `ab ${t}` : "gerade"}${goal ? ` auf ${goal} %` : ""}${dep ? ` und ist bis ${dep} fertig` : ""}.`,
    evIdle: (n) => `${n} muss gerade nicht laden.`,
    sunToday: "Sonne heute",
    sunTomorrow: (v) => `morgen ${v} kWh`,
    priceNow: "Strompreis jetzt",
    fixed: "Festpreis",
    cheap: "günstig",
    mid: "mittel",
    dear: "teuer",
    goal: (g, dep) => `Ziel ${g} %${dep ? ` bis ${dep}` : ""}`,
    unplugged: "nicht angesteckt",
    pEnergy: "Sonne und Verbrauch",
    uEnergy: "kWh pro Stunde",
    sun: "Sonne",
    load: "Verbrauch",
    pSoc: "Ladestand",
    uSoc: "in Prozent",
    pPrice: "Strompreis",
    uPrice: "Cent pro kWh",
    pModes: "Was passiert wann?",
    groups: {
      normal: "Normalbetrieb",
      charge: "Günstig laden",
      hold: "Akku sparen",
      discharge: "Akku liefert ab",
      ev_charge: "Auto lädt",
      ev_idle: "Auto wartet",
    },
    modes: {
      SELF_CONSUMPTION: "Normalbetrieb",
      PEAK_SHAVING: "Spitzen kappen",
      RAMP_RATE_CONTROL: "Normalbetrieb",
      FREQUENCY_REGULATION: "Netzstützung",
      FORCED_CHARGE: "Günstig laden",
      GRID_SUPPORT_IMPORT: "Laden aus dem Netz",
      NON_EXPORT: "Akku sparen",
      IDLE: "Pause",
      RESERVE_BACKUP: "Notstrom-Reserve",
      OUTAGE_SUPPLY: "Notstrom",
      FAULT: "Störung",
      FORCED_DISCHARGE: "Akku liefert ab",
      GRID_SUPPORT_EXPORT: "Ins Netz verkaufen",
    },
    evCharging: (kw) => `lädt mit ${kw} kW`,
    evWaiting: "wartet",
    tipPrice: "Strompreis",
    fromGrid: "Aus dem Netz",
    toGrid: "Ins Netz",
    recTitle: "Gute Zeiten für große Verbraucher",
    recSub: "Waschmaschine, Trockner, Spülmaschine & Co.",
    recSun: "Viel Sonnenstrom übrig",
    recPrice: (ct) => `Günstigster Strom aus dem Netz, etwa ${ct} ct pro kWh`,
    recNoneFixed: "Im Moment ist kein Sonnenstrom übrig. Bei deinem Festpreis ist jede Zeit gleich gut.",
    nowUntil: (t) => `Jetzt bis ${t}`,
    srcOk: (n) => `Alle ${n} Datenquellen liefern Werte`,
    srcBad: (n) => (n === 1 ? "Eine Datenquelle braucht Aufmerksamkeit" : `${n} Datenquellen brauchen Aufmerksamkeit`),
    srcDetails: "Details",
    stOk: "liefert",
    stBad: "liefert nicht",
    stMissing: "nicht zugeordnet",
    stUnused: "nicht genutzt",
    yes: "ja",
    no: "nein",
    settings: "Zuordnungen ansehen und ändern",
    ctlTitle: "Wohin EOS den Plan schreibt",
    ctlNone: "Noch kein Regler zugeordnet – EOS zeigt den Plan nur an",
    ctlAssign: "Regler zuordnen",
    ctlAuto: "Steuert automatisch",
    ctlDry: "Probelauf – „Automatisch steuern“ ist aus",
    ctlErr: "Schreiben fehlgeschlagen",
    ctlArt: { grid: "Netz-Sollwert", setpoint: "Leistungs-Regler", select: "Modus-Auswahl", evcc: "evcc", current: "Ladestrom", switch: "Schalter" },
    foot: (until, cost, rev) =>
      `Laut Plan bis ${until}: Stromkosten ${cost} €${rev ? `, Einnahmen ${rev} €` : ""}.`,
    by: (alg) => `Berechnet von EOS${alg ? ` (${alg})` : ""}.`,
    cardDesc: "Zeigt den Energieplan von EOS: Sonne, Verbrauch, Akku, E-Auto und Strompreis – verständlich auf einen Blick.",
  },
  en: {
    locale: "en-GB",
    title: "Energy plan",
    loading: "Loading the energy plan …",
    notFound: "The energy plan was not found. Is the “EOS” integration set up yet?",
    noPlan: "No plan yet – EOS is working on it. This usually takes just a few minutes.",
    updated: (t) => `Calculated at ${t}`,
    stale: "Plan out of date",
    staleHint: "The plan is more than 3 hours old. Until a new one arrives, devices run in normal mode.",
    clock: (d) => `${d.getHours()}:${pad2(d.getMinutes())}`,
    range: (a, b) => `${a.getHours()}:${pad2(a.getMinutes())}–${b.getHours()}:${pad2(b.getMinutes())}`,
    today: "today",
    tomorrow: "tomorrow",
    now: "Now",
    chartLabel: "Energy plan per hour: sun, consumption, charge levels, electricity price and what battery and car are doing. Use the arrow keys to read single hours.",
    sunAll: "The sun covers all of the remaining consumption today.",
    sunShare: (p) => `The sun still covers about ${p} % of today's consumption.`,
    sunLittle: "Only a little more sun today.",
    sunNone: (kwh) =>
      kwh ? `No more sun today – about ${kwh} kWh are expected tomorrow.` : "No more sun today.",
    batChargeNow: (n) => `${n} is charging cheaply from the grid right now.`,
    batCharge: (n, t) => `${n} charges cheaply from the grid from ${t}.`,
    batSellNow: (n) => `${n} is selling power to the grid right now.`,
    batSell: (n, t) => `${n} sells power to the grid from ${t}.`,
    batNormal: (n) => `${n} is running as usual.`,
    evUnplugged: (n) => `${n} is not plugged in.`,
    evCharge: (n, t, goal, dep) =>
      `${n} ${t ? `charges from ${t}` : "is charging"}${goal ? ` to ${goal} %` : ""}${dep ? ` and will be ready by ${dep}` : ""}.`,
    evIdle: (n) => `${n} does not need to charge right now.`,
    sunToday: "Sun today",
    sunTomorrow: (v) => `tomorrow ${v} kWh`,
    priceNow: "Price now",
    fixed: "fixed price",
    cheap: "cheap",
    mid: "medium",
    dear: "expensive",
    goal: (g, dep) => `Target ${g} %${dep ? ` by ${dep}` : ""}`,
    unplugged: "not plugged in",
    pEnergy: "Sun and consumption",
    uEnergy: "kWh per hour",
    sun: "Sun",
    load: "Consumption",
    pSoc: "Charge level",
    uSoc: "in percent",
    pPrice: "Electricity price",
    uPrice: "cents per kWh",
    pModes: "What happens when?",
    groups: {
      normal: "Normal mode",
      charge: "Charge cheaply",
      hold: "Save battery",
      discharge: "Battery delivers",
      ev_charge: "Car charging",
      ev_idle: "Car waiting",
    },
    modes: {
      SELF_CONSUMPTION: "Normal mode",
      PEAK_SHAVING: "Peak shaving",
      RAMP_RATE_CONTROL: "Normal mode",
      FREQUENCY_REGULATION: "Grid support",
      FORCED_CHARGE: "Charge cheaply",
      GRID_SUPPORT_IMPORT: "Charging from the grid",
      NON_EXPORT: "Save battery",
      IDLE: "Pause",
      RESERVE_BACKUP: "Backup reserve",
      OUTAGE_SUPPLY: "Backup power",
      FAULT: "Fault",
      FORCED_DISCHARGE: "Battery delivers",
      GRID_SUPPORT_EXPORT: "Sell to the grid",
    },
    evCharging: (kw) => `charging at ${kw} kW`,
    evWaiting: "waiting",
    tipPrice: "Price",
    fromGrid: "From the grid",
    toGrid: "To the grid",
    recTitle: "Good times for big appliances",
    recSub: "Washing machine, dryer, dishwasher and the like",
    recSun: "Plenty of solar power to spare",
    recPrice: (ct) => `Cheapest grid power, about ${ct} ct per kWh`,
    recNoneFixed: "No solar power to spare at the moment. With your fixed price, any time is equally good.",
    nowUntil: (t) => `Now until ${t}`,
    srcOk: (n) => `All ${n} data sources are delivering`,
    srcBad: (n) => (n === 1 ? "One data source needs attention" : `${n} data sources need attention`),
    srcDetails: "Details",
    stOk: "delivering",
    stBad: "not delivering",
    stMissing: "not assigned",
    stUnused: "not used",
    yes: "yes",
    no: "no",
    settings: "View and change assignments",
    ctlTitle: "Where EOS writes the plan",
    ctlNone: "No control linked yet – EOS only shows the plan",
    ctlAssign: "Link a control",
    ctlAuto: "Controls automatically",
    ctlDry: "Dry run – \"Control automatically\" is off",
    ctlErr: "Writing failed",
    ctlArt: { grid: "Grid setpoint", setpoint: "Power control", select: "Mode selection", evcc: "evcc", current: "Charging current", switch: "Switch" },
    foot: (until, cost, rev) =>
      `According to the plan until ${until}: electricity costs €${cost}${rev ? `, earnings €${rev}` : ""}.`,
    by: (alg) => `Calculated by EOS${alg ? ` (${alg})` : ""}.`,
    cardDesc: "Shows the EOS energy plan: sun, consumption, battery, car and electricity price – easy to read at a glance.",
  },
};

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const f1 = (n) => n.toFixed(1);

function evCharging(state) {
  if (!state || !state.modus) return false;
  const group = MODE_GROUP[state.modus];
  return group === "charge" || (group === "normal" && Number(state.faktor) > 0);
}

/* Glatte Kurve ohne Überschwinger (monotone kubische Interpolation). */
function smooth(pts) {
  const n = pts.length;
  if (n < 3) return pts.map((p, i) => `${i ? "L" : "M"}${f1(p[0])},${f1(p[1])}`).join(" ");
  const dx = [];
  const m = [];
  for (let i = 0; i < n - 1; i++) {
    dx[i] = pts[i + 1][0] - pts[i][0] || 1e-6;
    m[i] = (pts[i + 1][1] - pts[i][1]) / dx[i];
  }
  const t = [m[0]];
  for (let i = 1; i < n - 1; i++) t[i] = m[i - 1] * m[i] <= 0 ? 0 : (2 * m[i - 1] * m[i]) / (m[i - 1] + m[i]);
  t[n - 1] = m[n - 2];
  let d = `M${f1(pts[0][0])},${f1(pts[0][1])}`;
  for (let i = 0; i < n - 1; i++) {
    const h = dx[i] / 3;
    d += ` C${f1(pts[i][0] + h)},${f1(pts[i][1] + t[i] * h)} ${f1(pts[i + 1][0] - h)},${f1(pts[i + 1][1] - t[i + 1] * h)} ${f1(
      pts[i + 1][0],
    )},${f1(pts[i + 1][1])}`;
  }
  return d;
}

/* Runde Achsenwerte: höchstens vier Striche oberhalb der Null. */
function niceTicks(max) {
  const raw = max / 4;
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((k) => k * pow).find((s) => s >= raw) || raw;
  const out = [];
  for (let v = step; v <= max * 1.001; v += step) out.push(Math.round(v * 1000) / 1000);
  return out;
}

class EosPlanCard extends HTMLElement {
  static getStubConfig() {
    return {};
  }

  static getConfigElement() {
    return undefined;
  }

  setConfig(config) {
    if (!config || typeof config !== "object") throw new Error("Ungültige Konfiguration");
    this._config = { show_recommendations: true, ...config };
    this._sig = null;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const entityId = this._entityId();
    const st = entityId ? hass.states[entityId] : undefined;
    const dark = !!(hass.themes && hass.themes.darkMode);
    const lang = (hass.locale && hass.locale.language) || hass.language || "de";
    const sig = `${st ? st.last_updated : "none"}|${dark}|${lang}`;
    if (sig === this._sig) return;
    this._sig = sig;
    this.toggleAttribute("dark", dark);
    this._t = String(lang).toLowerCase().startsWith("de") ? STR.de : STR.en;
    this._render();
  }

  getCardSize() {
    return 10;
  }

  getGridOptions() {
    return { columns: "full", min_columns: 6, rows: "auto" };
  }

  connectedCallback() {
    if (!this._ro && "ResizeObserver" in window) {
      this._ro = new ResizeObserver(() => {
        const w = Math.round(this.getBoundingClientRect().width);
        if (w && Math.abs(w - (this._width || 0)) >= 2) {
          this._width = w;
          this._render();
        }
      });
      this._ro.observe(this);
    }
  }

  disconnectedCallback() {
    if (this._ro) this._ro.disconnect();
    this._ro = null;
  }

  _entityId() {
    if (this._config && this._config.entity) return this._config.entity;
    if (!this._hass) return undefined;
    // Ohne Angabe: die erste Entity mit Plan-Attributen suchen
    return Object.keys(this._hass.states).find(
      (id) => id.startsWith("sensor.") && Array.isArray(this._hass.states[id].attributes.slots),
    );
  }

  _fmt(value, digits = 0) {
    return Number(value).toLocaleString(this._t.locale, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  /* „16 Uhr“ oder „morgen 7 Uhr“ */
  _when(d) {
    const T = this._t;
    const day = this._dayWord(d);
    return day === T.today ? T.clock(d) : `${day} ${T.clock(d)}`;
  }

  _dayWord(d) {
    const T = this._t;
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return T.today;
    if (d.toDateString() === new Date(now.getTime() + 864e5).toDateString()) return T.tomorrow;
    return d.toLocaleDateString(T.locale, { weekday: "long" });
  }

  _data() {
    const T = this._t;
    const id = this._entityId();
    const st = id && this._hass ? this._hass.states[id] : undefined;
    if (!st) return { error: T.notFound };
    const a = st.attributes || {};
    let slots = (a.slots || [])
      .map((s) => ({ ...s, _start: new Date(s.start), _end: new Date(s.ende || s.start) }))
      .filter((s) => !isNaN(s._start));
    if (this._config.hours) slots = slots.slice(0, Number(this._config.hours));
    for (const s of slots) {
      if (!(s._end > s._start)) s._end = new Date(s._start.getTime() + 3600e3);
      s._h = (s._end - s._start) / 3600e3;
    }
    return {
      slots,
      devices: a.geraete || [],
      summary: a.zusammenfassung || {},
      sources: a.quellen || [],
      settingsUrl: a.einstellungen_url || "/config/integrations/integration/eos",
      generated: a.erzeugt_um ? new Date(a.erzeugt_um) : null,
      algorithm: a.algorithmus,
      stale: !!a.veraltet,
    };
  }

  _render() {
    if (!this.shadowRoot || !this._config) return;
    if (!this._t) this._t = STR.de;
    const T = this._t;
    const d = this._hass ? this._data() : { error: T.loading };
    const body = d.error
      ? `<div class="empty">${esc(d.error)}</div>`
      : !d.slots.length
        ? `<div class="empty">${ICONS.clock}<span>${esc(T.noPlan)}</span></div>`
        : this._content(d);
    const stamp = d.generated
      ? d.stale
        ? `<div class="stamp stale" title="${esc(T.staleHint)}">${ICONS.alert}<span>${esc(T.stale)} · ${esc(T.clock(d.generated))}</span></div>`
        : `<div class="stamp">${esc(T.updated(T.clock(d.generated)))}</div>`
      : "";
    this.shadowRoot.innerHTML = `<style>${STYLE}</style>
      <ha-card>
        <div class="head">
          <h2 class="title">${esc(this._config.title || T.title)}</h2>
          ${stamp}
        </div>
        ${body}
      </ha-card>`;
    if (!d.error && d.slots.length) this._wire(d);
  }

  // ---------------------------------------------------------------- Inhalt
  _content(d) {
    const T = this._t;
    const batteries = d.devices.filter((x) => x.typ === "batterie");
    const evs = d.devices.filter((x) => x.typ === "eauto");
    const nowIdx = this._nowIndex(d);
    const cur = d.slots[nowIdx];
    const prices = d.slots.map((s) => s.preis_eur_kwh).filter((p) => p != null);
    const pMin = prices.length ? Math.min(...prices) : 0;
    const pMax = prices.length ? Math.max(...prices) : 0;
    const fixed = pMax - pMin < 0.005;
    const priceClass = (p) => {
      if (fixed || p == null) return "fixed";
      const r = (p - pMin) / (pMax - pMin);
      return r < 0.34 ? "cheap" : r < 0.67 ? "mid" : "dear";
    };
    const ctx = { batteries, evs, nowIdx, cur, fixed, pMin, pMax, priceClass };
    this._ctx = ctx;

    const tiles = [];
    for (const b of batteries) {
      const st = cur.geraete?.[b.id] || {};
      if (st.soc_pct != null)
        tiles.push(this._tile("battery", "bat", `${this._fmt(st.soc_pct)} %`, b.name, T.modes[st.modus] || ""));
    }
    if (d.summary.pv_heute_kwh != null)
      tiles.push(
        this._tile(
          "sun",
          "sun",
          `${this._fmt(d.summary.pv_heute_kwh, d.summary.pv_heute_kwh < 10 ? 1 : 0)} kWh`,
          T.sunToday,
          d.summary.pv_morgen_kwh != null
            ? T.sunTomorrow(this._fmt(d.summary.pv_morgen_kwh, d.summary.pv_morgen_kwh < 10 ? 1 : 0))
            : "",
        ),
      );
    if (cur.preis_eur_kwh != null) {
      const pc = priceClass(cur.preis_eur_kwh);
      tiles.push(this._tile("euro", `price ${pc}`, `${this._fmt(cur.preis_eur_kwh * 100, 1)} ct`, T.priceNow, T[pc], pc));
    }
    for (const e of evs) {
      const st = cur.geraete?.[e.id] || {};
      if (st.soc_pct != null) {
        const dep = e.abfahrt ? new Date(e.abfahrt) : null;
        const sub =
          e.angesteckt === false
            ? T.unplugged
            : e.ziel_soc_pct
              ? T.goal(this._fmt(e.ziel_soc_pct), dep && !isNaN(dep) ? this._when(dep) : "")
              : "";
        tiles.push(this._tile("car", "ev", `${this._fmt(st.soc_pct)} %`, e.name, sub));
      }
    }

    const last = d.slots[d.slots.length - 1];
    const foot = [];
    if (d.summary.kosten_plan_eur != null)
      foot.push(
        T.foot(
          this._when(last._end),
          this._fmt(d.summary.kosten_plan_eur, 2),
          d.summary.erloes_plan_eur ? this._fmt(d.summary.erloes_plan_eur, 2) : "",
        ),
      );
    foot.push(T.by(d.algorithm));

    return `
      <p class="story">${esc(this._story(d, ctx))}</p>
      <div class="tiles"${this._tileCols(tiles.length)}>${tiles.join("")}</div>
      ${this._chart(d, ctx)}
      ${this._config.show_recommendations ? this._recommendations(d, ctx) : ""}
      ${this._controls(d)}
      ${this._sources(d)}
      <div class="foot">${esc(foot.join(" "))}</div>`;
  }

  /* Kacheln ohne „Waise“ in der letzten Zeile: alle nebeneinander, sonst paarweise. */
  _tileCols(n) {
    const inner = (this._width || this.getBoundingClientRect().width || 600) - 32;
    const cols = inner >= n * 136 ? n : n % 2 === 0 && inner >= 250 ? 2 : 0;
    return cols ? ` style="grid-template-columns: repeat(${cols}, minmax(0, 1fr))"` : "";
  }

  _nowIndex(d) {
    const t = Date.now();
    let idx = 0;
    d.slots.forEach((s, i) => {
      if (s._start.getTime() <= t) idx = i;
    });
    return idx;
  }

  _tile(icon, cls, value, label, sub, status) {
    // Beim Strompreis sagt ein kleines Zeichen (Pfeil) dasselbe wie die Farbe.
    const mark = status && STATUS_ICON[status] ? `<i class="pm">${STATUS_ICON[status]}</i>` : "";
    return `<div class="tile ${cls}"><span class="ti">${ICONS[icon] || ""}</span>
      <span class="tv"><b>${esc(value)}</b><span class="tl">${esc(label)}</span>${
        sub ? `<span class="ts">${mark}${esc(sub)}</span>` : ""
      }</span></div>`;
  }

  _story(d, ctx) {
    const T = this._t;
    const parts = [];
    const future = d.slots.slice(ctx.nowIdx);
    const todayStr = new Date().toDateString();
    const today = future.filter((s) => s._start.toDateString() === todayStr);
    const pv = today.reduce((a, s) => a + (s.pv_wh || 0), 0);
    const load = today.reduce((a, s) => a + (s.last_wh || 0), 0);
    if (today.length) {
      if (pv > 50 && load > 0) {
        const share = Math.round((pv / load) * 100);
        parts.push(share >= 100 ? T.sunAll : share >= 30 ? T.sunShare(share) : T.sunLittle);
      } else {
        const tm = d.summary.pv_morgen_kwh;
        parts.push(T.sunNone(tm ? this._fmt(tm, tm < 10 ? 1 : 0) : ""));
      }
    }
    for (const b of ctx.batteries) {
      const next = (group) => future.find((s) => MODE_GROUP[s.geraete?.[b.id]?.modus] === group);
      const charge = next("charge");
      const sell = next("discharge");
      if (charge) parts.push(charge === future[0] ? T.batChargeNow(b.name) : T.batCharge(b.name, this._when(charge._start)));
      else if (sell) parts.push(sell === future[0] ? T.batSellNow(b.name) : T.batSell(b.name, this._when(sell._start)));
      else parts.push(T.batNormal(b.name));
    }
    for (const e of ctx.evs) {
      const first = future.find((s) => evCharging(s.geraete?.[e.id]));
      const dep = e.abfahrt ? new Date(e.abfahrt) : null;
      if (e.angesteckt === false) parts.push(T.evUnplugged(e.name));
      else if (first)
        parts.push(
          T.evCharge(
            e.name,
            first === future[0] ? "" : this._when(first._start),
            e.ziel_soc_pct ? this._fmt(e.ziel_soc_pct) : "",
            dep && !isNaN(dep) ? this._when(dep) : "",
          ),
        );
      else parts.push(T.evIdle(e.name));
    }
    return parts.join(" ");
  }

  // ---------------------------------------------------------------- Grafik
  _chart(d, ctx) {
    const T = this._t;
    const width = Math.max(240, (this._width || this.getBoundingClientRect().width || 600) - 32);
    const narrow = width < 440;
    const padL = 30;
    const padR = 10;
    const n = d.slots.length;
    const t0 = d.slots[0]._start.getTime();
    const t1 = d.slots[n - 1]._end.getTime();
    const x = (t) => padL + ((t - t0) / (t1 - t0)) * (width - padL - padR);
    const xs = (s) => x(s._start.getTime());
    const xe = (s) => x(s._end.getTime());
    const xm = (s) => (xs(s) + xe(s)) / 2;
    this._geo = { width, padL, padR, t0, t1, x };
    const { batteries, evs } = ctx;
    const devices = [...batteries, ...evs];

    // Senkrechte Hilfslinien, die in jedem Feld gleich liegen
    const now = Date.now();
    const xn = now >= t0 && now <= t1 ? x(now) : null;
    const dayX = d.slots.filter((s, i) => i > 0 && s._start.getHours() === 0 && s._start.getMinutes() === 0).map(xs);
    const guides = (h) =>
      dayX.map((xx) => `<line class="day" x1="${f1(xx)}" x2="${f1(xx)}" y1="0" y2="${h}"/>`).join("") +
      (xn != null ? `<line class="now" x1="${f1(xn)}" x2="${f1(xn)}" y1="0" y2="${h}"/>` : "") +
      `<line class="hover" x1="0" x2="0" y1="0" y2="${h}" visibility="hidden"/>`;
    const svg = (h, inner, cls = "") =>
      `<svg class="p ${cls}" viewBox="0 0 ${width} ${h}" width="100%" height="${h}" preserveAspectRatio="none" aria-hidden="true">${inner}</svg>`;
    const key = (cls, label, color) =>
      `<span class="k"><i class="${cls}"${color ? ` style="--c:var(${color})"` : ""}></i>${esc(label)}</span>`;
    const head = (title, unit, keys = "") =>
      `<div class="ph"><span class="pt">${esc(title)}${unit ? ` <span class="pu">${esc(unit)}</span>` : ""}</span>${
        keys ? `<span class="keys">${keys}</span>` : ""
      }</div>`;
    const yAxis = (ticks, y, h, label = (v) => this._fmt(v, v % 1 ? 1 : 0)) =>
      ticks
        .map(
          (v) =>
            `<line class="grid" x1="${padL}" x2="${width - padR}" y1="${f1(y(v))}" y2="${f1(y(v))}"/>` +
            `<text class="ax l" x="${padL - 6}" y="${f1(Math.max(9, y(v) + 3.5))}">${label(v)}</text>`,
        )
        .join("") + `<line class="base" x1="${padL}" x2="${width - padR}" y1="${h - 0.5}" y2="${h - 0.5}"/>`;

    let html = "";

    // --- Feld 1: Sonne und Verbrauch (kWh pro Stunde) ---
    {
      const h = narrow ? 104 : 128;
      const top = 8;
      const perHour = (wh, s) => (wh || 0) / 1000 / (s._h || 1);
      const max = Math.max(0.5, ...d.slots.map((s) => Math.max(perHour(s.pv_wh, s), perHour(s.last_wh, s))));
      const ticks = niceTicks(max);
      const yMax = Math.max(max, ticks[ticks.length - 1] || max);
      const y = (v) => h - (v / yMax) * (h - top);
      const curve = (val) => {
        const pts = d.slots.map((s) => [xm(s), y(val(s))]);
        pts.unshift([x(t0), pts[0][1]]);
        pts.push([x(t1), pts[pts.length - 1][1]]);
        return smooth(pts);
      };
      const pv = curve((s) => perHour(s.pv_wh, s));
      let inner = yAxis(ticks, y, h);
      inner += `<path class="pvfill" d="${pv} L${f1(x(t1))},${h} L${f1(x(t0))},${h} Z"/><path class="pvline" d="${pv}"/>`;
      inner += `<path class="load" d="${curve((s) => perHour(s.last_wh, s))}"/>`;
      inner += guides(h);
      html += head(T.pEnergy, T.uEnergy, key("sq", T.sun, "--eos-sun") + key("ln dash", T.load, "--eos-load")) + svg(h, inner);
    }

    // --- Feld 2: Ladestände (%) ---
    if (devices.some((dev) => d.slots.some((s) => s.geraete?.[dev.id]?.soc_pct != null))) {
      const h = narrow ? 76 : 88;
      const top = 8;
      const y = (v) => h - (Math.max(0, Math.min(100, v)) / 100) * (h - top);
      let inner = yAxis([50, 100], y, h, (v) => `${v}`);
      let dots = "";
      const keys = [];
      const line = (dev, cls, color) => {
        const pts = d.slots.filter((s) => s.geraete?.[dev.id]?.soc_pct != null).map((s) => [xs(s), y(s.geraete[dev.id].soc_pct)]);
        if (pts.length < 2) return;
        inner += `<path class="${cls}" d="${smooth(pts)}"/>`;
        const c = ctx.cur.geraete?.[dev.id]?.soc_pct;
        if (c != null && xn != null) dots += `<circle class="dot ${cls}d" cx="${f1(xs(ctx.cur))}" cy="${f1(y(c))}" r="4"/>`;
        keys.push(key(cls === "soc" ? "ln" : "ln dash", dev.name, color));
      };
      batteries.forEach((b) => line(b, "soc", "--eos-bat"));
      evs.forEach((e) => line(e, "evsoc", "--eos-ev"));
      inner += guides(h) + dots;
      html += head(T.pSoc, T.uSoc, keys.join("")) + svg(h, inner);
    }

    // --- Feld 3: Strompreis (nur wenn er sich ändert; beim Festpreis steht er oben in der Kachel) ---
    if (!ctx.fixed) {
      const h = 56;
      const top = 8;
      const lo = Math.min(0, ctx.pMin * 100);
      const hi = ctx.pMax * 100;
      const ticks = niceTicks(hi).slice(-2);
      const y = (v) => h - ((v - lo) / (hi - lo)) * (h - top);
      let inner = yAxis(ticks, y, h);
      d.slots.forEach((s) => {
        if (s.preis_eur_kwh == null) return;
        const w = Math.max(1, Math.min(24, xe(s) - xs(s) - 2));
        const yy = y(s.preis_eur_kwh * 100);
        const y0 = y(0);
        inner += `<rect class="pr ${ctx.priceClass(s.preis_eur_kwh)}" x="${f1(xm(s) - w / 2)}" y="${f1(Math.min(yy, y0))}" width="${f1(
          w,
        )}" height="${f1(Math.max(1.5, Math.abs(y0 - yy)))}" rx="${Math.min(2, w / 2)}"/>`;
      });
      inner += guides(h);
      const keys = ["cheap", "mid", "dear"].map((c) => `<span class="k"><i class="sq pk ${c}"></i>${esc(T[c])}</span>`).join("");
      html += head(T.pPrice, T.uPrice, keys) + svg(h, inner);
    }

    // --- Feld 4: Was tun Akku und Auto wann? (ein Band je Gerät) ---
    if (devices.length) {
      const rowH = 22;
      const gap = 6;
      const h = devices.length * (rowH + gap) - gap + 2;
      const used = [];
      let inner = `<defs><pattern id="eos-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect class="hbg" width="6" height="6"/><line class="hln" x1="0" y1="0" x2="0" y2="6"/></pattern></defs>`;
      devices.forEach((dev, row) => {
        const y = row * (rowH + gap) + 1;
        const groupOf = (s) => {
          const st = s.geraete?.[dev.id];
          if (dev.typ === "eauto") return evCharging(st) ? "ev_charge" : "ev_idle";
          return MODE_GROUP[st?.modus] || "normal";
        };
        // gleiche Zustände nebeneinander zu einem Abschnitt zusammenfassen
        const runs = [];
        d.slots.forEach((s) => {
          const g = groupOf(s);
          const lastRun = runs[runs.length - 1];
          if (lastRun && lastRun.g === g) lastRun.b = xe(s);
          else runs.push({ g, a: xs(s), b: xe(s) });
        });
        runs.forEach((r, i) => {
          if (!used.includes(r.g)) used.push(r.g);
          const a = r.a + (i ? 1 : 0);
          const w = Math.max(2, r.b - a - (i < runs.length - 1 ? 1 : 0));
          inner += `<rect class="m m-${r.g}" x="${f1(a)}" y="${y}" width="${f1(w)}" height="${rowH}" rx="5"/>`;
          const label = T.groups[r.g];
          if (label.length * 6.2 + 14 <= w)
            inner += `<text class="ml ml-${r.g}" x="${f1(a + 8)}" y="${y + rowH / 2 + 4}">${esc(label)}</text>`;
        });
        inner += `<svg x="4" y="${y + 2}" width="18" height="18" class="bi"><title>${esc(dev.name)}</title>${
          dev.typ === "eauto" ? ICON_PATH.car : ICON_PATH.battery
        }</svg>`;
      });
      inner += guides(h);
      const order = ["normal", "charge", "hold", "discharge", "ev_charge", "ev_idle"].filter((g) => used.includes(g));
      html +=
        head(T.pModes, "", order.map((g) => `<span class="k"><i class="sq mk m-${g}"></i>${esc(T.groups[g])}</span>`).join("")) +
        svg(h, inner, "modes");
    }

    // --- Zeitachse: Uhrzeiten, „Jetzt“ und die Tage ---
    {
      const h = 34;
      let inner = "";
      const pxPerHour = ((width - padL - padR) / (t1 - t0)) * 3600e3;
      const tickLabel = (dt) => (T === STR.de ? `${dt.getHours()} Uhr` : `${dt.getHours()}:00`);
      const minGap = T === STR.de ? 46 : 42;
      const every = [1, 2, 3, 4, 6, 12, 24].find((k) => k * pxPerHour >= minGap) || 24;
      let nowW = 0;
      if (xn != null) {
        nowW = T.now.length * 6.6 + 4;
        const anchorX = Math.min(Math.max(xn, padL + nowW / 2 - 6), width - nowW / 2);
        inner += `<line class="now" x1="${f1(xn)}" x2="${f1(xn)}" y1="0" y2="4"/><text class="ax c nowl" x="${f1(anchorX)}" y="15">${esc(
          T.now,
        )}</text>`;
      }
      d.slots.forEach((s) => {
        const dt = s._start;
        if (dt.getMinutes() !== 0 || dt.getHours() % every !== 0) return;
        const xx = xs(s);
        if (xn != null && Math.abs(xx - xn) < nowW / 2 + 22) return;
        if (xx > width - 18) return;
        inner += `<line class="tick" x1="${f1(xx)}" x2="${f1(xx)}" y1="0" y2="4"/><text class="ax c" x="${f1(xx)}" y="15">${tickLabel(dt)}</text>`;
      });
      // Tagesnamen unter den Uhrzeiten, jeweils ab Tagesbeginn
      const dayStarts = [{ xx: padL, date: d.slots[0]._start }].concat(
        d.slots
          .filter((s, i) => i > 0 && s._start.getHours() === 0 && s._start.getMinutes() === 0)
          .map((s) => ({ xx: xs(s), date: s._start })),
      );
      dayStarts.forEach((ds, i) => {
        const end = i + 1 < dayStarts.length ? dayStarts[i + 1].xx : width - padR;
        const word = this._dayWord(ds.date);
        const label = word.charAt(0).toUpperCase() + word.slice(1);
        if (end - ds.xx < label.length * 6.4 + 6) return;
        inner += `<text class="ax dayl" x="${f1(ds.xx + (i ? 5 : 0))}" y="30">${esc(label)}</text>`;
        if (i) inner += `<line class="day" x1="${f1(ds.xx)}" x2="${f1(ds.xx)}" y1="0" y2="${h}"/>`;
      });
      html += svg(h, inner, "axis");
    }

    return `<div class="plot" tabindex="0" role="img" aria-label="${esc(T.chartLabel)}">${html}<div class="tip" hidden></div></div>`;
  }

  _recommendations(d, ctx) {
    const T = this._t;
    const future = d.slots.slice(ctx.nowIdx).filter((s) => s._start.getTime() < Date.now() + 24 * 3600e3);
    if (future.length < 3) return "";
    const slotH = future[0]._h || 1;
    const len = Math.max(1, Math.round(3 / slotH));
    let bestSun = null;
    let bestPrice = null;
    for (let i = 0; i + len <= future.length; i++) {
      const win = future.slice(i, i + len);
      const surplus = win.reduce((a, s) => a + ((s.pv_wh || 0) - (s.last_wh || 0)), 0);
      const price = win.reduce((a, s) => a + (s.preis_eur_kwh || 0), 0) / win.length;
      if (!bestSun || surplus > bestSun.v) bestSun = { v: surplus, win };
      if (!bestPrice || price < bestPrice.v) bestPrice = { v: price, win };
    }
    const span = (win) => {
      const a = win[0]._start;
      const b = win[win.length - 1]._end;
      if (win[0] === future[0]) return T.nowUntil(T.clock(b));
      const day = this._dayWord(a);
      return `${day.charAt(0).toUpperCase()}${day.slice(1)} ${T.range(a, b)}`;
    };
    const item = (cls, icon, title, text) =>
      `<div class="rec ${cls}"><span class="ti">${ICONS[icon]}</span><div><b>${esc(title)}</b><span>${esc(text)}</span></div></div>`;
    const items = [];
    const sunOk = bestSun && bestSun.v > 1000;
    if (sunOk) items.push(item("sun", "sun", span(bestSun.win), T.recSun));
    if (!ctx.fixed && bestPrice && (!sunOk || bestPrice.win[0] !== bestSun.win[0]))
      items.push(item("price cheap", "euro", span(bestPrice.win), T.recPrice(this._fmt(bestPrice.v * 100, 1))));
    const body = items.length ? `<div class="recs">${items.join("")}</div>` : `<p class="recnone">${esc(T.recNoneFixed)}</p>`;
    return `<section class="block"><h3>${esc(T.recTitle)}</h3><p class="h3sub">${esc(T.recSub)}</p>${body}</section>`;
  }

  // ---------------------------------------------------------------- Steuerung
  _controls(d) {
    const T = this._t;
    if (!d.devices.length) return "";
    const rows = d.devices
      .map((dev) => {
        const c = dev.steuerung || {};
        const icon = dev.typ === "eauto" ? ICONS.car || ICONS.cog : ICONS.battery || ICONS.cog;
        if (!c.art || c.art === "none") {
          return `<div class="cr none"><span class="ci">${icon}</span><span class="ct"><b>${esc(dev.name)}</b>
            <span>${esc(T.ctlNone)}</span></span>
            <button class="ca" type="button" data-nav="${esc(d.settingsUrl)}">${esc(T.ctlAssign)}${ICONS.arrow}</button></div>`;
        }
        const target = c.ziel_name ? `${c.ziel_name}` : c.ziel || "";
        const state = c.fehler ? "err" : c.automatik ? "on" : "dry";
        const word = c.fehler ? T.ctlErr : c.automatik ? T.ctlAuto : T.ctlDry;
        return `<div class="cr ${state}"><span class="ci">${icon}</span><span class="ct"><b>${esc(dev.name)} → ${esc(
          T.ctlArt[c.art] || c.art,
        )}</b><span title="${esc(c.ziel || "")}">${esc(target)}</span>
          <span class="cw"><i></i>${esc(word)}</span></span></div>`;
      })
      .join("");
    return `<section class="block ctl"><div class="cth">${esc(T.ctlTitle)}</div>${rows}</section>`;
  }

  // ---------------------------------------------------------------- Datenquellen
  _value(raw) {
    const T = this._t;
    if (raw == null || raw === "") return "";
    const text = String(raw).trim();
    if (text === "on") return T.yes;
    if (text === "off") return T.no;
    const m = text.match(/^(-?\d+(?:\.\d+)?)\s*(.*)$/);
    if (!m) return text;
    const v = Number(m[1]);
    const digits = Math.abs(v) >= 100 || Number.isInteger(v) ? 0 : Math.abs(v) >= 10 ? 1 : 2;
    return `${this._fmt(v, digits)}${m[2] ? ` ${m[2]}` : ""}`;
  }

  _sources(d) {
    const T = this._t;
    const groups = d.sources || [];
    const isBad = (e) => e.status === "liefert_nicht" || e.status === "fehlt";
    const all = groups.flatMap((g) => (g.eintraege || []).filter((e) => e.status !== "nicht_genutzt").map((e) => ({ ...e, bereich: g.bereich })));
    const bad = all.filter(isBad);
    // doppelte Wörter aus automatisch erzeugten Namen entfernen („DVhub DVhub PV“ -> „DVhub PV“)
    const tidy = (name) => String(name).split(/\s+/).filter((w, i, arr) => !i || w.toLowerCase() !== arr[i - 1].toLowerCase()).join(" ");
    const summary = bad.length
      ? `<span class="si bad">${ICONS.alert}</span><span class="st"><b>${esc(T.srcBad(bad.length))}</b><span>${bad
          .map((e) => `${esc(e.bereich)}: ${esc(e.rolle)}`)
          .join(" · ")}</span></span>`
      : `<span class="si ok">${ICONS.check}</span><span class="st"><b>${esc(T.srcOk(all.length))}</b></span>`;
    const rows = groups
      .map((g) => {
        const entries = (g.eintraege || [])
          .map((e) => {
            const cls = e.status === "ok" ? "ok" : e.status === "nicht_genutzt" ? "off" : "bad";
            const word = e.status === "ok" ? T.stOk : e.status === "nicht_genutzt" ? T.stUnused : e.status === "fehlt" ? T.stMissing : T.stBad;
            const icon = cls === "ok" ? ICONS.check : cls === "bad" ? ICONS.alert : ICONS.minus;
            const name = e.name ? tidy(e.name) : "";
            const right = cls === "ok" ? this._value(e.wert) || word : word;
            const second = e.hinweis || (cls === "off" ? "" : name);
            return `<div class="sr ${cls}"><span class="sd" title="${esc(word)}">${icon}</span>
              <span class="srr">${esc(e.rolle)}</span><span class="srv">${esc(right)}</span>
              ${second ? `<span class="srn" title="${esc(e.entity_id || "")}">${esc(e.hinweis && name ? `${name} – ${e.hinweis}` : second)}</span>` : ""}</div>`;
          })
          .join("");
        return `<div class="sg"><div class="sgh">${esc(g.bereich)}</div>${entries}</div>`;
      })
      .join("");
    const open = this._srcOpen != null ? this._srcOpen : bad.length > 0;
    return `<section class="block">
      <details class="src ${bad.length ? "bad" : ""}" ${open ? "open" : ""}><summary>${summary}<span class="more">${esc(T.srcDetails)}${ICONS.chevron}</span></summary>
        <div class="sgs">${rows}</div></details>
      <button class="cfg" type="button" data-nav="${esc(d.settingsUrl)}">${ICONS.cog}<span>${esc(T.settings)}</span>${ICONS.arrow}</button>
    </section>`;
  }

  // ---------------------------------------------------------------- Bedienung
  _wire(d) {
    const T = this._t;
    const root = this.shadowRoot;
    root.querySelectorAll("[data-nav]").forEach((el) =>
      el.addEventListener("click", () => {
        history.pushState(null, "", el.dataset.nav);
        window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
      }),
    );
    const details = root.querySelector("details.src");
    if (details) details.addEventListener("toggle", () => (this._srcOpen = details.open));

    const plot = root.querySelector(".plot");
    if (!plot) return;
    const first = plot.querySelector("svg.p");
    const tip = plot.querySelector(".tip");
    const hovers = plot.querySelectorAll(".hover");
    const g = this._geo;
    const ctx = this._ctx;
    const row = (keyCls, label, value) =>
      `<div class="tr"><i class="${keyCls}"></i><span>${esc(label)}</span><b>${esc(value)}</b></div>`;

    const hide = () => {
      this._hoverIdx = null;
      tip.hidden = true;
      hovers.forEach((h) => h.setAttribute("visibility", "hidden"));
    };
    const showIdx = (idx) => {
      const s = d.slots[idx];
      if (!s) return hide();
      this._hoverIdx = idx;
      const xmid = g.x((s._start.getTime() + s._end.getTime()) / 2);
      hovers.forEach((h) => {
        h.setAttribute("x1", xmid);
        h.setAttribute("x2", xmid);
        h.setAttribute("visibility", "visible");
      });
      const day = this._dayWord(s._start);
      let rows = `<div class="th">${esc(day.charAt(0).toUpperCase() + day.slice(1))}, ${esc(T.range(s._start, s._end))}</div>`;
      rows += row("tk sq sun", T.sun, `${this._fmt((s.pv_wh || 0) / 1000, 1)} kWh`);
      rows += row("tk ln dash load", T.load, `${this._fmt((s.last_wh || 0) / 1000, 1)} kWh`);
      if (s.preis_eur_kwh != null) {
        const pc = ctx.priceClass(s.preis_eur_kwh);
        rows += row(`tk sq pk ${pc}`, T.tipPrice, `${this._fmt(s.preis_eur_kwh * 100, 1)} ct${pc === "fixed" ? "" : ` · ${T[pc]}`}`);
      }
      for (const dev of d.devices) {
        const st = s.geraete?.[dev.id] || {};
        const ev = dev.typ === "eauto";
        const label = ev
          ? evCharging(st)
            ? T.evCharging(this._fmt((st.faktor || 0) * (dev.max_laden_kw || 0), 1))
            : T.evWaiting
          : T.modes[st.modus] || st.modus || "–";
        rows += `<div class="tr two"><i class="tk ln ${ev ? "dash ev" : "bat"}"></i><span>${esc(dev.name)}</span><b>${
          st.soc_pct != null ? `${this._fmt(st.soc_pct)} %` : ""
        }</b><em>${esc(label)}</em></div>`;
      }
      if (s.netzbezug_wh > 1) rows += row("tk none", T.fromGrid, `${this._fmt(s.netzbezug_wh / 1000, 1)} kWh`);
      if (s.einspeisung_wh > 1) rows += row("tk none", T.toGrid, `${this._fmt(s.einspeisung_wh / 1000, 1)} kWh`);
      tip.innerHTML = rows;
      tip.hidden = false;
      const r = first.getBoundingClientRect();
      const px = (xmid / g.width) * r.width;
      const tw = tip.offsetWidth;
      const left = px + 12 + tw <= r.width ? px + 12 : px - 12 - tw >= 0 ? px - 12 - tw : Math.min(Math.max(0, px - tw / 2), r.width - tw);
      tip.style.left = `${Math.max(0, left)}px`;
    };
    const idxAt = (clientX) => {
      const r = first.getBoundingClientRect();
      const px = ((clientX - r.left) / r.width) * g.width;
      const t = g.t0 + ((px - g.padL) / (g.width - g.padL - g.padR)) * (g.t1 - g.t0);
      return d.slots.findIndex((sl) => sl._start.getTime() <= t && t < sl._end.getTime());
    };
    plot.addEventListener("pointermove", (e) => {
      if (e.pointerType === "mouse" || e.buttons) showIdx(idxAt(e.clientX));
    });
    plot.addEventListener("pointerdown", (e) => {
      const idx = idxAt(e.clientX);
      // zweites Antippen derselben Stunde schließt die Infobox wieder
      if (e.pointerType !== "mouse" && idx === this._hoverIdx) hide();
      else showIdx(idx);
    });
    plot.addEventListener("pointerleave", (e) => {
      if (e.pointerType === "mouse") hide();
    });
    plot.addEventListener("keydown", (e) => {
      if (e.key === "Escape") return hide();
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const cur = this._hoverIdx == null ? ctx.nowIdx : this._hoverIdx + (e.key === "ArrowRight" ? 1 : -1);
      showIdx(Math.max(0, Math.min(d.slots.length - 1, cur)));
    });
    plot.addEventListener("blur", hide);
    // Infobox nach einer Aktualisierung der Daten wieder zeigen
    if (this._hoverIdx != null) {
      const keep = this._hoverIdx;
      requestAnimationFrame(() => {
        if (plot.isConnected && first.getBoundingClientRect().width) showIdx(keep);
      });
    }
  }
}

const ICON_PATH = {
  check: '<path fill="currentColor" d="M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z"/>',
  alert: '<path fill="currentColor" d="M1 21h22L12 2zm12-3h-2v-2h2zm0-4h-2v-4h2z"/>',
  minus: '<path fill="currentColor" d="M6 11h12v2H6z"/>',
  chevron: '<path fill="currentColor" d="M7.4 8.6 12 13.2l4.6-4.6L18 10l-6 6-6-6z"/>',
  arrow: '<path fill="currentColor" d="M8.6 16.6 13.2 12 8.6 7.4 10 6l6 6-6 6z"/>',
  up: '<path fill="currentColor" d="M12 5 5 13h4.5v6h5v-6H19z"/>',
  down: '<path fill="currentColor" d="M12 19 5 11h4.5V5h5v6H19z"/>',
  equal: '<path fill="currentColor" d="M5 8h14v2.5H5zm0 5.5h14V16H5z"/>',
  clock: '<path fill="currentColor" d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20m0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16m.5-13H11v6l5.2 3.2.8-1.3-4.5-2.7z"/>',
  cog: '<path fill="currentColor" d="M12 15.5A3.5 3.5 0 1 1 12 8.5a3.5 3.5 0 0 1 0 7m7.4-2.5.1-1-.1-1 2.1-1.6-2-3.5-2.5 1a7 7 0 0 0-1.7-1L15 3h-4l-.4 2.6a7 7 0 0 0-1.7 1l-2.5-1-2 3.5L6.5 11l-.1 1 .1 1-2.1 1.6 2 3.5 2.5-1a7 7 0 0 0 1.7 1L11 21h4l.4-2.6a7 7 0 0 0 1.7-1l2.5 1 2-3.5z"/>',
  battery: '<path fill="currentColor" d="M16 4h-1V2h-6v2H8a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2m0 16H8v-6h8z"/>',
  sun: '<path fill="currentColor" d="M12 7a5 5 0 1 1 0 10 5 5 0 0 1 0-10M12 2l2.4 3.4h-4.8zm0 20-2.4-3.4h4.8zM2 12l3.4-2.4v4.8zm20 0-3.4 2.4V9.6zM4.9 4.9l4.1.7-3.4 3.4zm14.2 14.2-4.1-.7 3.4-3.4zM4.9 19.1l.7-4.1 3.4 3.4zM19.1 4.9l-.7 4.1-3.4-3.4z"/>',
  euro: '<path fill="currentColor" d="M15 18.5A6.5 6.5 0 0 1 9.2 15H15l1-2H8.6a6 6 0 0 1 0-2H16l1-2H9.2A6.5 6.5 0 0 1 15 5.5c1.6 0 3.1.6 4.2 1.6L21 5.3A9 9 0 0 0 6.6 9H3l-1 2h4.1a9 9 0 0 0 0 2H3l-1 2h4.6A9 9 0 0 0 21 18.7l-1.8-1.8a6.4 6.4 0 0 1-4.2 1.6"/>',
  car: '<path fill="currentColor" d="M5 11l1.5-4.5h11L19 11m-1.5 5a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3m-11 0a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3M18.9 6c-.2-.6-.8-1-1.4-1h-11c-.7 0-1.2.4-1.4 1L3 12v8a1 1 0 0 0 1 1h1a1 1 0 0 0 1-1v-1h12v1a1 1 0 0 0 1 1h1a1 1 0 0 0 1-1v-8z"/>',
};
const ICONS = Object.fromEntries(
  Object.entries(ICON_PATH).map(([k, p]) => [k, `<svg viewBox="0 0 24 24" aria-hidden="true">${p}</svg>`]),
);
const STATUS_ICON = { cheap: ICONS.down, mid: ICONS.equal, dear: ICONS.up };

const STYLE = `
  :host {
    display: block;
    --eos-sun: #eda100; --eos-bat: #2a78d6; --eos-ev: #1baf7a; --eos-out: #eb6834;
    --eos-ink: var(--primary-text-color, #1f2937);
    --eos-ink2: var(--secondary-text-color, #6b7280);
    --eos-load: var(--secondary-text-color, #6b7280);
    --eos-line: var(--divider-color, rgba(127,127,127,.25));
    --eos-card: var(--ha-card-background, var(--card-background-color, #fff));
    --eos-soft: color-mix(in srgb, var(--eos-ink) 5%, transparent);
    --eos-quiet: color-mix(in srgb, var(--eos-ink) 11%, transparent);
    --eos-accent: var(--primary-color, #03a9f4);
    --eos-ok: var(--success-color, #43a047);
    --eos-warn: var(--warning-color, #ffa600);
    --eos-bad: var(--error-color, #db4437);
  }
  :host([dark]) { --eos-sun: #c98500; --eos-bat: #3987e5; --eos-ev: #199e70; --eos-out: #d95926; }
  * { box-sizing: border-box; }
  ha-card { display: block; padding: 16px; overflow: hidden; color: var(--eos-ink); line-height: 1.4; }
  svg { display: block; }
  h2, h3, p { margin: 0; }

  .head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 2px 12px; }
  .title { font-size: 1.35rem; font-weight: 600; line-height: 1.25; }
  .stamp { font-size: .8rem; color: var(--eos-ink2); }
  .stamp.stale { display: inline-flex; align-items: center; gap: 5px; align-self: center; padding: 3px 10px 3px 8px; border-radius: 999px;
                 font-weight: 600; color: var(--eos-ink); background: color-mix(in srgb, var(--eos-warn) 22%, transparent); }
  .stamp.stale svg { width: 15px; height: 15px; color: var(--eos-warn); }
  .story { font-size: 1.05rem; line-height: 1.5; margin: 8px 0 16px; text-wrap: pretty; }

  /* Kacheln mit den wichtigsten Werten */
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); gap: 8px; margin-bottom: 20px; }
  .tile { display: flex; align-items: flex-start; gap: 10px; padding: 10px 12px; border-radius: 14px; background: var(--eos-soft); min-width: 0; }
  .ti { --c: var(--eos-ink2); width: 32px; height: 32px; border-radius: 50%; display: grid; place-items: center; flex: none;
        color: var(--c); background: color-mix(in srgb, var(--c) 18%, transparent); }
  .ti svg { width: 19px; height: 19px; }
  .sun .ti { --c: var(--eos-sun); } .bat .ti { --c: var(--eos-bat); } .ev .ti { --c: var(--eos-ev); }
  .price.cheap .ti { --c: var(--eos-ok); } .price.mid .ti { --c: var(--eos-warn); } .price.dear .ti { --c: var(--eos-bad); }
  .tv { display: flex; flex-direction: column; min-width: 0; }
  .tv b { font-size: 1.2rem; font-weight: 600; line-height: 1.25; white-space: nowrap; }
  .tl { font-size: .82rem; overflow-wrap: anywhere; }
  .ts { font-size: .78rem; color: var(--eos-ink2); display: flex; align-items: center; gap: 3px; }
  .pm { display: inline-flex; } .pm svg { width: 13px; height: 13px; }

  /* Grafik */
  .plot { position: relative; touch-action: pan-y; outline: none; border-radius: 8px; -webkit-tap-highlight-color: transparent; }
  .plot:focus-visible { outline: 2px solid var(--eos-accent); outline-offset: 4px; }
  .ph { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 0 12px; margin: 14px 0 4px; }
  .ph:first-child { margin-top: 0; }
  .pt { font-size: .86rem; font-weight: 600; }
  .pu { font-weight: 400; color: var(--eos-ink2); font-size: .78rem; margin-left: 2px; }
  .keys { display: inline-flex; flex-wrap: wrap; gap: 0 12px; font-size: .78rem; color: var(--eos-ink2); }
  .k { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
  i.sq { display: inline-block; width: 11px; height: 11px; border-radius: 3px; background: var(--c); flex: none; }
  i.mk { box-shadow: inset 0 0 0 1px var(--eos-line); }
  i.ln { display: inline-block; width: 16px; height: 0; border-top: 3px solid var(--c); border-radius: 2px; flex: none; }
  i.ln.dash { border-top-style: dashed; border-top-width: 2px; }
  .grid { stroke: var(--eos-line); stroke-width: 1; opacity: .7; }
  .base { stroke: var(--eos-ink2); stroke-width: 1; opacity: .45; }
  .tick { stroke: var(--eos-ink2); stroke-width: 1; opacity: .45; }
  .ax { font-size: 11px; fill: var(--eos-ink2); font-variant-numeric: tabular-nums; }
  .ax.l { text-anchor: end; } .ax.c { text-anchor: middle; }
  .dayl { font-weight: 600; fill: var(--eos-ink); }
  .nowl { font-weight: 700; fill: var(--eos-accent); }
  .pvfill { fill: var(--eos-sun); opacity: .24; stroke: none; }
  .pvline { fill: none; stroke: var(--eos-sun); stroke-width: 2; stroke-linejoin: round; }
  .load { fill: none; stroke: var(--eos-load); stroke-width: 2; stroke-dasharray: 5 4; stroke-linecap: round; }
  .soc { fill: none; stroke: var(--eos-bat); stroke-width: 3; stroke-linejoin: round; stroke-linecap: round; }
  .evsoc { fill: none; stroke: var(--eos-ev); stroke-width: 2.5; stroke-dasharray: 7 5; stroke-linecap: round; }
  .dot { stroke: var(--eos-card); stroke-width: 2; }
  .socd { fill: var(--eos-bat); } .evsocd { fill: var(--eos-ev); }
  .day { stroke: var(--eos-ink2); stroke-width: 1; opacity: .5; }
  .now { stroke: var(--eos-accent); stroke-width: 2; }
  .hover { stroke: var(--eos-ink); stroke-width: 1; opacity: .55; }
  .pr.cheap, .pk.cheap { fill: var(--eos-ok); --c: var(--eos-ok); }
  .pr.mid, .pk.mid { fill: var(--eos-warn); --c: var(--eos-warn); }
  .pr.dear, .pk.dear { fill: var(--eos-bad); --c: var(--eos-bad); }
  .pk.fixed { --c: var(--eos-ink2); }
  .bi { color: var(--eos-ink2); }
  .m-normal, .m-ev_idle { fill: var(--eos-quiet); --c: var(--eos-quiet); }
  .m-charge { fill: var(--eos-bat); --c: var(--eos-bat); }
  .m-discharge { fill: var(--eos-out); --c: var(--eos-out); }
  .m-ev_charge { fill: var(--eos-ev); --c: var(--eos-ev); }
  rect.m-hold { fill: url(#eos-hatch); }
  .hbg { fill: var(--eos-quiet); } .hln { stroke: var(--eos-ink2); stroke-width: 2; opacity: .55; }
  i.mk.m-hold { background: repeating-linear-gradient(45deg, var(--eos-quiet) 0 2px, var(--eos-ink2) 2px 3.5px); }
  .ml { font-size: 11px; font-weight: 600; fill: #fff; pointer-events: none; }
  .ml-normal, .ml-ev_idle, .ml-hold { fill: var(--eos-ink2); font-weight: 500; }
  .ml-hold { paint-order: stroke; stroke: var(--eos-card); stroke-width: 3px; fill: var(--eos-ink); }
  svg.axis { margin-top: 2px; }

  /* Infobox zur Stunde */
  .tip { position: absolute; top: 22px; z-index: 2; pointer-events: none; width: max-content; min-width: 180px; max-width: min(250px, 100%);
         padding: 10px 12px; border-radius: 12px; font-size: .8rem; line-height: 1.35;
         background: var(--eos-card); color: var(--eos-ink);
         box-shadow: 0 6px 20px rgba(0,0,0,.22); border: 1px solid var(--eos-line); }
  .tip[hidden] { display: none; }
  .th { font-weight: 600; margin-bottom: 6px; }
  .tr { display: grid; grid-template-columns: 16px 1fr auto; column-gap: 8px; align-items: center; padding: 2px 0; }
  .tr span { color: var(--eos-ink2); }
  .tr b { font-weight: 600; text-align: right; white-space: nowrap; }
  .tr em { grid-column: 2 / 4; font-style: normal; font-size: .76rem; color: var(--eos-ink2); margin-top: -1px; }
  .tk.sun { --c: var(--eos-sun); } .tk.load { --c: var(--eos-load); } .tk.bat { --c: var(--eos-bat); } .tk.ev { --c: var(--eos-ev); }
  .tk.none { visibility: hidden; }

  /* Empfehlungen */
  .block { margin-top: 20px; }
  h3 { font-size: 1rem; font-weight: 600; }
  .h3sub { font-size: .82rem; color: var(--eos-ink2); margin-bottom: 8px; }
  .recs { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px; }
  .rec { display: flex; gap: 10px; align-items: center; padding: 10px 12px; border-radius: 14px; background: var(--eos-soft); }
  .rec b { display: block; font-size: 1rem; font-weight: 600; }
  .rec span:not(.ti) { color: var(--eos-ink2); font-size: .82rem; }
  .recnone { font-size: .88rem; color: var(--eos-ink2); padding: 10px 12px; border-radius: 14px; background: var(--eos-soft); }

  /* Steuerung */
  .ctl { display: flex; flex-direction: column; gap: 6px; }
  .cth { font-weight: 600; font-size: .9rem; margin-bottom: 2px; }
  .cr { display: flex; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 14px; background: var(--eos-soft); font-size: .88rem; }
  .cr.none { background: color-mix(in srgb, var(--eos-warn) 14%, transparent); }
  .ci { display: inline-flex; flex: none; color: var(--eos-ink2); } .ci svg { width: 22px; height: 22px; }
  .ct { display: flex; flex-direction: column; min-width: 0; flex: 1; }
  .ct b { font-weight: 600; }
  .ct span { font-size: .8rem; color: var(--eos-ink2); overflow: hidden; text-overflow: ellipsis; }
  .cw { display: inline-flex; align-items: center; gap: 6px; margin-top: 2px; }
  .cw i { width: 8px; height: 8px; border-radius: 50%; background: var(--eos-ink2); flex: none; }
  .cr.on .cw i { background: var(--eos-ok); } .cr.err .cw i { background: var(--eos-warn); }
  .cr.on .cw { color: var(--eos-ok); font-weight: 600; } .cr.err .cw { color: var(--eos-warn); font-weight: 600; }
  .ca { flex: none; display: inline-flex; align-items: center; gap: 2px; min-height: 36px; border: 0; border-radius: 12px; padding: 6px 8px 6px 12px;
        font: inherit; font-size: .84rem; font-weight: 600; cursor: pointer; color: var(--eos-accent);
        background: color-mix(in srgb, var(--eos-accent) 13%, transparent); }
  .ca svg { width: 18px; height: 18px; }
  .ca:focus-visible { outline: 2px solid var(--eos-accent); outline-offset: 2px; }

  /* Datenquellen */
  .src { border-radius: 14px; background: var(--eos-soft); }
  .src.bad { background: color-mix(in srgb, var(--eos-warn) 14%, transparent); }
  .src summary { cursor: pointer; display: flex; align-items: center; gap: 10px; padding: 10px 12px; font-size: .9rem; list-style: none; border-radius: 14px; }
  .src summary::-webkit-details-marker { display: none; }
  .src summary:focus-visible, .cfg:focus-visible { outline: 2px solid var(--eos-accent); outline-offset: 2px; }
  .si { display: inline-flex; flex: none; } .si svg { width: 22px; height: 22px; }
  .si.ok { color: var(--eos-ok); } .si.bad { color: var(--eos-warn); }
  .st { display: flex; flex-direction: column; min-width: 0; flex: 1; }
  .st b { font-weight: 600; } .st span { font-size: .8rem; color: var(--eos-ink2); }
  .more { display: inline-flex; align-items: center; gap: 2px; font-size: .8rem; color: var(--eos-ink2); flex: none; }
  .more svg { width: 18px; height: 18px; transition: transform .15s; }
  .src[open] .more svg { transform: rotate(180deg); }
  .sgs { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 4px 24px; padding: 0 12px 10px; }
  .sgh { font-weight: 600; font-size: .86rem; margin: 6px 0 2px; }
  .sr { display: grid; grid-template-columns: 16px minmax(0, 1fr) auto; column-gap: 8px; align-items: center; font-size: .82rem; padding: 3px 0; }
  .sd { display: inline-flex; } .sd svg { width: 15px; height: 15px; }
  .sr.ok .sd { color: var(--eos-ok); } .sr.bad .sd { color: var(--eos-warn); } .sr.off .sd { color: var(--eos-ink2); opacity: .7; }
  .srv { text-align: right; font-weight: 600; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .sr.off .srv, .sr.off .srr { font-weight: 400; color: var(--eos-ink2); }
  .sr.bad .srv { font-weight: 600; }
  .sr.bad .srn { white-space: normal; }
  .srn { grid-column: 2 / 4; font-size: .74rem; color: var(--eos-ink2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .cfg { margin-top: 8px; width: 100%; min-height: 44px; display: flex; align-items: center; gap: 10px; text-align: left;
         border: 0; border-radius: 14px; padding: 10px 12px; font: inherit; font-size: .92rem; font-weight: 600; cursor: pointer;
         color: var(--eos-accent); background: color-mix(in srgb, var(--eos-accent) 13%, transparent); }
  .cfg span { flex: 1; }
  .cfg svg { width: 22px; height: 22px; flex: none; }
  .cfg:hover { background: color-mix(in srgb, var(--eos-accent) 22%, transparent); }

  .foot { margin-top: 14px; font-size: .76rem; color: var(--eos-ink2); }
  .empty { display: flex; align-items: center; justify-content: center; gap: 10px; padding: 28px 8px; text-align: center; color: var(--eos-ink2); }
  .empty svg { width: 22px; height: 22px; flex: none; }
`;

if (!customElements.get("eos-plan-card")) {
  customElements.define("eos-plan-card", EosPlanCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "eos-plan-card",
    name: "EOS Energieplan",
    description: STR.de.cardDesc,
    preview: true,
  });
}
