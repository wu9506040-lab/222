/**
 * SCM v2 Phase 1.5 实机全层级（1–4 级）验收 + VRT 截图。
 * 覆盖：主线一（四阶段 / MTS-MTO / 基线锁定快照 / 原样导出 / 5M1E 配置）、
 *       主线二（紧急插单 / 全停 vs 降载 / 来料质检真实单位 / 利润成本三维卡）、
 *       配置中心（7 词条含 changeover_standard、纯术语门控、公式 30 天预览门控、规则停用/生效、AI 无 Key 降级）、
 *       负面表单（原生校验不发请求）、1440×900 + 1280×800 布局无横向溢出、零 console/page error。
 *
 * 输出：docs/v2_p1_5/screenshots/ + p1_5_audit_result.json
 * 用法（frontend 目录）：node scripts/v2_p1_5_full_chain_audit.mjs
 */
import { chromium } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const base = process.env.V2_AUDIT_NORMAL || 'http://127.0.0.1:8011';
const outDir = path.resolve(process.env.V2_AUDIT_OUT || '../docs/v2_p1_5/screenshots');
fs.mkdirSync(outDir, { recursive: true });
const CHROME = process.env.V2_CHROME || 'C:/Users/Administrator/AppData/Local/ms-playwright/chromium-1255/chrome-win64/chrome.exe';

const summary = {
  started_at: new Date().toISOString(),
  base,
  checks: {},
  assertions: 0,
  screenshots: [],
  console_errors: [],
  page_errors: [],
  unexpected_http_errors: [],
  network: [],
  downloads: [],
  layout: [],
  forbidden_hits: [],
  notes: [],
};
const assert = (cond, msg) => {
  if (!cond) throw new Error(`P1_5_AUDIT_ASSERT_FAIL: ${msg}`);
  summary.assertions += 1;
  summary.checks[msg] = true;
};
const pathOf = (url) => { try { return new URL(url).pathname; } catch { return url; } };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function api(apiPath, { method = 'GET', token = null, body = null } = {}) {
  const res = await fetch(`${base}${apiPath}`, {
    method,
    headers: {
      ...(body !== null ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { 'X-Platform-Token': token } : {}),
    },
    body: body !== null ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch { /* non-json */ }
  return { status: res.status, json, text };
}

const loginRes = await api('/api/v1/auth/login', { method: 'POST', body: { username: 'admin', password: '123456' } });
const token = loginRes.json?.data?.token;
assert(loginRes.status === 200 && !!token, 'admin/123456 登录成功');
const authHeaders = { 'X-Platform-Token': token };

const browser = await chromium.launch({ headless: true, executablePath: CHROME, args: ['--disable-gpu', '--disable-dev-shm-usage'] });

async function newPage(width, height, label) {
  const bctx = await browser.newContext({ viewport: { width, height }, acceptDownloads: true });
  await bctx.addInitScript((tok) => {
    localStorage.setItem('platform_auth_token', tok);
    localStorage.setItem('platform_session_token', tok);
    localStorage.setItem('smart_mfg_token', tok);
  }, token);
  const page = await bctx.newPage();
  page.setDefaultTimeout(30000);
  page.setDefaultNavigationTimeout(60000);
  const net = { label, v2: [], bad: [] };
  page.on('console', (msg) => {
    if (msg.type() === 'error') summary.console_errors.push({ label, text: msg.text(), url: msg.location()?.url || '' });
  });
  page.on('pageerror', (err) => summary.page_errors.push({ label, message: err.message }));
  page.on('response', (resp) => {
    const p = pathOf(resp.url());
    if (!p.startsWith('/api/v1/v2/')) return;
    const st = resp.status();
    const rec = { method: resp.request().method(), path: p, status: st };
    net.v2.push(rec);
    if (st >= 400) {
      net.bad.push(rec);
      summary.unexpected_http_errors.push({ ...rec, label });
    }
  });
  return { bctx, page, net };
}

async function shot(page, name) {
  let lastErr = null;
  for (let attempt = 0; attempt < 4; attempt += 1) {
    try {
      await page.screenshot({ path: path.join(outDir, name), fullPage: false, timeout: 20000, animations: 'disabled' });
      summary.screenshots.push(name);
      return;
    } catch (err) {
      lastErr = err;
      await sleep(700 + attempt * 600);
    }
  }
  throw lastErr;
}

async function assertLayout(page, label) {
  const r = await page.evaluate(() => {
    const doc = document.documentElement;
    const body = document.body;
    const modal = document.querySelector('.v2-modal');
    const modalRect = modal ? modal.getBoundingClientRect() : null;
    return {
      innerWidth: window.innerWidth,
      scrollWidth: Math.max(doc.scrollWidth, body.scrollWidth),
      modal: modalRect ? { left: modalRect.left, right: modalRect.right, top: modalRect.top, bottom: modalRect.bottom } : null,
      innerHeight: window.innerHeight,
    };
  });
  const ok = r.scrollWidth <= r.innerWidth + 2;
  const modalOk = !r.modal || (r.modal.left >= -1 && r.modal.right <= r.innerWidth + 1 && r.modal.top >= -1 && r.modal.bottom <= r.innerHeight + 1);
  summary.layout.push({ label, ...r, ok, modalOk });
  assert(ok, `${label}: 无横向溢出 (${r.scrollWidth} <= ${r.innerWidth})`);
  if (r.modal) assert(modalOk, `${label}: 弹窗完整位于视口内`);
}

async function assertCleanText(page, label) {
  const text = await page.locator('body').innerText();
  for (const word of ['白盒', '沙盘', '利润计算']) {
    if (text.includes(word)) {
      summary.forbidden_hits.push({ label, word });
      assert(false, `${label}: 出现违禁词 ${word}`);
    }
  }
}

async function waitPost(page, pathname, action, timeout = 120000) {
  const [resp] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === pathname, { timeout }),
    action(),
  ]);
  let json = null;
  try { json = await resp.json(); } catch { /* empty */ }
  return { status: resp.status(), json };
}

async function waitGet(page, pathname, action, timeout = 60000) {
  const [resp] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'GET' && pathOf(r.url()) === pathname, { timeout }),
    action(),
  ]);
  let json = null;
  try { json = await resp.json(); } catch { /* empty */ }
  return { status: resp.status(), json };
}

async function waitDownload(page, action) {
  const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 60000 }), action()]);
  const tmp = await dl.path();
  const raw = fs.readFileSync(tmp, 'utf-8');
  const json = JSON.parse(raw);
  const entry = { suggested: dl.suggestedFilename(), bytes: raw.length, json };
  summary.downloads.push({ suggested: entry.suggested, bytes: entry.bytes, snapshot_id: json.snapshot_id || null, plan_type: json.plan_type || null, work_order_count: (json.work_orders || []).length });
  return entry;
}

async function waitModalGone(page, testId) {
  await page.waitForSelector(`[data-testid="${testId}"]`, { state: 'detached', timeout: 10000 });
}

async function scrollTop(page) {
  await page.evaluate(() => { document.querySelector('#main-content')?.scrollTo(0, 0); window.scrollTo(0, 0); });
  await sleep(120);
}

async function waitToastsGone(page) {
  await page.waitForFunction(() => document.querySelectorAll('.toast-item').length === 0, null, { timeout: 12000 }).catch(() => {});
  await sleep(150);
}

async function openTrigger(page, eventType) {
  await scrollTop(page);
  await page.locator(`[data-testid="v2-trigger-${eventType}"]`).click();
  await page.waitForSelector('[data-testid="v2-exception-modal"]', { timeout: 10000 });
}

async function submitRush(page, qty = 120) {
  await openTrigger(page, 'RUSH_ORDER');
  const itemSel = page.locator('[data-testid="v2-rush-item"]');
  const opts = await itemSel.locator('option').allTextContents();
  if (opts.some((t) => t.includes('FG-MTS-01'))) await itemSel.selectOption('FG-MTS-01');
  await page.locator('[data-testid="v2-rush-qty"]').fill(String(qty));
  await page.locator('[data-testid="v2-rush-due"]').fill('2027-01-06');
  await page.locator('[data-testid="v2-rush-order"]').fill('SO-2611');
  await page.locator('[data-testid="v2-rush-customer"]').fill('CUST-KA-01');
  const r = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exception-submit"]').click());
  assert(r.status === 200, `紧急插单触发 200 (${r.status})`);
  await waitModalGone(page, 'v2-exception-modal');
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 15000 });
  for (const label of ['A', 'B', 'C']) {
    assert(await page.locator(`[data-testid="v2-plan-card-${label}"]`).isVisible(), `紧急插单展示方案 ${label} 对比卡`);
    assert(await page.locator(`[data-testid="v2-plan-finance-${label}"]`).isVisible(), `方案 ${label} 展示利润/成本量化`);
  }
  return r;
}

async function runNormalFlow(width, height, full) {
  const label = `normal-${width}x${height}`;
  const { bctx, page, net } = await newPage(width, height, label);
  await page.goto(`${base}/v2`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="v2-workbench"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2-stages-panel"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2-stage-demand"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2-baseline-confirm"]', { timeout: 30000 });
  await sleep(400);
  await assertLayout(page, `${label}-workbench`);
  await assertCleanText(page, `${label}-workbench`);
  const baselineText = await page.locator('.v2-baseline-strip').innerText();
  assert(/订单满足率/.test(baselineText) && /换型/.test(baselineText), '基线 KPI 条展示订单满足率/换型');
  await shot(page, `01_workbench_${width}x${height}.png`);

  if (full) {
    // 1) 字典悬停
    const tipTrigger = page.locator('[data-testid="v2-dict-tip-trigger-otif_rate"]').first();
    await tipTrigger.hover();
    await page.waitForSelector('[data-testid="v2-dict-tip"]', { timeout: 8000 });
    const tipText = await page.locator('[data-testid="v2-dict-tip"]').innerText();
    assert(tipText.length > 4, '主屏指标悬停展示字典白话提示');
    await shot(page, `02_dict_tooltip_${width}x${height}.png`);
    await page.mouse.move(5, 5);

    // 2) 四阶段 Tab 逐一点开
    for (const key of ['net', 'mps', 'aps', 'demand']) {
      await page.locator(`[data-testid="v2-stage-tab-${key}"]`).click();
      await page.waitForSelector(`[data-testid="v2-stage-${key}"]`, { timeout: 8000 });
      const t = await page.locator(`[data-testid="v2-stage-${key}"]`).innerText();
      assert(t.trim().length > 8, `四阶段 Tab ${key} 有实际明细内容`);
    }
    await shot(page, `03_stages_panel_${width}x${height}.png`);

    // 3) MTS/MTO 快切（选择 FG-MTS-02，避免改变后面默认插单物料）
    await page.locator('[data-testid="v2-mode-item"]').selectOption('FG-MTS-02');
    await sleep(150);
    const stateBefore = await page.locator('[data-testid="v2-mode-state"]').innerText();
    assert(/MTS/.test(stateBefore) && /预测权重\s*1/.test(stateBefore), 'FG-MTS-02 初始 MTS 预测权重 1');
    const mtoResp = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-mode-MTO"]').click());
    assert(mtoResp.status === 200, 'MTS→MTO 切换请求 200');
    await sleep(500);
    const stateMto = await page.locator('[data-testid="v2-mode-state"]').innerText();
    assert(/MTO/.test(stateMto) && /预测权重\s*0/.test(stateMto), '切换后 MTO 预测权重 0');
    const mtsResp = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-mode-MTS"]').click());
    assert(mtsResp.status === 200, 'MTO→MTS 切回请求 200');
    await sleep(600);
    await page.waitForSelector('[data-testid="v2-stage-demand"]', { timeout: 15000 });
    assert(/MTS/.test(await page.locator('[data-testid="v2-mode-state"]').innerText()), '切回 MTS 状态生效');

    // 4) 主线一：基线确认锁定 + 原样导出（下载非空 + 财务/外写边界字段）
    const baseConfirm = await waitPost(page, '/api/v1/v2/planning/confirm', () => page.locator('[data-testid="v2-baseline-confirm"]').click());
    assert(baseConfirm.status === 200, '基线确认锁定 200');
    await page.waitForSelector('[data-testid="v2-baseline-snapshot-id"]', { timeout: 10000 });
    const baseSnapText = await page.locator('[data-testid="v2-baseline-snapshot-id"]').innerText();
    assert(/已锁定快照：SNP-/.test(baseSnapText), '界面展示基线锁定快照号');
    assert(!(await page.locator('[data-testid="v2-baseline-export"]').isDisabled()), '锁定后导出按钮启用');
    const baseDl = await waitDownload(page, () => page.locator('[data-testid="v2-baseline-export"]').click());
    assert(baseDl.bytes > 2000 && Array.isArray(baseDl.json.work_orders) && baseDl.json.work_orders.length > 0, '基线工单包下载非空且含工单');
    assert(baseDl.json.profit_amount_nullable === null, '工单包 profit_amount_nullable=null');
    assert(baseDl.json.external_write_performed === false, '工单包 external_write_performed=false');
    assert(baseDl.json.profit_calculation_performed === false, '工单包不做利润计算');
    assert(baseDl.json.snapshot_id === baseConfirm.json.data.snapshot_id, '工单包快照号与确认返回一致');
    await waitToastsGone(page);
    await scrollTop(page);
    await assertLayout(page, `${label}-baseline-locked`);
    await shot(page, `04_baseline_locked_${width}x${height}.png`);

    // 5) 主线二：紧急插单三方案 + 财务卡 + 简报 Tab + 异常快照确认导出
    await submitRush(page, 120);
    await assertLayout(page, `${label}-rush-result`);
    await assertCleanText(page, `${label}-rush-result`);
    const summaryText = await page.locator('[data-testid="v2-event-summary"]').innerText();
    assert(summaryText.includes('FG-MTS-01') && summaryText.includes('120'), '事件摘要显示 FG-MTS-01 · 120 实际单位');
    for (const tab of ['A', 'B', 'C']) {
      await page.locator(`[data-testid="v2-plan-card-${tab}"]`).click();
      await sleep(100);
      assert(await page.locator('[data-testid="v2-brief-changed"]').isVisible(), `方案 ${tab} 四段式简报-改动了什么可见`);
      assert((await page.locator('[data-testid="v2-brief-why"]').innerText()).trim().length > 4, `方案 ${tab} 四段式简报-为什么可见`);
    }
    await waitToastsGone(page);
    await page.locator('[data-testid="v2-plan-card-A"]').scrollIntoViewIfNeeded();
    await sleep(200);
    await shot(page, `05_rush_result_${width}x${height}.png`);
    const excConfirm = await waitPost(page, '/api/v1/v2/planning/confirm', () => page.locator('[data-testid="v2-exception-confirm"]').click());
    assert(excConfirm.status === 200, '异常方案确认锁定快照 200');
    await page.waitForSelector('[data-testid="v2-exception-snapshot-id"]', { timeout: 10000 });
    const excDl = await waitDownload(page, () => page.locator('[data-testid="v2-export-package"]').click());
    assert(excDl.bytes > 2000 && excDl.json.snapshot_id === excConfirm.json.data.snapshot_id, '异常方案导出使用锁定快照');
    assert(excDl.json.external_write_performed === false && excDl.json.profit_amount_nullable === null, '异常方案导出外写/利润槽位合规');
    await waitToastsGone(page);
    await page.locator('[data-testid="v2-plan-card-A"]').scrollIntoViewIfNeeded();
    await sleep(200);
    await shot(page, `06_exception_locked_${width}x${height}.png`);

    // 6) 主线二：LINE_OUTAGE 降载模式（真实进入求解器）
    await openTrigger(page, 'LINE_OUTAGE');
    await page.locator('[data-testid="v2-outage-line"]').selectOption('LN-02');
    await page.locator('[data-testid="v2-outage-start"]').fill('2027-01-07');
    await page.locator('[data-testid="v2-outage-end"]').fill('2027-01-08');
    await page.locator('[data-testid="v2-outage-mode"]').selectOption('DERATING');
    await page.locator('[data-testid="v2-outage-ratio"]').fill('0.5');
    const derateResp = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exception-submit"]').click());
    assert(derateResp.status === 200, '产线停机降载 50% 触发 200');
    assert(derateResp.json?.data?.disruption_mode === 'DERATING' && Number(derateResp.json?.data?.capacity_ratio) === 0.5, '降载请求参数进入确定性引擎');
    await waitModalGone(page, 'v2-exception-modal');
    await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 15000 });
    const derateSummary = await page.locator('[data-testid="v2-event-summary"]').innerText();
    assert(derateSummary.includes('降载 50%') && derateSummary.includes('LN-02'), '降载事件摘要显示降载 50% 与产线');
    assert(await page.locator('[data-testid="v2-plan-finance-A"]').isVisible(), '降载方案展示运营/成本量化');
    await waitToastsGone(page);
    await page.locator('[data-testid="v2-plan-card-A"]').scrollIntoViewIfNeeded();
    await sleep(200);
    await assertLayout(page, `${label}-derating-result`);
    await shot(page, `07_derating_result_${width}x${height}.png`);

    // 7) 主线二：来料质检不合格（真实 kg 单位 + 吸收/重排状态）
    await openTrigger(page, 'RM_QC_REJECT');
    const qcItem = page.locator('[data-testid="v2-qc-item"]');
    const qcOpts = await qcItem.locator('option').allTextContents();
    if (qcOpts.some((t) => t.includes('RM-01'))) await qcItem.selectOption('RM-01');
    const qcBatch = page.locator('[data-testid="v2-qc-batch"]');
    const batchOpts = await qcBatch.locator('option').allTextContents();
    if (batchOpts.some((t) => t.includes('B-RM01-2606'))) await qcBatch.selectOption('B-RM01-2606');
    const qcResp = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exception-submit"]').click());
    assert(qcResp.status === 200, '来料质检不合格触发 200');
    await waitModalGone(page, 'v2-exception-modal');
    await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 15000 });
    const qcSummary = await page.locator('[data-testid="v2-event-summary"]').innerText();
    assert(qcSummary.includes('kg'), '来料质检摘要使用真实单位 kg');
    assert(!qcSummary.includes('箱'), '来料质检摘要不混用成品单位“箱”');
    await waitToastsGone(page);
    await page.locator('[data-testid="v2-plan-card-A"]').scrollIntoViewIfNeeded();
    await sleep(200);
    await shot(page, `08_rm_qc_result_${width}x${height}.png`);

    // 8) AI 无 Key 优雅降级 + Escape 关闭
    await page.locator('[data-testid="v2-open-ai-exception"]').click();
    await page.waitForSelector('[data-testid="v2-ai-exception-modal"]', { timeout: 8000 });
    await page.locator('[data-testid="v2-ai-exception-text"]').fill('某产线明天停机半天');
    const aiResp = await waitPost(page, '/api/v1/v2/ai/parse-exception', () => page.locator('[data-testid="v2-ai-exception-parse"]').click());
    assert(aiResp.status === 200, '无 LLM Key 解析异常返回 200 优雅降级');
    await page.waitForSelector('[data-testid="v2-ai-exception-degraded"]', { timeout: 8000 });
    assert((await page.locator('[data-testid="v2-ai-exception-degraded"]').innerText()).length > 6, '无 Key 降级提示可见');
    await shot(page, `09_ai_exception_degraded_${width}x${height}.png`);
    await page.keyboard.press('Escape');
    await waitModalGone(page, 'v2-ai-exception-modal');

    // 9) 4 级负面：空/非法表单原生拦截，0 请求
    await openTrigger(page, 'RUSH_ORDER');
    await page.locator('[data-testid="v2-rush-qty"]').fill('');
    await page.locator('[data-testid="v2-rush-order"]').fill('');
    const countBefore = net.v2.length;
    await page.locator('[data-testid="v2-exception-submit"]').click();
    await sleep(400);
    assert(net.v2.length === countBefore, '非法/空表单前端原生拦截不发请求');
    assert(await page.locator('[data-testid="v2-exception-modal"]').isVisible(), '非法表单后弹窗保留提示');
    await page.keyboard.press('Escape');
    await waitModalGone(page, 'v2-exception-modal');

    // 10) 配置中心：7 词条含 changeover_standard
    await page.locator('[data-testid="v2-config-link"]').click();
    await page.waitForSelector('[data-testid="v2-config-center"]', { timeout: 20000 });
    await page.waitForSelector('[data-testid="v2-section-dictionary"]', { timeout: 20000 });
    await sleep(500);
    const configText = await page.locator('[data-testid="v2-config-center"]').innerText();
    assert(configText.includes('changeover_standard'), '配置中心字典包含默认补录 changeover_standard');
    assert(configText.includes('EXP-DEFAULT-SOFT-01') && configText.includes('EXP-GS06-R01'), '配置中心规则库含默认 SOFT + HARD 特例');
    assert(configText.includes('人工显式升格 HARD 特例'), 'HARD 特例人工升格说明可见');
    await waitToastsGone(page);
    await scrollTop(page);
    await assertLayout(page, `${label}-config-center`);
    await assertCleanText(page, `${label}-config-center`);
    await shot(page, `10_config_center_${width}x${height}.png`);

    // 10a) 纯术语 modal：隐藏公式/预览
    await page.locator('[data-testid="v2-dict-edit-changeover_standard"]').click();
    await page.waitForSelector('[data-testid="v2-dict-modal"]', { timeout: 8000 });
    assert(await page.locator('[data-testid="v2-dict-plain-term-note"]').isVisible(), '纯术语编辑弹窗显示白话释义提示');
    assert((await page.locator('[data-testid="v2-dict-formula"]').count()) === 0, '纯术语弹窗不渲染公式输入框');
    assert((await page.locator('[data-testid="v2-dict-preview-btn"]').count()) === 0, '纯术语弹窗不渲染 30 天预览按钮');
    await assertLayout(page, `${label}-dict-plain-term`);
    await shot(page, `11_dict_plain_term_${width}x${height}.png`);
    await page.keyboard.press('Escape');
    await waitModalGone(page, 'v2-dict-modal');

    // 10b) 公式词条 otif_rate：30 天预览 → 未勾选禁用 → 勾选启用 → 保存并生效
    await page.locator('[data-testid="v2-dict-edit-otif_rate"]').first().click();
    await page.waitForSelector('[data-testid="v2-dict-modal"]', { timeout: 8000 });
    const prevResp = await waitGet(page, '/api/v1/v2/dictionary/terms/otif_rate/preview', () => page.locator('[data-testid="v2-dict-preview-btn"]').click());
    assert(prevResp.status === 200, 'otif_rate 30 天历史影响试算 200');
    await page.waitForSelector('[data-testid="v2-dict-preview"]', { timeout: 8000 });
    await waitToastsGone(page);
    assert(await page.locator('[data-testid="v2-dict-activate-btn"]').isDisabled(), '未勾选确认时“确认生效”禁用');
    await page.locator('[data-testid="v2-dict-confirm-check"]').check();
    assert(!(await page.locator('[data-testid="v2-dict-activate-btn"]').isDisabled()), '勾选确认后“确认生效”启用');
    await shot(page, `12_dict_preview_gate_${width}x${height}.png`);
    const draftPromise = page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/dictionary/terms/otif_rate/drafts', { timeout: 30000 });
    const activatePromise = page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()).includes('/v2/dictionary/terms/otif_rate/versions/') && pathOf(r.url()).endsWith('/activate'), { timeout: 30000 });
    await page.locator('[data-testid="v2-dict-activate-btn"]').click();
    const [draftResp, actResp] = await Promise.all([draftPromise, activatePromise]);
    assert(draftResp.status() === 200 && actResp.status() === 200, 'otif_rate 草稿保存 + 确认生效均 200');
    await waitModalGone(page, 'v2-dict-modal');
    await page.waitForFunction(() => document.querySelectorAll('.v2-toast-item, .toast-item').length >= 0, null, { timeout: 3000 }).catch(() => {});
    await sleep(600);

    // 10c) 规则：冲突预检 → 停用 → 一键确认生效
    const rule = 'EXP-DEFAULT-SOFT-01';
    await page.locator(`[data-testid="v2-rule-conflict-${rule}"]`).scrollIntoViewIfNeeded();
    const confResp = await waitPost(page, `/api/v1/v2/experience-rules/${rule}/conflict-check`, () => page.locator(`[data-testid="v2-rule-conflict-${rule}"]`).click());
    assert(confResp.status === 200, '默认 SOFT 规则冲突预检 200');
    const disResp = await waitPost(page, `/api/v1/v2/experience-rules/${rule}/disable`, () => page.locator(`[data-testid="v2-rule-disable-${rule}"]`).click());
    assert(disResp.status === 200, '默认 SOFT 规则停用 200');
    await page.waitForSelector(`[data-testid="v2-rule-activate-${rule}"]`, { timeout: 10000 });
    const actRuleResp = await waitPost(page, `/api/v1/v2/experience-rules/${rule}/activate`, () => page.locator(`[data-testid="v2-rule-activate-${rule}"]`).click());
    assert(actRuleResp.status === 200, '默认 SOFT 规则一键确认生效 200');
    await sleep(500);

    // 10d) 一句话沉淀经验：无 Key 降级不写库
    await page.locator('[data-testid="v2-open-ai-rule"]').click();
    await page.waitForSelector('[data-testid="v2-ai-rule-modal"]', { timeout: 8000 });
    await page.locator('[data-testid="v2-ai-rule-text"]').fill('换型成本高的订单尽量集中在同一班次');
    const compileResp = await waitPost(page, '/api/v1/v2/ai/compile-rule', () => page.locator('[data-testid="v2-ai-rule-compile"]').click());
    assert(compileResp.status === 200, '无 Key 规则编译返回 200 优雅降级');
    await page.waitForSelector('[data-testid="v2-ai-rule-degraded"]', { timeout: 8000 });
    assert((await page.locator('[data-testid="v2-ai-rule-degraded"]').innerText()).length > 6, '规则编译降级提示可见');
    await shot(page, `13_ai_rule_degraded_${width}x${height}.png`);
    await page.keyboard.press('Escape');
    await waitModalGone(page, 'v2-ai-rule-modal');

    // 返回主台
    await waitToastsGone(page);
    await page.locator('[data-testid="v2-back-workbench"]').scrollIntoViewIfNeeded();
    await page.locator('[data-testid="v2-back-workbench"]').click();
    await page.waitForSelector('[data-testid="v2-workbench"]', { timeout: 20000 });
    await page.waitForSelector('[data-testid="v2-stages-panel"]', { timeout: 20000 });
  } else {
    // 1280 轻量全链路：主线二紧急插单三方案 + 配置中心布局
    await submitRush(page, 120);
    await assertLayout(page, `${label}-rush-result`);
    await assertCleanText(page, `${label}-rush-result`);
    for (const l of ['A', 'B', 'C']) assert(await page.locator(`[data-testid="v2-plan-card-${l}"]`).isVisible(), `1280 展示方案 ${l}`);
    await waitToastsGone(page);
    await page.locator('[data-testid="v2-plan-card-A"]').scrollIntoViewIfNeeded();
    await sleep(200);
    await shot(page, `05_rush_result_${width}x${height}.png`);
    await scrollTop(page);
    await page.locator('[data-testid="v2-config-link"]').click();
    await page.waitForSelector('[data-testid="v2-config-center"]', { timeout: 20000 });
    await page.waitForSelector('[data-testid="v2-section-dictionary"]', { timeout: 20000 });
    await sleep(500);
    await waitToastsGone(page);
    await scrollTop(page);
    await assertLayout(page, `${label}-config-center`);
    await assertCleanText(page, `${label}-config-center`);
    await shot(page, `10_config_center_${width}x${height}.png`);
  }

  assert(net.bad.length === 0, `${label}: 无非预期 4xx/5xx (${JSON.stringify(net.bad)})`);
  summary.network.push(...net.v2);
  await bctx.close();
}

await runNormalFlow(1440, 900, true);
await runNormalFlow(1280, 800, false);

// 负面 API 抽查（非法日期 422 受控 envelope）
const badDate = await api('/api/v1/v2/planning/context?tenant_id=T_GD01&factory_code=FAC01&plan_start=2030-02-30', { token });
assert(badDate.status === 422, `非法日期上下文返回 422 (${badDate.status})`);
const badDateCp = await api('/api/v1/v2/control-plane/active?tenant_id=T_GD01&config_domain=LINES&effective_on=2030-13-01', { token });
assert(badDateCp.status === 422, `非法日期控制面返回 422 (${badDateCp.status})`);

assert(summary.console_errors.length === 0, `全流程零 console error (${JSON.stringify(summary.console_errors)})`);
assert(summary.page_errors.length === 0, `全流程零 page error (${JSON.stringify(summary.page_errors)})`);
assert(summary.unexpected_http_errors.length === 0, `全流程零非预期 4xx/5xx (${JSON.stringify(summary.unexpected_http_errors)})`);
assert(summary.downloads.length >= 2, `工单包下载次数 >=2 (${summary.downloads.length})`);
assert(summary.forbidden_hits.length === 0, '零白盒/沙盘/利润计算违禁词');

await browser.close();
summary.passed = true;
summary.finished_at = new Date().toISOString();
fs.writeFileSync(path.join(outDir, 'p1_5_audit_result.json'), JSON.stringify(summary, null, 2), 'utf-8');
console.log(`P1_5_AUDIT_RESULT=${JSON.stringify({
  passed: true,
  assertions: summary.assertions,
  screenshots: summary.screenshots.length,
  console_errors: summary.console_errors.length,
  page_errors: summary.page_errors.length,
  unexpected_http_errors: summary.unexpected_http_errors.length,
  downloads: summary.downloads.length,
  v2_requests: summary.network.length,
})}`);
process.exit(0);
