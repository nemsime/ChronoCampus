import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const { outputFiles } = buildSync({
  stdin: {
    contents: `export * from './src/system/AcademicCalendar';
      export { calendarWords } from './src/system/calendarWords';
      export { navigationForRole, pageForRole } from './src/system/Application';
      export { LanguageProvider } from './src/system/i18n';`,
    resolveDir: fileURLToPath(new URL('..', import.meta.url)), loader: 'tsx',
  },
  loader: { '.css': 'empty' }, bundle: true, write: false, platform: 'node', format: 'cjs',
  jsx: 'automatic', external: ['react', 'react-dom', 'lucide-react'],
});
const compiled = { exports: {} };
new Function('require', 'module', 'exports', outputFiles[0].text)(createRequire(import.meta.url), compiled, compiled.exports);
const { CalendarFields, calendarPayload, calendarProblem, calendarWords, navigationForRole, pageForRole, LanguageProvider } = compiled.exports;
const calendar = {
  starts_on: '2026-09-01', ends_on: '2026-12-31',
  holidays: [{ day: '2026-09-21', name: 'Independence Day' }],
  exam_weeks: [{ starts_on: '2026-12-21', ends_on: '2026-12-31' }],
  week_pattern: 'every_other', first_week: 'even',
};

test('calendar settings require an administrator, independently of roster mode', () => {
  for (const strict of [true, false]) for (const role of ['admin', 'dean', 'lecturer', 'student']) {
    assert.equal(navigationForRole(role, strict).some(item => item.id === 'academicCalendar'), role === 'admin');
    assert.equal(pageForRole('academicCalendar', role, strict), role === 'admin' ? 'academicCalendar' : 'overview');
  }
});

test('calendar saves the selected parity only for biweekly classes and keeps empty lists when clearing dates', () => {
  assert.deepEqual(calendarPayload(calendar), calendar);
  for (const week_pattern of ['every', 'alternating']) {
    const edited = { ...calendar, week_pattern, holidays: [], exam_weeks: [] };
    assert.deepEqual(calendarPayload(edited), { ...edited, first_week: 'odd' });
  }
});

test('the form detects overlapping exams, duplicate holidays and invalid dates before saving', () => {
  const problem = patch => calendarProblem({ ...calendar, ...patch });
  assert.equal(problem({}), null);
  assert.equal(problem({ ends_on: '2026-08-01' }), 'invalid_dates');
  assert.equal(problem({ ends_on: '2027-12-01' }), 'invalid_dates');
  assert.equal(problem({ ends_on: '2026-12-30' }), 'outside_term');
  assert.equal(problem({ holidays: [...calendar.holidays, ...calendar.holidays] }), 'duplicate_holiday');
  const exams = ends_on => [{ starts_on: '2026-12-14', ends_on }, ...calendar.exam_weeks].reverse();
  assert.equal(problem({ exam_weeks: exams('2026-12-21') }), 'overlapping_exam_weeks');
  assert.equal(problem({ exam_weeks: exams('2026-12-20') }), null);
  assert.equal(problem({ exam_weeks: exams('2026-12-13') }), 'invalid_dates');
});

test('semester dates, exam periods, named holidays and week patterns render in all supported languages', () => {
  for (const [key, texts] of Object.entries(calendarWords)) {
    assert.ok(texts.length === 3 && texts.every(text => text.trim()), key);
  }
  for (const [index, language] of ['ru', 'hy', 'en'].entries()) {
    globalThis.localStorage = { getItem: () => language };
    try {
      const render = week_pattern => renderToStaticMarkup(React.createElement(LanguageProvider, null,
        React.createElement(CalendarFields, { value: { ...calendar, week_pattern }, update() {} })));
      const html = render('every_other');
      for (const value of ['2026-09-01', '2026-12-31', 'Independence Day', '2026-12-21',
        calendarWords.calendarExamWeeks[index], calendarWords.calendarEveryOther[index], calendarWords.calendarAlternating[index]]) {
        assert.ok(html.includes(value), value);
      }
      assert.match(html, /value="even" selected/);
      assert.doesNotMatch(render('alternating'), /value="even"/);
    } finally { delete globalThis.localStorage; }
  }
});
