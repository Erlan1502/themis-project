/*
 * Themis shared UI helpers (used by index.html and tma.html).
 * Pure functions only: no DOM access, so they run under `node --test`.
 * Browser: window.ThemisUI. Node: module.exports.
 */
(function () {
  'use strict';

  function describeLlmMode(health) {
    if (!health || !health.llm_mode) {
      return {
        tone: 'unknown',
        label: 'Статус модели неизвестен',
        title: 'Не удалось получить состояние сервера Themis',
      };
    }
    const mode = health.llm_mode;
    const unavailable = health.llm_available === false;

    if (mode === 'mock') {
      return {
        tone: 'fallback',
        label: 'Демо-режим · ответы-заготовки',
        title: 'Языковая модель отключена: тьютор отвечает заранее подготовленными репликами',
      };
    }
    if (unavailable) {
      return {
        tone: 'fallback',
        label: 'Модель недоступна · ответы-заготовки',
        title: 'Сервер модели не отвечает: тьютор временно перешёл на заготовленные реплики',
      };
    }
    if (mode === 'local_qwen') {
      return {
        tone: 'local',
        label: 'Модель работает локально · данные не покидают устройство',
        title: 'Qwen 3.5 4B запущена на этом компьютере: ответы студентов никуда не отправляются',
      };
    }
    return {
      tone: 'cloud',
      label: 'Облачная модель',
      title: 'Ответы обрабатывает внешний API языковой модели',
    };
  }

  function formatElapsed(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return m + ':' + (r < 10 ? '0' : '') + r;
  }

  function waitStatusText(kind, elapsedSec) {
    const t = Math.max(0, elapsedSec || 0);
    const el = formatElapsed(t);
    if (kind === 'audit') {
      if (t < 120) return 'Анализируем ответы по шкале SOLO — до 1,5 мин · ' + el;
      return 'Дольше обычного — результат появится сам · ' + el;
    }
    if (t < 5) return 'Тьютор читает ваш ответ…';
    if (t < 20) return 'Сверяется с конспектом лекции…';
    if (t < 45) return 'Формулирует вопрос — обычно 30–40 с · ' + el;
    return 'Дольше обычного — модель работает, не закрывайте страницу · ' + el;
  }

  const ZONES = {
    NORMAL: {
      label: 'В норме',
      hint: 'ИИ-индекс в пределах обычного разброса группы',
      icon: '🟢',
    },
    WATCHLIST: {
      label: 'Под наблюдением',
      hint: 'z ≥ 1 и Δ⁺ ≥ 10 — стоит присмотреться',
      icon: '🟡',
    },
    AUDIT_TRIGGER: {
      label: 'Нужна проверка',
      hint: 'z ≥ 2 и Δ⁺ ≥ 15 — рекомендован контрольный блиц',
      icon: '🔴',
    },
    HIGH_DISCREPANCY: {
      label: 'Сильное расхождение',
      hint: 'z ≥ 3 и Δ⁺ ≥ 20 — очная оценка, вероятно, занижена',
      icon: '🟣',
    },
  };

  const UNKNOWN_ZONE = {
    label: 'Зона не определена',
    hint: 'Для этого студента зона ещё не рассчитана',
    icon: '⚪',
  };

  function zoneLabel(code) {
    return Object.prototype.hasOwnProperty.call(ZONES, code) ? ZONES[code] : UNKNOWN_ZONE;
  }

  const DECISIONS = {
    ACCEPT_RECTIFICATION: 'Оценка повышена',
    REJECT: 'Пересмотр отклонён',
    ORAL_BLITZ: 'Назначен контрольный блиц',
    KEEP_CURRENT: 'Оценка подтверждена',
  };

  function decisionLabel(teacherDecision) {
    if (!teacherDecision) return null;
    const code = String(teacherDecision).split(':')[0].trim();
    return Object.prototype.hasOwnProperty.call(DECISIONS, code) ? DECISIONS[code] : 'Решение принято';
  }

  const TERMS = {
    zeroDownward: {
      label: 'Оценка не снижается',
      hint: 'Themis может только предложить повысить оценку — понизить её по итогам диалога нельзя.',
    },
    nonCredit: {
      label: 'Диагностика, не идёт в зачёт',
      hint: 'ИИ-индекс — подсказка преподавателю, он не суммируется с оценкой и не ставится автоматически.',
    },
  };

  const api = {
    describeLlmMode, waitStatusText, formatElapsed, ZONES, zoneLabel, decisionLabel, TERMS,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    window.ThemisUI = api;
  }
})();
