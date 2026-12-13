import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const { outputFiles } = buildSync({
  stdin: { contents: `export * from './src/system/Accounts'; export * from './src/system/Application'; export * from './src/system/StudentGrouping'; export { rosterWords } from './src/system/rosterWords'; export { LanguageProvider } from './src/system/i18n';`, resolveDir: root, loader: 'tsx' },
  loader: { '.css': 'empty' }, bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', external: ['react', 'react-dom', 'lucide-react'],
});
const compiled = { exports: {} };
new Function('require', 'module', 'exports', outputFiles[0].text)(createRequire(import.meta.url), compiled, compiled.exports);
const { registrationPayload, navigationForRole, pageForRole, StudentGroupingNotice, RosterModePanel, confirmRosterMode, saveRosterMode, rosterWords, LanguageProvider } = compiled.exports;

function render(component, props, language) {
  globalThis.localStorage = { getItem: () => language };
  globalThis.window = { localStorage: globalThis.localStorage, matchMedia: () => ({ matches: true }) };
  try { return renderToStaticMarkup(React.createElement(LanguageProvider, null, React.createElement(component, props))); }
  finally { delete globalThis.localStorage; delete globalThis.window; }
}

test('strict registration sends identity fields and the intake, while legacy registration retains its display name', () => {
  const form = new FormData();
  for (const [key, value] of Object.entries({ email: 'student@example.test', display_name: 'Display', course_group_id: '7', surname: 'Սարգսյան', given_name: 'Անի', patronymic: '' })) form.set(key, value);
  assert.deepEqual(registrationPayload(form, false), { email: 'student@example.test', display_name: 'Display', course_group_id: 7 });
  assert.deepEqual(registrationPayload(form, true), { email: 'student@example.test', surname: 'Սարգսյան', given_name: 'Անի', course_group_id: 7 });
  form.set('patronymic', 'Արամի');
  assert.equal(registrationPayload(form, true).patronymic, 'Արամի');
});

test('flag and role control access to the student subgroup and staff roster pages', () => {
  for (const role of ['admin', 'dean', 'lecturer', 'student']) {
    // Admins always reach the roster page: it holds the switch that turns rosters on.
    assert.equal(navigationForRole(role).some(item => item.id === 'studentRoster'), role === 'admin');
    assert.ok(navigationForRole(role).every(item => item.id !== 'studentGroups'));
    assert.equal(pageForRole('studentRoster', role), role === 'admin' ? 'studentRoster' : 'overview');
    assert.equal(pageForRole('studentGroups', role, true), role === 'student' ? 'studentGroups' : 'overview');
    assert.equal(pageForRole('studentRoster', role, true), ['admin', 'dean'].includes(role) ? 'studentRoster' : 'overview');
  }
});

test('the roster switch shows the action for each state and asks first, in all three languages', () => {
  for (const [language, turnOn, turnOff] of [['en', 'Turn on student rosters', 'Turn off student rosters'], ['ru', 'Включить списки студентов', 'Выключить списки студентов'], ['hy', 'Միացնել ուսանողների ցուցակները', 'Անջատել ուսանողների ցուցակները']]) {
    const off = render(RosterModePanel, { enabled: false, busy: false, save: () => {} }, language);
    assert.ok(off.includes(turnOn) && !off.includes(turnOff));
    const on = render(RosterModePanel, { enabled: true, busy: true, save: () => {} }, language);
    assert.ok(on.includes(turnOff) && !on.includes(turnOn) && on.includes('disabled=""'));
  }
  for (const key of ['rosterMode', 'rosterModeOffHelp', 'rosterModeOnHelp', 'rosterModeOnConfirm', 'rosterModeOffConfirm'])
    assert.ok(rosterWords[key].length === 3 && rosterWords[key].every(Boolean), key);
});

test('the roster toggle asks before each switch and sends the new mode', async () => {
  const asked = [];
  const ask = answer => message => { asked.push(message); return answer; };
  assert.equal(confirmRosterMode(false, ask(false), key => key), false);
  assert.equal(confirmRosterMode(true, ask(true), key => key), true);
  assert.deepEqual(asked, ['rosterModeOnConfirm', 'rosterModeOffConfirm']);
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return { ok: true, status: 200, json: async () => ({ enabled: true }), headers: { get: () => null } };
  };
  try { assert.deepEqual(await saveRosterMode(true), { enabled: true }); }
  finally { globalThis.fetch = original; }
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/student-roster/mode');
  assert.equal(calls[0].init.method, 'PUT');
  assert.deepEqual(JSON.parse(calls[0].init.body), { enabled: true });
});

test('schedule notice distinguishes pending enrollment and missing subgroup in all three languages', () => {
  const state = { enabled: true, confirmed: false, needs_subgroup: false, pending: true, groups: [], requests: [] };
  for (const [language, pending, unassigned] of [['en', 'awaiting confirmation', 'No subgroup has been assigned'], ['ru', 'ожидает подтверждения', 'Подгруппа не назначена'], ['hy', 'սպասում է հաստատման', 'Ենթախումբ նշանակված չէ']]) {
    assert.ok(render(StudentGroupingNotice, { state }, language).includes(pending));
    assert.ok(render(StudentGroupingNotice, { state: { ...state, confirmed: true, pending: false, needs_subgroup: true } }, language).includes(unassigned));
    assert.equal(render(StudentGroupingNotice, { state: { ...state, enabled: false } }, language), '');
    assert.equal(render(StudentGroupingNotice, { state: { ...state, confirmed: true, pending: false } }, language), '');
  }
});
