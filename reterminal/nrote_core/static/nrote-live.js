/* nrote-live.js – napojení grafiky (index.html) na službu nrote-core přes WebSocket.
   nrote-core ho připojí na konec stránky. Bez nrote-core (náhled v prohlížeči, artefakt) se nic nemění
   a index.html dál simuluje stroj sám.

   V živém režimu (NR.live):
   - stav stroje, krok, kusy, doba cyklu a hlášení přicházejí z PLC (DB NR_HMI),
   - START / STOP / KVITACE / TSTOP / výchozí poloha jdou jako příkazy do PLC,
   - tlačítka panelu START/STOP/KVITACE/TSTOP vyhodnocuje přímo nrote-core (fungují i bez grafiky),
     F1–F4 a kolečko zůstávají grafice,
   - TOTAL STOP je bezpečnostní a vede drátem do PLC; grafika ho jen zobrazuje. */
(function () {
  'use strict';
  if (!/^https?:$/.test(location.protocol)) return;
  const H = window.HMI;            // rozhraní, které index.html vystavuje (S, STEPS, AL, render, …)
  if (!H) { console.warn('nrote-live: index.html nevystavuje window.HMI'); return; }
  const { S, STEPS, AL, render, toast, now, can } = H;
  const NR = window.NR = { live: false, ws: null, cfg: null, tags: {}, sim: false, sent: {}, sig: '' };
  const KIND = { error: 'e', material: 'm', info: 'i', warning: 'w' };
  const STATE = { init: 'stop', stopped: 'stop', ready: 'ready', run: 'run', stopping: 'run', material: 'run',
    error: 'error', tstop: 'estop', total_stop: 'estop', manual: 'stop', homing: 'homing' };

  /* ---------- kiosk: na reTerminalu jen displej 1280 × 720 bez náhledu fyzického panelu ---------- */
  if (/[?&]kiosk\b/.test(location.search)) {
    const st = document.createElement('style');
    st.textContent = 'html,body{margin:0;overflow:hidden;background:#000;cursor:none}' +
      'body .page{visibility:hidden}#rig{transform:none!important}' +
      '#scr{visibility:visible;position:fixed!important;left:0!important;top:0!important;z-index:9000;' +
      'transform-origin:0 0;transform:scale(var(--nrk,1))}';
    document.head.appendChild(st);
    const fitK = () => document.documentElement.style.setProperty('--nrk',
      Math.min(innerWidth / 1280, innerHeight / 720));
    addEventListener('resize', fitK); fitK();
  }

  function send(o) { if (NR.ws && NR.ws.readyState === 1) NR.ws.send(JSON.stringify(o)); }
  NR.send = send;
  NR.cmd = (cmd, arg) => send({ t: 'cmd', cmd, arg: arg || 0 });

  /* ---------- konfigurace stroje z machine.yaml ---------- */
  function applyConfig(c) {
    NR.cfg = c;
    try {
      if (Array.isArray(c.steps) && c.steps.length) { STEPS.length = 0; c.steps.forEach(s => STEPS.push(s)); }
      [...(c.alarms || []), ...(c.warnings || [])].forEach(a => {
        AL[a.code] = [KIND[a.kind] || 'e', a.text, a.detail || '', a.help || []];
      });
    } catch (e) { console.warn('nrote-live: konfigurace', e); }
  }

  /* ---------- stav z PLC → stav grafiky ---------- */
  function apply() {
    const t = NR.tags;
    const alive = !!t['plc.alive'];
    banner(alive ? '' : (t['plc.connected'] ? 'PLC neodpovídá (čítač života stojí)' :
      'Bez spojení s PLC' + (t['plc.error'] ? ' – ' + t['plc.error'] : '')));
    if (!alive) return;
    const name = t['plc.StateName'] || 'init';
    S.estop = !!t['plc.TotalStop'];
    S.state = STATE[name] || 'stop';
    S.stopReq = name === 'stopping' || !!t['plc.StopRequested'];
    S.homed = !!t['plc.Homed'];
    if (S.state === 'homing' && !S.hm) S.hm = { ph: 0, t: 0 };
    if (typeof t['plc.Step'] === 'number' && STEPS.length) S.step = Math.max(0, Math.min(STEPS.length - 1, t['plc.Step']));
    if (typeof t['plc.GoodParts'] === 'number') S.ok = t['plc.GoodParts'];
    if (typeof t['plc.BadParts'] === 'number') S.nok = t['plc.BadParts'];
    if (t['plc.CycleTime']) S.lastCyc = t['plc.CycleTime'];
    const codes = [...(t['plc.alarms'] || []), ...(t['plc.warnings'] || [])].filter(c => AL[c] || (AL[c] = ['e', c, '', []]));
    const keep = S.alarms.filter(a => codes.includes(a.c));
    S.alarms.filter(a => !codes.includes(a.c)).forEach(a => S.hist.push({ c: a.c, t: a.t, st: 'Kvitováno' }));
    codes.filter(c => !keep.some(a => a.c === c)).forEach(c => keep.unshift({ c, t: now(), ack: false }));
    S.alarms = keep;
    const sig = [S.state, S.estop, S.stopReq, S.homed, S.step, S.ok, S.nok, codes.join()].join('|');
    if (sig !== NR.sig) { NR.sig = sig; render(); }
  }

  let bannerEl = null;
  function banner(text) {
    if (!bannerEl) {
      bannerEl = document.createElement('div');
      bannerEl.style.cssText = 'position:fixed;left:0;right:0;top:0;z-index:9999;padding:14px 20px;font:600 20px system-ui;' +
        'background:#b91c1c;color:#fff;text-align:center;display:none;box-shadow:0 2px 12px #0008';
      document.body.appendChild(bannerEl);
    }
    bannerEl.textContent = text;
    bannerEl.style.display = text ? 'block' : 'none';
  }

  /* ---------- přesměrování ovládání do PLC ---------- */
  H.hook('start', o => function () {
    if (!NR.live) return o();
    if (!S.user && NR.cfg && NR.cfg.hmi && NR.cfg.hmi.require_login) return o(); // zobrazí výzvu k přihlášení
    NR.cmd('start');
  });
  H.hook('stop', o => function () { if (!NR.live) return o(); NR.cmd('stop'); });
  H.hook('ack', o => function () {
    if (!NR.live) return o();
    if (S.user && !can('ack')) return toast('Kvitaci poruch nemáte povolenou');
    NR.cmd('ack');
  });
  H.hook('homeStart', o => function () {
    if (!NR.live) return o();
    if (S.state === 'run') return toast('Nejprve zastavte stroj');
    NR.cmd('home');
  });
  H.hook('homeTick', o => function (dt) { if (!NR.live) return o(dt); });
  H.hook('espBtn', o => function (id) {
    if (NR.live && ['start', 'stop', 'ack', 'tstop'].includes(id)) return; // vyhodnotí nrote-core
    return o(id);
  });
  function capture(sel, fn) {
    const el = document.querySelector(sel);
    if (el) el.addEventListener('click', e => { if (NR.live) { e.stopImmediatePropagation(); e.preventDefault(); fn(); } }, true);
  }
  capture('#bTs', () => NR.cmd('tstop'));
  capture('#estop', () => toast('TOTAL STOP je bezpečnostní tlačítko – vyhodnocuje ho PLC'));

  /* ---------- přihlášený uživatel a rychlost → PLC ---------- */
  function hash(s) { let h = 0; for (const ch of String(s)) h = (h * 31 + ch.charCodeAt(0)) | 0; return Math.abs(h) % 2000000000; }
  setInterval(() => {
    if (!NR.live) return;
    const u = S.user ? { id: S.user.id, id_num: hash(S.user.card || S.user.id), name: S.user.name, role: S.user.role, level: S.user.lvl } : null;
    const k = JSON.stringify(u);
    if (k !== NR.sent.user) { NR.sent.user = k; send({ t: 'user', user: u }); }
    if (S.speed !== NR.sent.speed) { NR.sent.speed = S.speed; send({ t: 'speed', value: S.speed }); }
  }, 300);

  /* ---------- WebSocket ---------- */
  let retry = 0;
  function connect() {
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    NR.ws = ws;
    ws.onmessage = e => {
      const m = JSON.parse(e.data);
      if (m.t === 'hello') {
        retry = 0; NR.live = true; NR.sim = !!m.sim; NR.tags = m.tags || {}; NR.sent = {};
        applyConfig(m.config || {}); apply();
        toast(NR.sim ? 'Připojeno k nrote-core (simulace PLC)' : 'Připojeno k nrote-core', 'ok');
      } else if (m.t === 'tags') {
        Object.assign(NR.tags, m.tags); apply();
      } else if (m.t === 'event') {
        const ev = m.event;
        if (ev.kind === 'warn') toast(ev.text, 'wa');
        else if (ev.kind === 'login' && !S.user) { S.loginAsk = true; clearTimeout(S.laT); S.laT = setTimeout(() => { S.loginAsk = false; render(); }, 5000); render(); }
      }
    };
    ws.onclose = () => {
      if (NR.live) banner('Bez spojení se službou nrote-core');
      NR.live = false; NR.ws = null;
      setTimeout(connect, Math.min(5000, 500 * 2 ** retry++));
    };
  }
  connect();
})();
