/* nrote-live.js – napojení grafiky (index.html) na službu nrote-core přes WebSocket.
   nrote-core ho připojí na konec stránky. Bez nrote-core (náhled v prohlížeči, artefakt) se nic nemění
   a index.html dál simuluje stroj sám. Stránka otevřená ze služby stroj nikdy nesimuluje: bez spojení
   se službou ji celou zakryje hláška a ovládání nic nedělá.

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
    const bad = t['plc.invalid'] || [];
    banner(alive ? (bad.length ? 'PLC posílá neplatnou hodnotu: ' + bad.join(', ') : '') : (t['plc.connected'] ? 'PLC neodpovídá (čítač života stojí)' :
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

  /* ---------- bez spojení se službou: celá obrazovka, žádná simulace ---------- */
  let offEl = null;
  function offline(text) {
    if (!offEl) {
      offEl = document.createElement('div');
      offEl.id = 'nr-offline';
      offEl.style.cssText = 'position:fixed;inset:0;z-index:10000;display:flex;align-items:center;justify-content:center;' +
        'background:#0b1118;color:#fff;font:600 34px/1.4 system-ui;text-align:center;padding:40px;white-space:pre-line';
      document.body.appendChild(offEl);
    }
    offEl.textContent = text;
    offEl.style.display = text ? 'flex' : 'none';
    if (text) { S.state = 'stop'; S.stopReq = false; S.single = false; S.hm = null; NR.sig = ''; M.goal = null; M.queue = []; }
  }
  const refuse = () => toast('Bez spojení se službou terminálu', 'wa');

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
    if (!NR.live) return refuse();
    if (!S.user && NR.cfg && NR.cfg.hmi && NR.cfg.hmi.require_login) return o(); // zobrazí výzvu k přihlášení
    NR.cmd('start');
  });
  H.hook('stop', o => function () { if (!NR.live) return refuse(); NR.cmd('stop'); });
  H.hook('ack', o => function () {
    if (!NR.live) return refuse();
    if (S.user && !can('ack')) return toast('Kvitaci poruch nemáte povolenou');
    NR.cmd('ack');
  });
  H.hook('homeStart', o => function () {
    if (!NR.live) return refuse();
    if (S.state === 'run') return toast('Nejprve zastavte stroj');
    NR.cmd('home');
  });
  H.hook('homeTick', o => function () { /* výchozí polohu řídí PLC */ });
  H.hook('espBtn', o => function (id) {
    if (!NR.live || ['start', 'stop', 'ack', 'tstop'].includes(id)) return; // vyhodnotí nrote-core
    return o(id);
  });
  /* ---------- servis: ruční pohyby do PLC (Hmi.ManualIndex/Cmd/Speed/Target) ----------
     Příkaz platí v PLC jen 0,4 s, proto se posílá každých 150 ms, dokud je tlačítko držené
     nebo dokud pohon nedojede (mrtvý muž). */
  const M = { goal: null, queue: [] };
  const actIdx = id => { const a = (NR.cfg && NR.cfg.actuators || []).find(x => x.id === id); return a ? a.index : -1; };
  const act = id => NR.tags['plc.act.' + id] || null;
  function goal(id, cmd, opts) {
    const index = actIdx(id);
    if (index < 0) return toast(`Pohon ${id} není v konfiguraci stroje`);
    M.goal = Object.assign({ id, index, cmd, speed: 0, target: 0, until: performance.now() + 20000 }, opts || {});
  }
  H.hook('drvOp', o => function (f) {
    if (!NR.live) return refuse();
    const [c, v] = String(f).split(':');
    if (['dprev', 'dnext', 'xon'].includes(c)) return o(f);       // jen výběr a stav obrazovky
    if (!H.canMan()) return;
    if (c === 'cy' || c === 'cyt') {
      const k = c === 'cy' ? +v : S.selCy; S.selCy = k;
      const a = act(H.CY[k].id), work = !(a && a.status === 3);
      goal(H.CY[k].id, work ? 3 : 4, { done: x => x.status === (work ? 3 : 2), until: performance.now() + 5000 });
    } else if (c === 'cyhome') {
      M.queue = H.CY.map(cy => cy.id).filter(id => (act(id) || {}).status === 3);
      M.goal = null;
    } else if (c === 'm1') {
      S.m1 = +v;
      if (+v) goal('M1', +v > 0 ? 1 : 2, { speed: () => S.hz, until: Infinity, keep: () => S.m1 === +v && S.screen === 'servis' });
      else if (M.goal && M.goal.id === 'M1') M.goal = null;
    } else if (c === 'xref') goal('X1', 4, { done: x => x.status === 2 });
    else if (c === 'xgo') goal('X1', 5, { target: +v, done: x => Math.abs(x.pos - +v) < 0.5 && !x.speed });
    else if (c === 'r') {
      const a = act('R1'), p = a ? a.pos : 0, t = Math.round(p / 90) * 90 + 90 * (+v);
      goal('R1', 5, { target: t, done: x => Math.abs(((x.pos - t) % 360 + 360) % 360) < 0.5 && !x.speed });
    } else if (c === 'rref') goal('R1', 4, { done: x => x.status === 2 });
    render();
  });
  const HOLD = { jp: ['X1', 1], jm: ['X1', 2], rjp: ['R1', 1], rjm: ['R1', 2], mjf: ['M1', 1], mjr: ['M1', 2] };
  setInterval(() => {
    if (!NR.live) return;
    let m = null;
    const h = HOLD[H.hold];
    if (h) m = { index: actIdx(h[0]), cmd: h[1], speed: h[0] === 'M1' ? S.jogHz : 0 };
    else if (S.screen === 'servis' && S.drv === 'X1' && S.jog) m = { index: actIdx('X1'), cmd: S.jog > 0 ? 1 : 2, speed: Math.abs(S.jog) * 60 };
    else {
      if (!M.goal && M.queue.length) { const id = M.queue.shift(); goal(id, 4, { done: x => x.status === 2, until: performance.now() + 5000 }); }
      const g = M.goal;
      if (g) {
        const a = act(g.id);
        const over = performance.now() > g.until || (g.keep && !g.keep()) || (g.done && a && g.done(a));
        if (over) M.goal = null;
        else m = { index: g.index, cmd: g.cmd, speed: typeof g.speed === 'function' ? g.speed() : g.speed, target: g.target };
      }
    }
    if (m && m.index >= 0) send(Object.assign({ t: 'manual' }, m));
  }, 150);
  /* stav pohonů z PLC přepíše simulaci obrazovky Servis (volá se z tick() v index.html) */
  NR.onTick = function () {
    H.CY.forEach((cy, k) => {
      const a = act(cy.id); if (!a) return;
      if (a.status === 3 || a.status === 2) { const t = a.status === 3 ? 1 : 0; if (H.CYS[k].t !== t) { H.CYS[k].t = t; H.CYS[k].el = 0; } }
    });
    const x = act('X1');
    if (x && x.pos !== null) { S.ax = x.pos; S.xtgt = null; S.refRun = false; S.axRef = x.status !== 5; }
    const r = act('R1');
    if (r && r.pos !== null) { S.rang = S.rtgt = r.pos; S.rhome = false; S.rref = r.status !== 5; }
    const m1 = act('M1');
    if (m1 && !(M.goal && M.goal.id === 'M1') && !HOLD[H.hold]) S.m1 = Math.sign(m1.speed || 0);
  };

  /* ---------- uživatelé a RFID čtečka ---------- */
  function usersJson() { return JSON.stringify(H.USERS.map(u => ({ id: u.id, name: u.name, role: u.role, lvl: u.lvl, card: u.card, off: !!u.off }))); }
  function applyUsers(list) {
    H.USERS.length = 0;                      // ukázkové uživatele náhledu nikdy neposílat do služby
    (Array.isArray(list) ? list : []).forEach(u => H.USERS.push(Object.assign({ last: '' }, u)));
    NR.sent.users = usersJson();
  }
  setInterval(() => {
    if (!NR.live) return;
    const j = usersJson();
    if (j !== NR.sent.users) { NR.sent.users = j; send({ t: 'users', users: JSON.parse(j) }); }
    if (!!S.cardWait !== NR.sent.cardWait) { NR.sent.cardWait = !!S.cardWait; send({ t: 'rfid_assign', on: !!S.cardWait }); }
  }, 1000);
  function rfid(ev) {
    const pad = document.querySelector('#rpad');
    if (pad) { pad.classList.remove('read'); void pad.offsetWidth; pad.classList.add('read'); }
    if (ev.action === 'login') {
      const u = H.USERS.find(x => x.id === ev.user_id);
      if (u) { S.user = u; S.loginAsk = false; toast(`Přihlášen: ${u.name} (${u.role})`, 'ok'); }
    } else if (ev.action === 'logout') {
      S.user = null; if (S.screen === 'servis' || S.screen === 'users') S.screen = 'main'; toast('Odhlášeno');
    } else if (ev.action === 'assign') {
      const u = H.USERS[S.selU];
      if (u) {
        const other = H.USERS.find(x => x !== u && x.card && x.card.replace(/\W/g, '') === ev.card.replace(/\W/g, ''));
        if (other) toast(`Karta už patří uživateli ${other.name}`, 'wa');
        else { u.card = ev.card; toast(`Karta přiřazena: ${u.name}`, 'ok'); }
      }
      S.cardWait = false;
    } else toast(ev.text, 'wa');
    render();
  }

  function capture(sel, fn) {
    const el = document.querySelector(sel);
    if (el) el.addEventListener('click', e => { e.stopImmediatePropagation(); e.preventDefault(); if (NR.live) fn(); else refuse(); }, true);
  }
  capture('#bTs', () => NR.cmd('tstop'));
  capture('#estop', () => toast('TOTAL STOP je bezpečnostní tlačítko – vyhodnocuje ho PLC'));

  /* ---------- přihlášený uživatel a rychlost → PLC ---------- */
  function hash(s) { let h = 0; for (const ch of String(s)) h = (h * 31 + ch.charCodeAt(0)) | 0; return Math.abs(h) % 2000000000; }
  setInterval(() => {
    if (!NR.live) return;
    /* přihlašuje služba podle karty; odsud jde jen odhlášení (v simulaci i přihlášení z náhledu) */
    const u = S.user ? { id: S.user.id, id_num: hash(S.user.card || S.user.id), name: S.user.name, role: S.user.role, level: S.user.lvl } : null;
    const k = JSON.stringify(u);
    if (k !== NR.sent.user) { NR.sent.user = k; if (!u || NR.sim) send({ t: 'user', user: u }); }
    if (S.speed !== NR.sent.speed) { NR.sent.speed = S.speed; send({ t: 'speed', value: S.speed }); }
  }, 300);

  /* ---------- WebSocket ---------- */
  let retry = 0;
  function connect() {
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    NR.ws = ws;
    ws.onmessage = e => {
      const m = JSON.parse(e.data);
      if (m.t === 'error') return toast(m.error, 'wa');
      if (m.t === 'hello') {
        retry = 0; NR.live = true; offline(''); NR.sim = !!m.sim; NR.tags = m.tags || {}; NR.sent = {};
        applyConfig(m.config || {}); applyUsers(m.users);
        const cu = NR.tags['hmi.user'];         // kdo je přihlášený, ví služba (po jejím restartu nikdo)
        S.user = (cu && H.USERS.find(x => x.id === cu.id)) || null;
        apply(); render();
        toast(NR.sim ? 'Připojeno k nrote-core (simulace PLC)' : 'Připojeno k nrote-core', 'ok');
      } else if (m.t === 'tags') {
        Object.assign(NR.tags, m.tags); apply();
      } else if (m.t === 'event') {
        const ev = m.event;
        if (ev.kind === 'warn') toast(ev.text, 'wa');
        else if (ev.kind === 'rfid') rfid(ev);
        else if (ev.kind === 'gesture') {               // gesto CAN-TOUCH s akcí pro grafiku (hmi: v machine.yaml)
          const a = String(ev.action || '');
          if (/^f[1-4]$/.test(a)) H.fkey(+a[1] - 1);
          else if (a === 'wheel') H.wstep(ev.gesture === 'rotate_ccw' ? -1 : 1);   // krok kolečka HMI
          else if (a.startsWith('nav:')) H.act('nav', a.slice(4));
        }
        else if (ev.kind === 'login' && !S.user) { S.loginAsk = true; clearTimeout(S.laT); S.laT = setTimeout(() => { S.loginAsk = false; render(); }, 5000); render(); }
      }
    };
    ws.onclose = () => {
      NR.live = false; NR.ws = null;
      offline('Bez spojení se službou terminálu\nStav stroje není známý. Spojení se obnovuje…');
      setTimeout(connect, Math.min(5000, 500 * 2 ** retry++));
    };
  }
  offline('Připojuji se ke službě terminálu…');
  connect();
})();
