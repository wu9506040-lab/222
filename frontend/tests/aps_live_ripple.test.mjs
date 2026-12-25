import assert from 'node:assert/strict';
import path from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';

const distDir = process.env.TEST_DIST_DIR;
const loadApsHelpers = () => import(pathToFileURL(path.join(distDir, 'aps_mod/components/aps/apsHelpers.js')).href);

function makeDays(count = 10) {
  return Array.from({ length: count }, (_, idx) => ({
    date: `2026-12-${String(7 + idx).padStart(2, '0')}`,
    label: `12/${7 + idx}`,
    weekday: ['周一', '周二', '周三', '周四', '周五', '周六', '周日'][idx % 7],
    is_weekend: idx % 7 === 6,
  }));
}

function makeJob(overrides) {
  return {
    line_code: 'L1',
    line_name: 'L1 糖果线',
    plan_qty: 600,
    plan_hours: 4,
    duration_hours: 4,
    axis_start_hour: 48,
    axis_end_hour: 52,
    start_day: 4,
    due_date: '2026-12-15',
    priority: '中',
    status: '已排产',
    kitting_status: '齐套',
    is_frozen: false,
    locked: false,
    on_time: true,
    ...overrides,
  };
}

test('computeVisualSegments splits bar across Sunday rest and PM downtime blocks', async () => {
  const { computeVisualSegments } = await loadApsHelpers();
  const days = makeDays(10); // day 6 (72..84) is Sunday rest
  const maints = [
    {
      line_code: 'L1',
      label: 'PM 检修',
      start_hour: 62,
      hours: 2,
      type: 'maint',
      event_category: 'PM',
      status: 'active',
    },
  ];
  const segs = computeVisualSegments(60, 28, days, 12, maints, 120);
  assert.equal(segs.length, 3);
  assert.ok(Math.abs(segs[0].leftPct - 50) < 0.2);
  assert.ok(Math.abs(segs[2].leftPct - 70) < 0.2);
});

test('estimateElasticChangeover scores same SKU, same category, and cross-allergen', async () => {
  const { estimateElasticChangeover } = await loadApsHelpers();
  const candyA = makeJob({ mo_id: 'MO-1', sku_id: 'SKU-1', sku_name: '草莓软糖' });
  const candyB = makeJob({ mo_id: 'MO-2', sku_id: 'SKU-2', sku_name: '芒果软糖' });
  const nutC = makeJob({ mo_id: 'MO-3', sku_id: 'SKU-3', sku_name: '核桃坚果礼盒' });

  assert.equal(estimateElasticChangeover(candyA, candyA).hours, 0);
  assert.equal(estimateElasticChangeover(candyA, candyB).kind, 'light');
  assert.equal(estimateElasticChangeover(candyA, nutC).kind, 'cip');
  assert.equal(estimateElasticChangeover(candyA, nutC).hours, 0.75);
});

test('computeLiveRipple pushes colliding jobs right and blocks freeze-zone drops', async () => {
  const { computeLiveRipple } = await loadApsHelpers();
  const days = makeDays(10);
  const jobA = makeJob({ mo_id: 'MO-A', sku_id: 'SKU-1', sku_name: '草莓软糖', axis_start_hour: 36, axis_end_hour: 42, duration_hours: 6, start_day: 3 });
  const jobB = makeJob({ mo_id: 'MO-B', sku_id: 'SKU-2', sku_name: '芒果软糖', axis_start_hour: 42, axis_end_hour: 48, duration_hours: 6, start_day: 3 });
  const jobC = makeJob({ mo_id: 'MO-C', sku_id: 'SKU-3', sku_name: '核桃坚果糖', axis_start_hour: 48, axis_end_hour: 54, duration_hours: 6, start_day: 4 });

  const res = computeLiveRipple({
    draggedJob: jobA,
    targetLineCode: 'L1',
    rawAxisHour: 42,
    lineJobs: [jobA, jobB, jobC],
    maintBlocks: [],
    dayLabels: days,
    hoursPerDay: 12,
    totalAxisH: 120,
    freezeDays: 3,
    freezeMode: 'hybrid',
    allowFreezeGapInsert: false,
    dragSnapStep: '30m',
    changeoverMode: 'allergen_cip',
  });
  assert.equal(res.isForbidden, false);
  assert.ok(res.rippleCount >= 2);
  assert.ok(res.rippledJobs['MO-B'].deltaHours > 5);

  const frz = computeLiveRipple({
    draggedJob: jobA,
    targetLineCode: 'L1',
    rawAxisHour: 12,
    lineJobs: [jobA, jobB, jobC],
    maintBlocks: [],
    dayLabels: days,
    hoursPerDay: 12,
    totalAxisH: 120,
    freezeDays: 3,
    freezeMode: 'hybrid',
    allowFreezeGapInsert: false,
    dragSnapStep: 'free',
    changeoverMode: 'allergen_cip',
  });
  assert.equal(frz.isForbidden, true);
  assert.ok(frz.forbiddenReason.includes('冻结区'));
});
