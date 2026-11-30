// Static contract checks on the two HTML pages. Run: node --test "frontend/tests/**/*.test.js"
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (f) => fs.readFileSync(path.join(__dirname, '..', f), 'utf8');

test('no external origins except Telegram SDK in tma', () => {
  const ext = (html) => [...html.matchAll(/(?:src|href)="(https?:\/\/[^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(ext(read('index.html')), []);
  assert.deepEqual(ext(read('tma.html')), ['https://telegram.org/js/telegram-web-app.js']);
  assert.ok(!read('index.html').includes('api.qrserver.com'));
});

test('both pages load ThemisUI', () => {
  for (const f of ['index.html', 'tma.html']) {
    assert.match(read(f), /src="\/assets\/js\/themis-ui\.js"/);
  }
});

test('old offline/Live labels are gone; badge uses describeLlmMode', () => {
  const h = read('index.html');
  assert.ok(!h.includes('Детерминированный оффлайн'));
  assert.ok(!h.includes('Gemini Live API'));
  assert.match(h, /ThemisUI\.describeLlmMode\(/);
  assert.ok(!/id="system-health-indicator"[^>]*\bhidden sm:flex/.test(h)); // visible on all widths
});

test('health badge sits outside the guest-hidden quick actions', () => {
  const h = read('index.html');
  assert.ok(h.indexOf('id="system-health-indicator"') < h.indexOf('id="header-quick-actions"'));
});

test('both pages drive live waiting statuses from ThemisUI', () => {
  for (const f of ['index.html', 'tma.html']) {
    const h = read(f);
    assert.match(h, /function startWaitStatus\(/, f);
    assert.match(h, /startWaitStatus\('turn'/, f);
    assert.match(h, /startWaitStatus\('audit'/, f);
    assert.match(h, /ThemisUI\.waitStatusText\(/, f);
  }
  assert.ok(!read('tma.html').includes('Тьютор сверяется с конспектом...'));
  assert.ok(!read('index.html').includes('Думает...'));
});

test('tma audit status is not re-appended on every poll', () => {
  assert.ok(!read('tma.html').includes("appendMessage('tutor', 'Диалог завершён. Анализирую ваши ответы"));
});

test('teacher console shows Russian zones, decisions and terms', () => {
  const h = read('index.html');
  for (const s of ['>NORMAL<', '>WATCHLIST<', '>AUDIT TRIGGER<', '>HIGH DISCREPANCY<',
    '🟣 HIGH DISCREPANCY', '🟡 WATCHLIST', '🟢 NORMAL', '(Zero Downward Penalty)', 'Zero Downward Penalty.']) {
    assert.ok(!h.includes(s), `still visible: ${s}`);
  }
  assert.match(h, /ThemisUI\.zoneLabel\(/);
  assert.match(h, /ThemisUI\.decisionLabel\(/);
  assert.match(h, /ThemisUI\.TERMS\.nonCredit/);
  assert.match(h, /non_credit_notice/);
});

test('tma opt-out modal has no English penalty jargon', () => {
  assert.ok(!read('tma.html').includes('Zero Downward Penalty'));
});

test('index: no dark-theme leftovers or dead refs', () => {
  const h = read('index.html');
  assert.ok(!h.includes('binding-deep-link-text'));
  const noScrims = h.replace(/bg-slate-900\/40 backdrop-blur/g, ''); // modal scrims are fine
  assert.ok(!/\b(bg|text|border)-[a-z]+-(900|950)\/\d+/.test(noScrims));
  assert.ok(!/\btext-(rose|amber|emerald|indigo)-(300|400)\b/.test(h));
  assert.ok(!/\btext-slate-400\b/.test(h));
});

test('tma: fixed dark palette, not Telegram theme vars', () => {
  const t = read('tma.html');
  assert.ok(!t.includes('--tg-theme-bg-color'));
  assert.ok(!t.includes('--tg-theme-text-color'));
  assert.match(t, /setHeaderColor\(/);
  assert.match(t, /setBackgroundColor\(/);
});
