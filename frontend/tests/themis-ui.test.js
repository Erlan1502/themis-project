// Unit tests for the shared UI helpers. Run: node --test "frontend/tests/**/*.test.js"
const test = require('node:test');
const assert = require('node:assert/strict');
const {
  describeLlmMode, waitStatusText, formatElapsed, zoneLabel, decisionLabel, TERMS,
} = require('../assets/js/themis-ui.js');

test('local mode', () => {
  const r = describeLlmMode({ llm_mode: 'local_qwen' });
  assert.equal(r.tone, 'local');
  assert.equal(r.label, 'Модель работает локально · данные не покидают устройство');
});

test('local but unreachable', () => {
  const r = describeLlmMode({ llm_mode: 'local_qwen', llm_available: false });
  assert.equal(r.tone, 'fallback');
  assert.equal(r.label, 'Модель недоступна · ответы-заготовки');
});

test('mock', () => {
  assert.equal(describeLlmMode({ llm_mode: 'mock' }).label, 'Демо-режим · ответы-заготовки');
});

test('cloud', () => {
  for (const m of ['gemini', 'cloud']) {
    assert.equal(describeLlmMode({ llm_mode: m }).label, 'Облачная модель');
  }
});

test('null health', () => {
  assert.equal(describeLlmMode(null).tone, 'unknown');
});

test('turn phases', () => {
  assert.match(waitStatusText('turn', 2), /^Тьютор читает ваш ответ/);
  assert.match(waitStatusText('turn', 10), /^Сверяется с конспектом лекции/);
  assert.match(waitStatusText('turn', 25), /обычно 30–40 с/);
  assert.match(waitStatusText('turn', 25), /0:25/);
  assert.match(waitStatusText('turn', 70), /Дольше обычного/);
});

test('audit phases', () => {
  assert.match(waitStatusText('audit', 5), /до 1,5 мин/);
  assert.match(waitStatusText('audit', 130), /Дольше обычного/);
  assert.match(waitStatusText('audit', 130), /2:10/);
});

test('formatElapsed', () => {
  assert.equal(formatElapsed(7), '0:07');
  assert.equal(formatElapsed(92), '1:32');
});

test('zones are Russian', () => {
  assert.equal(zoneLabel('HIGH_DISCREPANCY').label, 'Сильное расхождение');
  assert.equal(zoneLabel('WATCHLIST').label, 'Под наблюдением');
  assert.equal(zoneLabel('AUDIT_TRIGGER').label, 'Нужна проверка');
  assert.equal(zoneLabel('NORMAL').label, 'В норме');
  assert.equal(zoneLabel('SOMETHING_NEW').label, 'Зона не определена');
});

test('decisions', () => {
  assert.equal(decisionLabel('REJECT: rectification rejected (x)'), 'Пересмотр отклонён');
  assert.equal(decisionLabel('ORAL_BLITZ: scheduled 2-min oral verification'), 'Назначен контрольный блиц');
  assert.equal(decisionLabel('ACCEPT_RECTIFICATION: 82.0'), 'Оценка повышена');
  assert.equal(decisionLabel('KEEP_CURRENT'), 'Оценка подтверждена');
  assert.equal(decisionLabel('WHATEVER: x'), 'Решение принято');
  assert.equal(decisionLabel(null), null);
});

test('terms', () => {
  assert.equal(TERMS.zeroDownward.label, 'Оценка не снижается');
  assert.equal(TERMS.nonCredit.label, 'Диагностика, не идёт в зачёт');
});
