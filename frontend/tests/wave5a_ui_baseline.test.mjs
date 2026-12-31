import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const distDir = process.env.TEST_DIST_DIR;
const frontendRoot = process.env.FRONTEND_ROOT;

const fmtMod = await import(pathToFileURL(path.join(distDir, 'formatters.js')).href);
const { formatDateTimeCST, formatCompactMoneyYuan, formatPct, formatQty } = fmtMod;

test('U8 + Appendix B: formatDateTimeCST converts naive UTC timestamps to UTC+8 Beijing time', () => {
  assert.equal(formatDateTimeCST('2026-12-31 01:40:55'), '2026-12-31 09:40');
  assert.equal(formatDateTimeCST('2026-12-31T01:40:55Z', true), '2026-12-31 09:40:55');
  // Already +08:00 must not double-add 8 hours
  assert.equal(formatDateTimeCST('2026-12-31T17:40:00+08:00'), '2026-12-31 17:40');
  // Pure date stays pure date
  assert.equal(formatDateTimeCST('2026-12-31'), '2026-12-31');
  assert.equal(formatDateTimeCST(''), '—');
});

test('U8: formatCompactMoneyYuan, formatPct, formatQty normalize numbers consistently', () => {
  assert.equal(formatCompactMoneyYuan(125000), '¥12.5万');
  assert.equal(formatCompactMoneyYuan(3200), '¥3,200');
  assert.equal(formatCompactMoneyYuan(null), '—');
  assert.equal(formatPct(97.54, 1), '97.5%');
  assert.equal(formatQty(4800, '箱'), '4,800 箱');
});

test('U1-U15: ui-baseline-v5a.css enforces font floors, single-CTA, tabular-nums, and anti-occlusion', () => {
  const css = fs.readFileSync(path.join(frontendRoot, 'src/styles/ui-baseline-v5a.css'), 'utf8');
  assert.match(css, /font-size:\s*max\(11px/);
  assert.match(css, /font-size:\s*max\(10px/);
  assert.match(css, /font-variant-numeric:\s*tabular-nums/);
  assert.match(css, /ui-collapsible-grid\.is-side-collapsed/);
  assert.match(css, /button:disabled/);
  assert.match(css, /ui-write-feedback\.is-saving/);
});

test('U1: no Gantt or SOP inline fontSize below 10px in patched components', () => {
  const ganttBlock = fs.readFileSync(path.join(frontendRoot, 'src/components/aps/ApsGanttTrackBlocks.tsx'), 'utf8');
  assert.ok(!ganttBlock.includes('fontSize: 9,'), 'ApsGanttTrackBlocks.tsx must not use fontSize: 9');
  const sopPage = fs.readFileSync(path.join(frontendRoot, 'src/pages/SopPage.tsx'), 'utf8');
  assert.ok(!sopPage.includes('fontSize: 9.5,'), 'SopPage.tsx must not use fontSize: 9.5');
});
