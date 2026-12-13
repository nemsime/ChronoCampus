import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const { outputFiles } = buildSync({
  stdin: { contents: `export * from './src/system/TimetableRules'; export { timetableWords } from './src/system/timetableWords'; export { navigationForRole, pageForRole } from './src/system/Application';`, resolveDir: root, loader: 'tsx' },
  loader: { '.css': 'empty' }, bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', external: ['react', 'react-dom', 'lucide-react'],
});
const compiled = { exports: {} };
new Function('require', 'module', 'exports', outputFiles[0].text)(createRequire(import.meta.url), compiled, compiled.exports);
const { rulesFromForm, RULES, timetableWords, navigationForRole, pageForRole } = compiled.exports;

test('the form sends only the rules that are switched on', () => {
  const form = new FormData();
  form.set('group_daily_max_on', 'on');
  form.set('group_daily_max_limit', '4');
  form.set('group_daily_max_priority', 'must');
  form.set('teacher_daily_max_limit', '3');
  form.set('teacher_daily_max_priority', 'try');
  form.set('max_gap_on', 'on');
  form.set('max_gap_limit', '0');
  form.set('max_gap_priority', 'try');
  assert.deepEqual(rulesFromForm(form), {
    group_daily_max: { limit: 4, priority: 'must' },
    max_gap: { limit: 0, priority: 'try' },
  });
  assert.deepEqual(rulesFromForm(new FormData()), {});
});

test('only administrators get the timetable rules page', () => {
  for (const role of ['admin', 'dean', 'lecturer', 'student']) {
    assert.equal(navigationForRole(role).some(item => item.id === 'timetableRules'), role === 'admin');
    assert.equal(pageForRole('timetableRules', role), role === 'admin' ? 'timetableRules' : 'overview');
  }
});

test('every rule has text in all three languages', () => {
  const keys = RULES.flatMap(rule => ['timetableRule_', 'timetableRuleHelp_', 'timetableRuleLimit_'].map(prefix => prefix + rule.name));
  for (const key of [...keys, ...RULES.map(rule => 'rule_' + rule.name)]) {
    assert.equal(timetableWords[key]?.length, 3, key);
    assert.ok(timetableWords[key].every(text => text.trim()), key);
  }
});
