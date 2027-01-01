'use strict';
// จอไม่ถือกุญแจหรือตัดสินสิทธิ์อะไรเอง: ทุกอย่างถามเซิร์ฟเวอร์ และลบข้อมูลส่วนตัวทิ้งเมื่อซ่อนจอ
const $ = (id) => document.getElementById(id);
const main = $('main');
let S = null, page = 'home', view = 'week', cal = null, calStart = null, skew = 0, failed = 0, goodAt = 0;
let night = null, autoNight = null, lastTouch = Date.now(), lastSent = 0, down = false, dirty = false, drawn = '';
let pin = null, noticeUntil = 0;
const wanted = {};                                     // ปุ่มที่เพิ่งกด รอ HA ยืนยัน

// ---------- เครื่องมือ ----------
function el(tag, cls, ...kids) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  for (const k of kids.flat(9)) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}
function btn(cls, tap, ...kids) {
  const b = el('button', cls, ...kids);
  b.type = 'button';
  b.onclick = tap;
  return b;
}
function pos(e, o) { for (const k in o) e.style[k] = o[k]; return e; }
const SVG = 'http://www.w3.org/2000/svg';
function sv(tag, attrs, text) {
  const e = document.createElementNS(SVG, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text !== undefined) e.textContent = text;
  return e;
}
async function api(path, body) {
  const ctl = new AbortController(), t = setTimeout(() => ctl.abort(), 12000);
  try {
    const r = await fetch(path, body === undefined ? { signal: ctl.signal, cache: 'no-store' } : {
      method: 'POST', signal: ctl.signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    return { status: r.status, data: await r.json() };
  } finally { clearTimeout(t); }
}
const clockNow = () => new Date(Date.now() + skew);
const fmt = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Bangkok', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const hhmm = (d) => fmt.format(d);
const iso = (d) => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Bangkok', year: 'numeric', month: '2-digit', day: '2-digit' }).format(d);
function shift(day, n, months) {
  const [y, m, d] = day.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1 + (months ? n : 0), months ? 1 : d + n)).toISOString().slice(0, 10);
}
function notice(text) { noticeUntil = Date.now() + 5000; $('alert').textContent = text; $('alert').hidden = false; }

// ---------- รับข้อมูล ----------
async function poll() {
  try {
    const r = await api('/api/state');
    if (r.status !== 200) throw new Error('state');
    take(r.data);
  } catch (e) {
    failed += 1;
    draw();
  }
}
function take(d) {
  const was = S && S.unlocked;
  S = d; failed = 0; goodAt = Date.now();
  skew = new Date(d.now).getTime() - Date.now();
  if (autoNight !== d.night) { autoNight = d.night; night = d.night; }
  if (was && !d.unlocked) forget();
  for (const r of d.rooms) for (const i of r.items) {
    const w = wanted[i.id];
    if (w && (i.on === w.on || Date.now() > w.until)) delete wanted[i.id];
    else if (w) i.on = w.on;
  }
  draw();
}
function forget() {                                    // ล็อกแล้ว: ไม่เหลือตารางบินค้างในหน้า
  cal = null; calStart = null; view = 'week';
  if (page === 'calendar' || page === 'gate') page = 'home';
  closeModal();
}
async function loadCal() {
  const start = calStart || iso(clockNow()), key = view + start;
  try {
    const r = await api(`/api/calendar?view=${view}&start=${start}`);
    if (r.status === 403) { S.unlocked = false; forget(); draw(); return; }
    if (r.status === 200 && key === view + (calStart || iso(clockNow()))) { cal = { ...r.data, view, start }; draw(); }
  } catch (e) { failed += 1; draw(); }
}

// ---------- คำสั่ง ----------
async function flip(i) {
  const on = !i.on;
  i.on = on; wanted[i.id] = { on, until: Date.now() + 8000 };
  draw();
  let ok = false;
  try { ok = (await api('/api/switch', { id: i.id, on })).status === 200; } catch (e) { /* แจ้งด้านล่าง */ }
  if (!ok) { delete wanted[i.id]; i.on = !on; notice(`${i.name} did not respond. Use the wall switch.`); draw(); }
}
async function allOff() {
  let ok = false;
  try { ok = (await api('/api/all-off', {})).status === 200; } catch (e) { /* แจ้งด้านล่าง */ }
  notice(ok ? 'Lights and fans are turning off.' : 'Home Assistant did not respond.');
  setTimeout(poll, 800);
}
async function hide() {
  forget(); page = 'home';
  if (S) { S.unlocked = false; delete S.next; delete S.strip; delete S.gate; }
  main.replaceChildren(); drawn = '';
  $('idle').hidden = false;
  tick();
  try { await api('/api/lock', {}); } catch (e) { /* เซิร์ฟเวอร์ล็อกเองเมื่อครบเวลา */ }
}
function go(p) {
  if (S && !S.unlocked && (p === 'calendar' || p === 'gate')) { askPin('Enter PIN to open', () => go(p)); return; }
  page = p;
  if (p === 'calendar') { cal = null; calStart = null; view = 'week'; loadCal(); }
  draw();
}

// ---------- PIN ----------
function closeModal() { pin = null; $('modal').hidden = true; $('modal').replaceChildren(); }
function askPin(title, done, send) { pin = { title, digits: '', msg: '', done, send, busy: false }; drawPin(); }
function drawPin() {
  const n = Math.max(4, pin.digits.length);
  const keys = ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'Cancel', '0', 'OK'].map((k) => {
    const b = btn(k.length > 1 ? 'word' : '', () => key(k), k);
    b.disabled = pin.busy || (k === 'OK' && pin.digits.length < 4);
    return b;
  });
  const s = el('section', 'pin', el('h1', '', pin.title), el('div', pin.msg ? 'warn' : 'mut', pin.msg || 'Adults only'),
    el('div', 'dots', '●'.repeat(pin.digits.length) + '○'.repeat(n - pin.digits.length)), el('div', 'keys', keys));
  s.setAttribute('role', 'dialog');
  $('modal').replaceChildren(s); $('modal').hidden = false;
}
async function key(k) {
  if (k === 'Cancel') { closeModal(); return; }
  if (k !== 'OK') { if (pin.digits.length < 12) pin.digits += k; pin.msg = ''; drawPin(); return; }
  const p = pin, code = p.digits;
  p.busy = true; p.digits = ''; drawPin();
  let r = null;
  try { r = await (p.send ? p.send(code) : api('/api/unlock', { pin: code })); } catch (e) { /* แจ้งด้านล่าง */ }
  if (pin !== p) return;                               // กดยกเลิกหรือจอล็อกไประหว่างรอ
  if (r && r.status === 200) {
    closeModal();
    if (!p.send) { S.unlocked = true; await poll(); }
    p.done();
    return;
  }
  p.busy = false;
  p.msg = !r || r.status > 499 ? 'The home system did not respond' : r.data.wait ? `Too many tries. Wait ${r.data.wait} seconds` :
    r.status === 401 ? 'Wrong PIN, try again' : 'Locked. Close this and try again';
  drawPin();
}
function details(n) {
  const d = cal && cal.details[n];
  if (!d) return;
  const s = el('section', '', el('h1', '', d.title), d.lines.map(([k, v]) => el('div', 'kv', el('span', '', k), el('b', '', v))),
    btn('btn main', closeModal, 'Close'));
  s.setAttribute('role', 'dialog');
  $('modal').replaceChildren(s); $('modal').hidden = false;
}

// ---------- หน้า ----------
const switchBtn = (i, name) => {
  const b = btn('sw', () => flip(i), el('span', '', name), el('b', '', !i.ok ? 'Offline' : i.on ? 'On' : 'Off'));
  b.setAttribute('aria-pressed', String(i.on && i.ok));
  b.disabled = !i.ok;
  return b;
};
const lockCard = (t) => btn('card locked', () => askPin('Enter PIN to open', draw), el('b', '', t), el('span', 'mut', 'Touch to enter PIN'));

const PAGES = {
  home() {
    const w = S.weather, items = S.rooms.flatMap((r) => r.items.map((i) => ({ i, room: r.name })));
    const bits = [w.t !== null && w.t !== undefined ? `${Math.round(w.t)}°` : '', w.text].filter(Boolean).join(' · ');
    const range = w.range && w.range[1] !== null ? `${w.range[0] === null || w.range[0] === undefined ? '' : Math.round(w.range[0]) + '–'}${Math.round(w.range[1])}° today` : '';
    const clock = el('section', 'card clock', el('div', 'date', S.date), el('div', 'time', hhmm(clockNow())),
      el('div', '', el('b', '', bits || 'No weather yet'), range ? el('span', 'mut', '   ' + range) : ''));
    const n = S.next;
    const next = !S.unlocked ? lockCard('Schedule is hidden') : n ?
      el('section', `card next ${n.kind}`, el('div', 'top', el('span', '', n.tag), el('span', '', n.code)), el('div', 'big', n.head),
        el('div', 'legs', n.legs.flatMap(([a, b], k) => [k ? el('i') : null, el('div', '', el('b', '', a), b)]))) :
      el('section', 'card fill', el('div', 'empty', el('b', '', S.has_calendar ? 'Nothing in the next 2 weeks' : 'Calendar not connected'),
        S.has_calendar ? 'No flights or duties' : 'It will appear once the link works'));
    next.style.flex = '1';
    const strip = el('section', 'card', el('div', 'line', el('h2', 'grow', 'Next 7 days'), btn('btn soft', () => go('calendar'), 'Open calendar')),
      S.unlocked ? el('div', 'strip', S.strip.map((d) => el('div', '', d.name, d.chips.map((c) => el('span', 'chip ' + c.kind, c.text))))) :
        el('div', 'empty', 'Hidden. Enter PIN to see it.'));
    pos(strip, { height: '26.8rem', gap: '1rem', padding: '1.8rem 2.8rem' });
    const on = items.filter((x) => x.i.light && x.i.on && x.i.ok).length, bad = S.air.filter((a) => a.warn);
    const lights = el('section', 'card', el('div', 'line', el('h2', 'grow', 'Lights'), el('span', 'mut', `${on} on`)),
      el('div', 'quick', items.filter((x) => x.i.quick).slice(0, 4).map((x) => switchBtn(x.i, x.room === 'Outside' ? x.i.name : x.room))));
    lights.style.flex = '1.25';
    const read = S.air.filter((a) => a.do !== 'No reading').length;
    const air = el('section', 'card', el('h2', '', 'Air at home'),
      el('div', bad.length ? 'warn' : '', el('b', '', bad.length ? `${bad[0].room}: ${bad[0].do.toLowerCase()}` : read ? 'Fine in every room' : 'No sensors yet')),
      el('div', 'mut', bad.length ? `${read - bad.length} other rooms are fine` : ''), el('div', 'grow'), btn('btn soft', () => go('air'), 'See every room'));
    pos(air.children[1].firstChild, { fontSize: '3.2rem', lineHeight: '1.35' });
    air.style.flex = '1';
    const top = el('div', 'line', clock, next), low = el('div', 'line fill', lights, air);
    top.style.height = '34.4rem';
    return [top, strip, low];
  },

  calendar() {
    const c = cal && cal.view === view ? cal : null, month = view === 'month';
    const move = (n) => () => { calStart = shift(calStart || iso(clockNow()), month ? n : n * 7, month); loadCal(); };
    const tab = (v, t) => {
      const b = btn('', () => { if (view !== v) { view = v; calStart = null; cal = null; draw(); loadCal(); } }, t);
      b.setAttribute('aria-pressed', String(view === v));
      return b;
    };
    const arrow = (t, n, l) => { const b = btn('btn sq', move(n), t); b.setAttribute('aria-label', l); return b; };
    const head = el('div', 'head', month && c ? el('h1', 'mtitle', c.title + ' ', el('span', '', String(c.year))) : el('h1', 'grow', c ? c.title : 'Calendar'),
      arrow('‹', -1, 'Earlier'), btn('btn', () => { calStart = null; loadCal(); }, 'Today'), arrow('›', 1, 'Later'),
      el('div', 'tabs', tab('week', '7 days'), tab('month', 'Month')));
    if (!c) return [head, el('section', 'card fill', el('div', 'empty', failed ? 'Can’t load the calendar' : 'Loading…'))];
    const key = (k, t) => el('span', '', el('i', k), t);
    const legend = el('div', 'legend', month ? key('trip', 'Away') : [key('sign', 'Sign-in'), key('fly', 'Flight'), key('away', 'Away')],
      key('standby', 'Standby'), key('reserve', 'Reserve'), key('event', 'Other plans'), el('span', 'grow'), el('span', 'mut', 'All times Bangkok'));
    return [head, month ? monthGrid(c) : weekGrid(c), legend];
  },

  rooms() {
    return [el('div', 'head', el('h1', 'grow', 'Rooms'), btn('btn main', allOff, 'All lights and fans off')),
      S.rooms.length ? el('div', 'rooms', S.rooms.map((r) => el('section', 'card', el('h2', '', r.name), r.items.map((i) => switchBtn(i, i.name))))) :
        el('section', 'card fill', el('div', 'empty', el('b', '', 'No rooms set up yet')))];
  },

  air() {
    const v = (x, unit, small) => (x === null ? '–' : el('span', '', String(x) + (small ? '' : unit), small ? el('small', '', ' ' + unit) : ''));
    return [el('div', 'head', el('h1', '', 'Air at home')), el('section', 'card fill', S.air.length ? [
      el('div', 'airrow airhead', ['Room', 'Temperature', 'Humidity', 'CO₂', 'PM2.5 dust', 'What to do'].map((t) => el('span', '', t))),
      S.air.map((a) => el('div', 'airrow', el('b', '', a.room), v(a.t, '°'), v(a.h, '%'), v(a.co2, 'ppm', 1), v(a.pm25, 'µg/m³', 1), el('span', 'do' + (a.warn ? ' warn' : ''), a.do)))] :
      el('div', 'empty', el('b', '', 'No sensors yet'), 'Rooms appear here once their sensors are in Home Assistant'))];
  },

  gate() {
    const g = S.gate;
    if (!g) return [lockCard('Gate is hidden')];
    const open = g.state !== 'closed' && g.state !== 'No signal';
    const send = (what) => () => askPin(what === 'open' ? 'PIN to open the gate' : 'PIN to close the gate',
      () => { notice(what === 'open' ? 'Opening the gate.' : 'Closing the gate.'); setTimeout(poll, 1000); }, (p) => api('/api/gate', { do: what, pin: p }));
    const no = () => el('div', 'empty', el('b', '', 'No picture from the camera'), 'It will try again by itself');
    const cam = el('section', 'card cam', g.camera && !camBad ? camImg() : no());
    return [el('div', 'head', el('h1', '', 'Gate')), el('div', 'line fill', cam, el('div', 'side',
      el('section', 'card', el('h1', '', g.state === 'No signal' ? 'No signal' : g.state[0].toUpperCase() + g.state.slice(1)),
        g.cover ? pos(Object.assign(btn('gate', send(open ? 'close' : 'open'), open ? 'Close the gate' : 'Open the gate'), { disabled: g.state === 'No signal' }), { margin: '1.2rem 0' }) : null,
        el('span', 'mut', 'Asks for the PIN every time')),
      el('section', 'card fill', el('h2', '', 'Last seen'), g.events.length ? g.events.map((e) => el('div', 'row', el('span', 'mut', e.name), el('b', 'grow right', e.text), el('span', '', e.at))) :
        el('div', 'empty', 'Nothing connected yet'))))];
  },

  aircraft() {
    const k = S.sky, facts = [['Next Thai arrival', k.flight && k.flight !== 'none' ? k.flight : 'None now'],
      ['Lands in', k.eta === null || !k.flight || k.flight === 'none' ? '–' : `${k.eta} min`], ['Distance', k.nm === null || !k.flight || k.flight === 'none' ? '–' : `${k.nm} NM`],
      ['Aircraft received', k.count === null ? '–' : String(k.count)]];
    const row = ([a, b]) => el('div', 'row', el('span', 'grow', a), el('b', '', b));
    const near = k.planes.slice(0, 4).map((p) => el('div', 'row', pos(el('b', '', p.name || 'Unknown'), { width: '16rem' }), el('span', 'grow', p.alt === null ? '' : `${p.alt.toLocaleString('en-US')} ft`), el('span', '', p.doing)));
    const sys = el('section', 'card fill', el('h2', '', 'Home systems'), S.system.map((s) => el('div', 'row', el('span', 'grow', s.name), el('b', s.ok ? '' : 'warn', s.text))));
    const sky = el('section', 'card fill', el('h2', '', 'Over home'), facts.map(row));
    const nearest = el('section', 'card fill', near.length ? [el('h2', '', 'Nearest'), near] : el('div', 'empty', 'Nothing nearby'));
    return [el('div', 'head', el('h1', '', 'Aircraft and systems')), el('div', 'line fill',
      k.map ? el('section', 'card scope', scope(k.planes)) : sky, el('div', 'line fill col', k.map ? nearest : null, sys))];
  },
};

let camAt = 0, camBad = false, camEl = null;
function camImg() {                                    // ใช้รูปเดิมซ้ำระหว่างวาดหน้าใหม่ จะได้ไม่กะพริบ
  if (!camEl) {
    camEl = el('img');
    camEl.alt = 'Gate camera';
    camEl.onerror = () => { camBad = true; camEl = null; draw(true); };
  }
  if (Date.now() - camAt > 9000) { camAt = Date.now(); camEl.src = '/api/camera?t=' + camAt; }
  return camEl;
}

function monthGrid(c) {
  const box = el('section', 'card month fill', el('div', 'wd', c.days.map((d) => el('span', '', d))));
  for (const w of c.weeks) {
    const many = w.lanes > 1, h = w.lanes > 2 ? 2.6 : many ? 3 : 4, row = el('div', 'mweek'), cells = el('div', 'cells');
    row.append(cells);
    w.days.forEach((d, k) => {
      if (!d.in) { cells.append(el('span')); return; }
      const b = btn(`cell${k % 6 ? '' : ' off'}${d.today ? ' today' : ''}`, () => { view = 'week'; calStart = d.date; cal = null; draw(); loadCal(); }, el('b', '', String(d.n)), d.more ? el('small', '', `+${d.more}`) : '');
      b.setAttribute('aria-label', `Open ${d.date}`);
      cells.append(b);
    });
    const at = (x) => `${(x / 7 * 100).toFixed(3)}%`;
    for (const b of w.bars) {
      const r = many ? '.8rem' : '1.2rem', gapL = b.left && !(b.x0 % 1) ? .3 : 0, gapR = b.right && !(b.x1 % 1) ? .8 : 0;
      row.append(pos(btn(`bar ${b.kind}`, () => details(b.id), b.label, many && b.time ? el('span', '', b.time) : ''), {
        left: `calc(${at(b.x0)} + ${gapL}rem)`, width: `calc(${at(b.x1 - b.x0)} - ${gapL + gapR}rem)`, top: `${4.4 + b.lane * (h + .25)}rem`, height: `${h}rem`,
        lineHeight: `${h}rem`, fontSize: w.lanes > 2 ? '1.9rem' : many ? '2.1rem' : '', borderRadius: `${b.left ? r : 0} ${b.right ? r : 0} ${b.right ? r : 0} ${b.left ? r : 0}` }));
    }
    if (!many) for (const n of w.notes) row.append(pos(el('div', n.sign ? 'note s' : 'note', n.text), { left: at(n.x), top: '8.8rem' }));
    box.append(row);
  }
  return box;
}
function weekGrid(c) {
  const box = el('section', 'card week fill', el('div', 'hours', el('span'), el('div', '', ['00', '03', '06', '09', '12', '15', '18', '21'].map((h) => el('span', '', h)))));
  for (const r of c.rows) {
    const t = el('div', 't'), H = 76 / r.lanes;
    const lane = (n) => ({ top: `${12 + n * H}%`, height: `${H - (r.lanes > 1 ? 3 : 0)}%` });
    for (const b of r.blocks) {
      const wide = b.x1 - b.x0, one = r.lanes > 1, rad = (x) => (x ? '1.2rem' : '0');
      const text = wide < 3.5 ? '' : one ? el('b', '', b.right && wide < 24 ? b.right : [b.t1, wide > 14 ? b.t2 : ''].filter(Boolean).join('  ')) : el('span', '', el('b', '', b.right && wide < 24 ? b.right : b.t1), b.t2);
      const e = btn(`blk ${b.kind}`, () => details(b.id), text, b.right && wide >= 24 ? el('em', '', b.right) : '');
      e.setAttribute('aria-label', c.details[b.id].title);
      const joinL = b.left && !['fly', 'away'].includes(b.kind), joinR = b.stop && !['sign', 'fly'].includes(b.kind);
      t.append(pos(e, { left: `${b.x0}%`, width: `${wide}%`, ...lane(b.lane), borderRadius: `${rad(joinL)} ${rad(joinR)} ${rad(joinR)} ${rad(joinL)}` }));
    }
    if (r.tag) t.append(pos(el('div', 'tag', el('span', '', r.tag.t1), el('span', '', r.tag.t2)), { right: `${100 - r.tag.x}%`, ...lane(r.tag.lane) }));
    if (r.today) { const [h, m] = hhmm(clockNow()).split(':').map(Number); t.append(pos(el('div', 'now'), { left: `${(h * 60 + m) / 14.4}%` })); }
    box.append(el('div', `wrow${r.today ? ' today' : ''}${r.past ? ' past' : ''}`, el('div', 'd', el('b', '', String(r.n)), el('span', '', r.name)), t));
  }
  return box;
}
function scope(planes) {
  const s = sv('svg', { viewBox: '-430 -430 860 860', role: 'img', 'aria-label': 'Aircraft around home' });
  for (const r of [133, 267, 400]) s.append(sv('circle', { r, stroke: '#5b536b', 'stroke-width': 2 }));
  s.append(sv('path', { d: 'M-400 0h800M0-400v800', stroke: '#5b536b', 'stroke-width': 2 }), sv('text', { x: 8, y: -140 }, '20 NM'), sv('text', { x: 8, y: -274 }, '40 NM'),
    sv('circle', { r: 9, fill: '#e3b04b', stroke: 'none' }), sv('text', { x: 16, y: 32 }, 'Home'));
  for (const p of planes) {
    const x = p.x * 6.67, y = -p.y * 6.67;
    s.append(sv('path', { d: 'M0-26l14 40-14-10-14 10z', fill: '#b79df0', stroke: 'none', transform: `translate(${x} ${y}) rotate(${Number(p.track) || 0})` }), sv('text', { x: x + 22, y: y + 8 }, p.name));
  }
  return s;
}

// ---------- วาด ----------
function draw(force) {
  document.body.className = night ? 'night' : 'day';
  $('theme').textContent = night ? 'Day' : 'Night';
  if (Date.now() > noticeUntil) {
    const a = !S ? '' : failed > 1 ? `Can’t reach the home system. Last update ${hhmm(new Date(goodAt + skew))}` : S.ha_ok ? '' : 'Home Assistant is not answering. Wall switches still work.';
    $('alert').textContent = a; $('alert').hidden = !a;
  }
  if (!S) { main.replaceChildren(el('section', 'card fill', el('div', 'empty', el('b', '', failed ? 'Can’t reach the home system' : 'Starting…'), failed ? 'It will keep trying' : ''))); return; }
  if (!$('idle').hidden) return;
  if (down) { dirty = true; return; }                  // อย่าเปลี่ยนปุ่มใต้นิ้ว
  const key = JSON.stringify([page, view, cal, { ...S, now: 0 }, hhmm(clockNow()), failed > 1, page === 'gate' && camAt]);
  if (key === drawn && force !== true) return;
  drawn = key;
  for (const b of document.querySelectorAll('[data-go]')) b.dataset.go === page ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current');
  main.replaceChildren(...PAGES[page]());
}
function tick() {
  if (!$('idle').hidden) {
    const n = clockNow(), h = Number(hhmm(n).slice(0, 2)), w = S && S.weather;
    $('idle').className = h >= 22 || h < 6 ? 'dim' : '';
    $('idle').replaceChildren(el('b', '', hhmm(n)), el('span', '', new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Bangkok', weekday: 'long', day: 'numeric', month: 'long' }).format(n)),
      el('small', '', w && w.t !== null && w.t !== undefined ? `Outside ${Math.round(w.t)}°` : ''), el('small', '', 'Touch to open'));
    return;
  }
  if (S && Date.now() - lastTouch > S.idle_s * 1000) { hide(); return; }
  if (page === 'gate' && !camBad && Date.now() - camAt > 9000) camImg();
  if (page === 'gate' && camBad && Date.now() - camAt > 30000) { camBad = false; draw(true); }
  if (page === 'calendar' && cal && calStart === null && cal.start !== iso(clockNow())) loadCal();
  draw();
}

document.addEventListener('pointerdown', () => {
  down = true; lastTouch = Date.now();
  if (S && S.unlocked && Date.now() - lastSent > 20000) { lastSent = Date.now(); api('/api/touch', {}).catch(() => {}); }
}, true);
for (const e of ['pointerup', 'pointercancel']) document.addEventListener(e, () => setTimeout(() => { down = false; if (dirty) { dirty = false; draw(); } }, 60), true);
document.addEventListener('contextmenu', (e) => e.preventDefault());
document.querySelectorAll('[data-go]').forEach((b) => { b.onclick = () => go(b.dataset.go); });
$('theme').onclick = () => { night = !night; draw(); };
$('hide').onclick = hide;
$('idle').onclick = () => { $('idle').hidden = true; lastTouch = Date.now(); drawn = ''; draw(); poll(); };
poll();
setInterval(poll, 5000);
setInterval(tick, 1000);
