/**
 * SCM v2 P3 视觉回归（After）自动脚本：
 * - 覆盖 1440x900 / 1280x800：新主屏（一句话录入异常入口 + 三方案 + 四段式简报）与配置中心（一句话沉淀经验入口）；
 * - 真实无 Key 路径：AI 异常解析 / AI 经验规则编译均显示优雅降级提示，零 console/page error；
 * - 空 scope：动态范围接口返回空时显示清晰空态引导，不静默回填演示租户；
 * - 1440 补充 mock LLM 成功路径：解析草案前端人工确认后喂给真实 /v2/planning/exception 引擎；规则草案保存为真实 DRAFT。
 * 用法：V2_VRT_BASE=http://127.0.0.1:8011 node scripts/v2_vrt_p3_after.mjs
 */
import { chromium } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const base = process.env.V2_VRT_BASE || 'http://127.0.0.1:8011';
const outDir = path.resolve('../docs/v2_p3/vrt');
fs.mkdirSync(outDir, { recursive: true });

const summary = { base, console_errors: [], page_errors: [], checks: {}, screenshots: [] };
const fail = (msg) => { throw new Error(msg); };
const assert = (cond, msg) => { if (!cond) fail(msg); summary.checks[msg] = true; };

const loginRes = await fetch(`${base}/api/v1/auth/login`, {
  method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ username: 'admin', password: '123456' }),
});
const loginJson = await loginRes.json();
const token = loginJson?.data?.token;
if (!token) throw new Error(`login failed: ${JSON.stringify(loginJson)}`);

const browser = await chromium.launch({
  headless: true,
  executablePath: 'C:/Users/Administrator/AppData/Local/ms-playwright/chromium-1255/chrome-win64/chrome.exe',
});

async function newPage(width, height, label, extraInit = null) {
  const ctx = await browser.newContext({ viewport: { width, height } });
  await ctx.addInitScript(({ tok, extra }) => {
    localStorage.setItem('platform_auth_token', tok);
    localStorage.setItem('platform_session_token', tok);
    localStorage.setItem('smart_mfg_token', tok);
    if (extra) extra();
  }, { tok: token, extra: extraInit });
  const page = await ctx.newPage();
  page.on('console', (msg) => { if (msg.type() === 'error') summary.console_errors.push(`[${label}] ${msg.text()}`); });
  page.on('pageerror', (err) => summary.page_errors.push(`[${label}] ${err.message}`));
  return { ctx, page };
}

async function shot(page, name, label) {
  const file = path.join(outDir, name);
  await page.screenshot({ path: file, fullPage: false });
  summary.screenshots.push(path.basename(file));
  console.log(`[shot] ${label} -> ${path.basename(file)}`);
}

async function waitToastsGone(page) {
  await page.waitForFunction(() => document.querySelectorAll('.toast-item').length === 0, null, { timeout: 8000 }).catch(() => {});
  await page.waitForTimeout(150);
}

async function scrollMainTop(page) {
  await page.evaluate(() => {
    const el = document.querySelector('#main-content');
    if (el) el.scrollTop = 0;
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(200);
}

async function assertNoForbiddenWords(page, selector, label) {
  const text = await page.locator(selector).innerText();
  assert(!/白盒|沙盘|利润计算/.test(text), `${label}: 页面不含受限词`);
}

async function triggerRushAndWait(page) {
  await page.click('[data-testid="v2-trigger-RUSH_ORDER"]');
  await page.waitForSelector('[data-testid="v2-exception-modal"]');
  await page.selectOption('[data-testid="v2-rush-item"]', 'FG-MTS-01');
  await page.fill('[data-testid="v2-rush-qty"]', '120');
  await page.fill('[data-testid="v2-rush-due"]', '2027-01-06');
  await page.fill('[data-testid="v2-rush-order"]', 'SO-2611');
  await page.fill('[data-testid="v2-exception-modal"] input[placeholder="例如 CUST-KA-01"]', 'CUST-KA-01');
  await page.click('[data-testid="v2-exception-submit"]');
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 40000 });
  await waitToastsGone(page);
  await page.waitForTimeout(300);
}

async function closeModal(page, modalTestId) {
  await page.locator(`[data-testid="${modalTestId}"] .v2-icon-btn`).click();
  await page.waitForSelector(`[data-testid="${modalTestId}"]`, { state: 'detached' });
}

async function captureViewport(width, height, vpName) {
  const label = `p3-${vpName}`;
  const { ctx, page } = await newPage(width, height, label);

  // 1) 新主屏：AI 入口与 P2 三方案布局兼容
  await page.goto(`${base}/v2`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-workbench"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="v2-open-ai-exception"]', { timeout: 20000 });
  assert(!(await page.locator('[data-testid="v2-empty-scope"]').count()), `${label}: 动态 scopes 选中黄金范围，不出现空态`);
  const mainInitialText = await page.locator('[data-testid="v2-workbench"]').innerText();
  assert(mainInitialText.includes('T_GD01') && mainInitialText.includes('FAC01'), `${label}: 账套与工厂由后端动态范围接口填充`);
  await assertNoForbiddenWords(page, '[data-testid="v2-workbench"]', label);
  await triggerRushAndWait(page);
  await scrollMainTop(page);
  const overflow = await page.evaluate(() => {
    const root = document.querySelector('[data-testid="v2-workbench"]');
    const vw = window.innerWidth;
    const bad = [];
    root.querySelectorAll('*').forEach((el) => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && (r.left < -2 || r.right > vw + 2)) bad.push(`${el.tagName}.${String(el.className).slice(0, 26)}`);
    });
    const cards = ['A', 'B', 'C'].map((l) => document.querySelector(`[data-testid="v2-plan-card-${l}"]`).getBoundingClientRect());
    const overlap = cards.some((a, i) => cards.some((b, j) => j > i && !(a.right <= b.left + 0.5 || b.right <= a.left + 0.5 || a.bottom <= b.top + 0.5 || b.bottom <= a.top + 0.5)));
    return { bad: bad.slice(0, 6), overlap };
  });
  assert(overflow.bad.length === 0, `${label}: 主屏无横向溢出 (${overflow.bad.join(' | ')})`);
  assert(!overflow.overlap, `${label}: 三方案卡片无重叠`);
  assert(await page.locator('[data-testid="v2-open-ai-exception"]').isVisible(), `${label}: 一句话录入异常入口在主屏可见`);
  await shot(page, `after_main_${vpName}.png`, `${label}-main`);

  // 2) 真实无 Key 路径：AI 异常解析优雅降级
  await page.click('[data-testid="v2-open-ai-exception"]');
  await page.waitForSelector('[data-testid="v2-ai-exception-modal"]');
  await page.fill('[data-testid="v2-ai-exception-text"]', '2号线明天停机半天');
  await page.click('[data-testid="v2-ai-exception-parse"]');
  await page.waitForSelector('[data-testid="v2-ai-exception-degraded"]', { timeout: 20000 });
  const degradedText = await page.locator('[data-testid="v2-ai-exception-degraded"]').innerText();
  assert(degradedText.includes('API Key') && degradedText.includes('手工异常入口'), `${label}: 无 Key 时显示清晰降级提示与替代路径`);
  const modalBox = await page.evaluate(() => {
    const el = document.querySelector('[data-testid="v2-ai-exception-modal"]');
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { top: r.top, left: r.left, right: r.right, bottom: r.bottom, vw: window.innerWidth, vh: window.innerHeight };
  });
  assert(!!modalBox && modalBox.top >= 0 && modalBox.left >= 0 && modalBox.right <= modalBox.vw + 1 && modalBox.bottom <= modalBox.vh + 1, `${label}: AI 异常弹窗完整在视口内无截断`);
  await shot(page, `after_ai_exception_degraded_${vpName}.png`, `${label}-ai-exception-degraded`);
  await closeModal(page, 'v2-ai-exception-modal');

  // 3) 配置中心：新入口 + 真实无 Key 路径：一句话沉淀经验优雅降级
  await page.goto(`${base}/v2/config`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-config-center"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="v2-section-rules"]', { timeout: 20000 });
  await page.waitForTimeout(600);
  await assertNoForbiddenWords(page, '[data-testid="v2-config-center"]', label);
  assert(await page.locator('[data-testid="v2-open-ai-rule"]').count() === 1, `${label}: 一句话沉淀经验入口在配置中心可见`);
  await scrollMainTop(page);
  await shot(page, `after_config_${vpName}.png`, `${label}-config`);
  await page.locator('[data-testid="v2-section-rules"]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  await shot(page, `after_config_rules_${vpName}.png`, `${label}-config-rules`);
  await page.click('[data-testid="v2-open-ai-rule"]');
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"]');
  await page.fill('[data-testid="v2-ai-rule-text"]', '交期接近时，同品类产品尽量排在一起连续生产，减少换型');
  await page.click('[data-testid="v2-ai-rule-compile"]');
  await page.waitForSelector('[data-testid="v2-ai-rule-degraded"]', { timeout: 20000 });
  const ruleDegradedText = await page.locator('[data-testid="v2-ai-rule-degraded"]').innerText();
  assert(ruleDegradedText.includes('API Key') && ruleDegradedText.includes('不会自动生成'), `${label}: 无 Key 时规则编译显示清晰降级提示且不自动生成规则`);
  const ruleModalBox = await page.evaluate(() => {
    const el = document.querySelector('[data-testid="v2-ai-rule-modal"]');
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { top: r.top, left: r.left, right: r.right, bottom: r.bottom, vw: window.innerWidth, vh: window.innerHeight };
  });
  assert(!!ruleModalBox && ruleModalBox.top >= 0 && ruleModalBox.left >= 0 && ruleModalBox.right <= ruleModalBox.vw + 1 && ruleModalBox.bottom <= ruleModalBox.vh + 1, `${label}: AI 规则弹窗完整在视口内无截断`);
  await shot(page, `after_ai_rule_degraded_${vpName}.png`, `${label}-ai-rule-degraded`);
  await closeModal(page, 'v2-ai-rule-modal');
  await ctx.close();
}

async function captureEmptyScope() {
  const label = 'p3-empty-scope-1440x900';
  const { ctx, page } = await newPage(1440, 900, label);
  await page.route('**/api/v1/v2/planning/scopes', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ code: 'OK', data: { scopes: [], count: 0 }, message: 'ok' }),
  }));
  await page.goto(`${base}/v2`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-empty-scope"]', { timeout: 15000 });
  const text = await page.locator('[data-testid="v2-empty-scope"]').innerText();
  assert(text.includes('当前没有可用的租户 / 工厂计划范围') && text.includes('不会自动填充任何演示账套'), `${label}: 空 scope 显示清晰引导且不硬填演示租户`);
  await shot(page, 'after_empty_scope_1440x900.png', label);
  await ctx.close();
}

async function runMockedAiSuccessChecks() {
  const label = 'p3-ai-success-1440x900';
  const { ctx, page } = await newPage(1440, 900, label);
  const captured = { exceptionPayload: null };
  await page.route('**/api/v1/v2/ai/parse-exception', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      code: 'OK',
      data: {
        degraded: false, reason: '', model: 'mock:deepseek-chat', reference_date: '2027-01-04',
        draft: {
          event_type: 'RUSH_ORDER', line_code: null, item_code: 'FG-MTS-01', batch_no: null,
          order_no: 'SO-2611', affected_qty: 120, due_date: '2027-01-06',
          customer_code: 'CUST-KA-01', customer_tier: 'KA', priority_level: 1,
          outage_start_time: null, outage_end_time: null, raw_description: '大客户急插 120 箱，1月6日交货',
        },
        missing_fields: [], ready: true, persisted: false, requires_confirmation: true,
        requested_by: 'mock(admin)', constraint_note: 'mock',
      },
      message: 'ok',
    }),
  }));
  await page.route('**/api/v1/v2/planning/exception', async (route) => {
    if (route.request().method() === 'POST') captured.exceptionPayload = JSON.parse(route.request().postData() || '{}');
    await route.continue();
  });
  await page.goto(`${base}/v2`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-open-ai-exception"]', { timeout: 20000 });
  await page.click('[data-testid="v2-open-ai-exception"]');
  await page.waitForSelector('[data-testid="v2-ai-exception-modal"]');
  await page.fill('[data-testid="v2-ai-exception-text"]', '大客户急插 120 箱 FG-MTS-01，1月6日交货，SO-2611');
  await page.click('[data-testid="v2-ai-exception-parse"]');
  await page.waitForSelector('[data-testid="v2-ai-exception-draft"]', { timeout: 15000 });
  assert((await page.inputValue('[data-testid="v2-ai-field-item_code"]')) === 'FG-MTS-01', `${label}: 解析草案回填物料编码`);
  assert((await page.inputValue('[data-testid="v2-ai-field-affected_qty"]')) === '120', `${label}: 解析草案回填数量`);
  assert((await page.inputValue('[data-testid="v2-ai-field-due_date"]')) === '2027-01-06', `${label}: 解析草案回填交期`);
  await page.click('[data-testid="v2-ai-exception-confirm"]');
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 40000 });
  await waitToastsGone(page);
  const payload = captured.exceptionPayload || {};
  assert(payload.event_type === 'RUSH_ORDER' && payload.item_code === 'FG-MTS-01' && Number(payload.affected_qty) === 120, `${label}: AI 草案经人工确认后喂给确定性 /v2/planning/exception`);
  assert(payload.due_date === '2027-01-06' && payload.order_no === 'SO-2611' && payload.customer_code === 'CUST-KA-01', `${label}: 确认请求透传交期/订单号/客户`);
  assert(payload.source_channel === 'AI_CONFIRMED', `${label}: 确认请求标记 AI_CONFIRMED 来源`);
  assert(!('otif_rate' in payload) && !('kpis' in payload), `${label}: 前端确认请求不携带 LLM KPI 字段`);
  const cardsText = await page.locator('.v2-plan-grid').innerText();
  assert(cardsText.includes('方案') && (await page.locator('[data-testid="v2-plan-card-C"]').count()) === 1, `${label}: 确定性引擎返回三方案并渲染`);
  await scrollMainTop(page);
  await shot(page, 'after_ai_exception_confirmed_1440x900.png', `${label}-confirmed`);
  await page.unroute('**/api/v1/v2/ai/parse-exception');
  await page.unroute('**/api/v1/v2/planning/exception');

  // 经验规则：mock LLM 编译成功 -> 前端确认保存为真实 DRAFT（不自动生效）
  const ruleCode = `EXP-AI-VRT-${Date.now().toString(36).toUpperCase().slice(-6)}`;
  await page.route('**/api/v1/v2/ai/compile-rule', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      code: 'OK',
      data: {
        degraded: false, reason: '', model: 'mock:deepseek-chat',
        draft: {
          rule_code: '', title_zh: '同品类优先连产', raw_nl_text: '同品类尽量连着做，少换型',
          constraint_strength: 'SOFT', priority_weight: 40,
          scope_json: { factory_code: 'FAC01' },
          compiled_dsl_json: { type: 'PREFER_CONSECUTIVE_SAME_CATEGORY', group_by: 'category_code', soft_penalty_weight: 40, allow_violation: true },
          status: 'DRAFT', conflict_check_status: 'PASSED', conflict_detail_json: { conflicts: [], result: 'PASSED' },
        },
        conflict_check: { status: 'PASSED', detail: { conflicts: [], result: 'PASSED' } },
        guardrail_notes: [], persisted: false, requires_confirmation: true, status: 'DRAFT',
        requested_by: 'mock(admin)', message: '已生成默认 SOFT 草案，需人工确认',
      },
      message: 'ok',
    }),
  }));
  await page.goto(`${base}/v2/config`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-open-ai-rule"]', { timeout: 20000 });
  await page.locator('[data-testid="v2-section-rules"]').scrollIntoViewIfNeeded();
  await page.click('[data-testid="v2-open-ai-rule"]');
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"]');
  await page.fill('[data-testid="v2-ai-rule-text"]', '同品类尽量连着做，少换型');
  await page.click('[data-testid="v2-ai-rule-compile"]');
  await page.waitForSelector('[data-testid="v2-ai-rule-draft"]', { timeout: 15000 });
  const ruleDraftText = await page.locator('[data-testid="v2-ai-rule-draft"]').innerText();
  assert(ruleDraftText.includes('SOFT') && ruleDraftText.includes('40') && ruleDraftText.includes('PASSED'), `${label}: 规则草案显示 SOFT/优先级/冲突预检 PASSED`);
  await page.fill('[data-testid="v2-ai-rule-code"]', ruleCode);
  await page.click('[data-testid="v2-ai-rule-save"]');
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"]', { state: 'detached', timeout: 20000 });
  await page.waitForFunction((code) => document.body.innerText.includes(code), ruleCode, { timeout: 20000 });
  await waitToastsGone(page);
  const ruleCard = page.locator(`[data-testid="v2-rule-${ruleCode}"]`);
  assert((await ruleCard.count()) === 1, `${label}: 人工确认后 AI 规则草案已保存到规则库`);
  const savedText = await ruleCard.innerText();
  assert(savedText.includes('SOFT') && savedText.includes('DRAFT'), `${label}: 保存后为默认 SOFT / DRAFT，未跳过人工确认直接生效`);
  await page.locator('[data-testid="v2-section-rules"]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  await shot(page, 'after_ai_rule_saved_draft_1440x900.png', `${label}-rule-saved`);
  await page.unroute('**/api/v1/v2/ai/compile-rule');
  await ctx.close();
}

for (const [vpName, width, height] of [['1440x900', 1440, 900], ['1280x800', 1280, 800]]) {
  console.log(`\n=== viewport ${vpName} ===`);
  await captureViewport(width, height, vpName);
}
console.log('\n=== empty scope ===');
await captureEmptyScope();
console.log('\n=== mocked AI success functional checks ===');
await runMockedAiSuccessChecks();

await browser.close();
assert(summary.console_errors.length === 0, `全流程 console error 数为 0 (实际 ${summary.console_errors.length}: ${summary.console_errors.slice(0, 3).join(' | ')})`);
assert(summary.page_errors.length === 0, `全流程 pageerror 数为 0 (实际 ${summary.page_errors.length}: ${summary.page_errors.slice(0, 3).join(' | ')})`);
fs.writeFileSync(path.join(outDir, 'after_vrt_result.json'), JSON.stringify(summary, null, 2));
console.log('\nVRT_P3_AFTER_RESULT=' + JSON.stringify({ checks: Object.keys(summary.checks).length, screenshots: summary.screenshots.length, console_errors: summary.console_errors.length, page_errors: summary.page_errors.length }));
console.log('VRT_P3_EXIT=0');
