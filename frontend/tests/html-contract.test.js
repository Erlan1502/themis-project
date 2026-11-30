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
