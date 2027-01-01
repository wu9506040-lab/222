/**
 * SCM v2 P3-4 全层级（1–4 级）界面逐点走查 + 全链路逻辑审计（真实 Playwright 点击）。
 *
 * 覆盖 5 种状态（默认端口，可用环境变量覆盖）：
 *   1) normal       http://127.0.0.1:8011  黄金数据 + local 数仓
 *   2) disconnected http://127.0.0.1:8012  SCM_DATA_SOURCE=doris + 127.0.0.1:19999 不可达（503）
 *   3) zero         http://127.0.0.1:8013  数仓 9 表 0 行 + PG v2 控制面/字典/规则/基线 0 行
 *   4) nokey        http://127.0.0.1:8014  黄金数据 + 显式无 LLM API Key
 *   5) invalid/empty 表单在 normal 上逐项真实提交
 *
 * 输出：docs/v2_p3/full_audit_vrt/ 截图 + full_audit_result.json
 * 用法（frontend 目录下）：node scripts/v2_full_chain_audit.mjs
 */
import { chromium } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const bases = {
  normal: process.env.V2_AUDIT_NORMAL || 'http://127.0.0.1:8011',
  disconnected: process.env.V2_AUDIT_DISCONNECTED || 'http://127.0.0.1:8012',
  zero: process.env.V2_AUDIT_ZERO || 'http://127.0.0.1:8013',
  nokey: process.env.V2_AUDIT_NOKEY || 'http://127.0.0.1:8014',
};
const outDir = path.resolve(process.env.V2_AUDIT_OUT || '../docs/v2_p3/full_audit_vrt');
fs.mkdirSync(outDir, { recursive: true });
const CHROME = process.env.V2_CHROME || 'C:/Users/Administrator/AppData/Local/ms-playwright/chromium-1255/chrome-win64/chrome.exe';

const summary = {
  started_at: new Date().toISOString(),
  bases,
  checks: {},
  check_count: 0,
  screenshots: [],
  console_errors: [],
  page_errors: [],
  expected_network_console_errors: [],
  unexpected_http_errors: [],
  states: {},
  observations: [],
};
let assertions = 0;

function assert(cond, msg) {
  if (!cond) throw new Error(`AUDIT_ASSERT_FAIL: ${msg}`);
  assertions += 1;
  summary.checks[msg] = true;
  summary.check_count = assertions;
}
const fmtNum = (v, digits = 2) => {
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(digits) : '—';
};
const fmtPct = (v) => {
  const n = Number(v);
  return Number.isFinite(n) ? `${(n * 100).toFixed(2)}%` : '—';
};
const fmtInt = (v) => {
  const n = Number(v);
  return Number.isFinite(n) ? String(Math.round(n)) : '—';
};
const addDays = (iso, days) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || '').trim());
  if (!m) return iso;
  return new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + Number(days))).toISOString().slice(0, 10);
};
const pathOf = (url) => new URL(url).pathname;

async function api(base, apiPath, { method = 'GET', token = null, body = null } = {}) {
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

const tokenCache = new Map();
async function login(base, label) {
  if (tokenCache.has(base)) return tokenCache.get(base);
  const res = await api(base, '/api/v1/auth/login', { method: 'POST', body: { username: 'admin', password: '123456' } });
  const token = res.json?.data?.token;
  assert(res.status === 200 && !!token, `${label}: admin 登录成功拿到 token`);
  tokenCache.set(base, token);
  return token;
}

const browser = await chromium.launch({ headless: true, executablePath: CHROME });

function attachPage(page, label, network, opts = {}) {
  const expectedStatuses = opts.expectedStatuses || [];
  const expectNoHttpErrors = opts.expectNoHttpErrors !== false;
  page.on('console', (msg) => {
    if (msg.type() !== 'error') return;
    const loc = msg.location();
    const entry = { label, text: msg.text(), url: loc?.url || '' };
    if (expectedStatuses.length && /Failed to load resource/i.test(entry.text) && expectedStatuses.some((s) => entry.text.includes(`status of ${s}`))) {
      summary.expected_network_console_errors.push(entry);
    } else {
      summary.console_errors.push(entry);
    }
  });
  page.on('pageerror', (err) => summary.page_errors.push({ label, message: err.message }));
  page.on('response', (resp) => {
    const p = pathOf(resp.url());
    if (!p.startsWith('/api/v1/v2/')) return;
    const st = resp.status();
    network.v2.push({ method: resp.request().method(), path: p, status: st });
    if (st >= 400) {
      if (expectedStatuses.includes(st)) {
        network.expected_errors.push({ method: resp.request().method(), path: p, status: st });
      } else if (expectNoHttpErrors) {
        network.unexpected.push({ method: resp.request().method(), path: p, status: st });
      }
    }
  });
}

async function newPage(base, label, width, height, opts = {}) {
  const token = await login(base, label);
  const bctx = await browser.newContext({ viewport: { width, height }, acceptDownloads: true });
  await bctx.addInitScript((tok) => {
    localStorage.setItem('platform_auth_token', tok);
    localStorage.setItem('platform_session_token', tok);
    localStorage.setItem('smart_mfg_token', tok);
  }, token);
  const page = await bctx.newPage();
  const network = { v2: [], expected_errors: [], unexpected: [] };
  attachPage(page, label, network, opts);
  page.setDefaultTimeout(20000);
  page.setDefaultNavigationTimeout(45000);
  return { bctx, page, network, token };
}

async function shot(page, name) {
  const file = path.join(outDir, name);
  await page.screenshot({ path: file, fullPage: false });
  summary.screenshots.push(name);
  console.log(`[shot] ${name}`);
}

async function scrollMainTop(page) {
  await page.evaluate(() => {
    const el = document.querySelector('#main-content');
    if (el) el.scrollTop = 0;
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(150);
}

async function waitToastsGone(page) {
  await page.waitForFunction(() => document.querySelectorAll('.toast-item').length === 0, null, { timeout: 8000 }).catch(() => {});
  await page.waitForTimeout(120);
}

async function closeModal(page, testId) {
  await page.locator(`[data-testid="${testId}"] .v2-icon-btn`).click();
  await page.waitForSelector(`[data-testid="${testId}"]`, { state: 'detached', timeout: 10000 });
}

async function waitPost(page, pathname, action, timeout = 90000) {
  const [resp] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === pathname, { timeout }),
    action(),
  ]);
  let reqBody = null;
  try { reqBody = resp.request().postDataJSON(); } catch { /* non-json */ }
  let json = null;
  try { json = await resp.json(); } catch { /* empty */ }
  return { resp, status: resp.status(), reqBody, json };
}

async function waitGet(page, pathname, action, timeout = 60000) {
  const [resp] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'GET' && pathOf(r.url()) === pathname, { timeout }),
    action(),
  ]);
  let json = null;
  try { json = await resp.json(); } catch { /* empty */ }
  return { resp, status: resp.status(), json };
}

async function assertNoForbiddenWords(page, selector, label) {
  const text = await page.locator(selector).innerText();
  assert(!/白盒|沙盘|利润计算/.test(text), `${label}: 页面不含“白盒/沙盘/利润计算”受限词`);
}

async function assertLayout(page, selector, label) {
  const res = await page.evaluate((sel) => {
    const root = document.querySelector(sel);
    if (!root) return { missing: true };
    const vw = window.innerWidth;
    const clipped = [];
    root.querySelectorAll('button, a, h1, h2, h3, .v2-plan-card, .v2-kpi-main strong, .v2-kpi-cell strong').forEach((el) => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0 && (r.right > vw + 2 || r.left < -2)) {
        clipped.push(`${el.tagName}.${String(el.className).slice(0, 24)}`);
      }
    });
    const cards = Array.from(root.querySelectorAll('[data-testid^="v2-plan-card-"]')).map((el) => el.getBoundingClientRect());
    let overlap = false;
    for (let i = 0; i < cards.length; i += 1) {
      for (let j = i + 1; j < cards.length; j += 1) {
        const a = cards[i]; const b = cards[j];
        if (!(a.right <= b.left + 1 || b.right <= a.left + 1 || a.bottom <= b.top + 1 || b.bottom <= a.top + 1)) overlap = true;
      }
    }
    return {
      missing: false,
      doc_overflow: document.documentElement.scrollWidth > vw + 2,
      clipped: clipped.slice(0, 8),
      overlap,
    };
  }, selector);
  assert(!res.missing, `${label}: 根节点存在`);
  assert(!res.doc_overflow, `${label}: 无页面级横向溢出`);
  assert(res.clipped.length === 0, `${label}: 无交互/标题元素越界截断 (${res.clipped.join(' | ')})`);
  assert(!res.overlap, `${label}: 三方案卡片无重叠`);
}

async function assertModalInViewport(page, modalTestId, label) {
  const box = await page.evaluate((id) => {
    const el = document.querySelector(`[data-testid="${id}"]`);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { top: r.top, left: r.left, right: r.right, bottom: r.bottom, vw: window.innerWidth, vh: window.innerHeight };
  }, modalTestId);
  assert(!!box && box.top >= -1 && box.left >= -1 && box.right <= box.vw + 1 && box.bottom <= box.vh + 1,
    `${label}: 弹窗完整位于视口内无截断`);
}

async function assertNetworkClean(network, label) {
  assert(network.unexpected.length === 0, `${label}: 无非预期 4xx/5xx (${JSON.stringify(network.unexpected.slice(0, 4))})`);
}

function assertPlansResponse(data, label, expectedType) {
  assert(data && data.event_type === expectedType, `${label}: 后端返回 event_type=${expectedType}`);
  assert(data.plans && ['A', 'B', 'C'].every((l) => !!data.plans[l]), `${label}: 返回 A/B/C 三套方案`);
  assert(data.all_plans_hard_constraints_ok === true, `${label}: 三方案硬约束均通过`);
  assert(data.briefs_four_parts_complete === true, `${label}: 四段式简报完整`);
  assert(data.plans && data.plans[data.recommended_plan], `${label}: 推荐方案存在`);
  for (const l of ['A', 'B', 'C']) {
    const brief = data.plans[l].brief || {};
    assert(['changed', 'before_after', 'impact', 'why'].every((k) => String(brief[k] || '').trim().length > 0),
      `${label}: 方案 ${l} 四段式简报四段均非空`);
    assert(data.plans[l].work_order_package?.profit_amount_nullable === null, `${label}: 方案 ${l} profit_amount_nullable 恒空`);
    assert(data.plans[l].kpis?.profit_amount_nullable === null, `${label}: 方案 ${l} KPI profit_amount_nullable 恒空`);
  }
}

async function verifyPlansAndBriefUI(page, data, label) {
  const LBLOCK = { changed: 'v2-brief-changed', before_after: 'v2-brief-before-after', impact: 'v2-brief-impact', why: 'v2-brief-why' };
  for (const l of ['A', 'B', 'C']) {
    const plan = data.plans[l];
    const k = plan.kpis;
    await page.locator(`[data-testid="v2-plan-card-${l}"]`).click();
    await page.waitForFunction((x) => document.querySelector(`[data-testid="v2-plan-card-${x}"]`)?.classList.contains('is-selected'), l, { timeout: 10000 });
    const card = await page.locator(`[data-testid="v2-plan-card-${l}"]`).innerText();
    assert(card.includes(`方案 ${l}`) && card.includes(plan.name), `${label}: 卡片 ${l} 名称与后端一致`);
    assert(card.includes(fmtPct(k.otif_rate)), `${label}: 卡片 ${l} OTIF=${fmtPct(k.otif_rate)} 与后端一致`);
    assert(card.includes(`${fmtNum(k.inventory_dos_total, 2)} 天`), `${label}: 卡片 ${l} 库存天数与后端一致`);
    assert(card.includes(`${fmtInt(k.changeover_count)} 次 / ${fmtInt(k.changeover_minutes)} 分`), `${label}: 卡片 ${l} 换型次数/分钟与后端一致`);
    assert(card.includes(`${fmtNum(k.overtime_hours, 2)} h`), `${label}: 卡片 ${l} 加班小时与后端一致`);
    assert(card.includes(`${fmtInt(k.shortage_qty)} 箱`), `${label}: 卡片 ${l} 缺口与后端一致`);
    assert(card.includes(`${fmtInt(k.ending_fg_inventory)} 箱`), `${label}: 卡片 ${l} 期末库存与后端一致`);
    assert(card.includes(`变动工单 ${fmtInt(k.changed_work_orders)} 张`), `${label}: 卡片 ${l} 变动工单与后端一致`);
    assert(card.includes(`硬约束 ${plan.hard_constraints === 'OK' ? '通过' : '未通过'}`), `${label}: 卡片 ${l} 硬约束状态与后端一致`);
    if (data.recommended_plan === l) assert(card.includes('推荐'), `${label}: 推荐方案 ${l} 标注“推荐”`);
    for (const o of (plan.deferred_orders || [])) assert(card.includes(o), `${label}: 卡片 ${l} 展示顺延订单 ${o}`);
    const panel = await page.locator('.v2-brief-panel').innerText();
    assert(panel.includes(`方案 ${l} · ${plan.name}`), `${label}: 简报标题切到方案 ${l}`);
    for (const [key, tid] of Object.entries(LBLOCK)) {
      const block = await page.locator(`[data-testid="${tid}"]`).innerText();
      assert(block.includes(String(plan.brief[key]).trim()), `${label}: 方案 ${l} 简报 ${key} 与后端一致`);
    }
  }
  for (const l of ['A', 'B', 'C']) {
    await page.locator(`[data-testid="v2-brief-tab-${l}"]`).click();
    await page.waitForFunction((x) => document.querySelector(`[data-testid="v2-brief-tab-${x}"]`)?.getAttribute('aria-selected') === 'true', l, { timeout: 10000 });
    const panel = await page.locator('.v2-brief-panel').innerText();
    assert(panel.includes(`方案 ${l} · ${data.plans[l].name}`), `${label}: 简报标签 ${l} 切换后展示对应方案`);
  }
  const summaryText = await page.locator('[data-testid="v2-event-summary"]').innerText();
  const pe = data.parsed_event || {};
  if (pe.item_code) assert(summaryText.includes(String(pe.item_code)), `${label}: 事件摘要展示 item_code=${pe.item_code}`);
  if (pe.line_code) assert(summaryText.includes(String(pe.line_code)), `${label}: 事件摘要展示 line_code=${pe.line_code}`);
  if (pe.affected_qty != null) assert(summaryText.includes(`${fmtInt(pe.affected_qty)} 箱`), `${label}: 事件摘要展示数量=${fmtInt(pe.affected_qty)} 箱`);
  if (pe.due_date) assert(summaryText.includes(`交期 ${String(pe.due_date).slice(0, 10)}`), `${label}: 事件摘要展示交期`);
  if (expectedTypeText(data) === 'LINE_OUTAGE' && data.outage_window_output_and_load === 0) {
    assert(summaryText.includes('停机窗口零产出'), `${label}: 事件摘要展示停机窗口零产出`);
  }
  if (expectedTypeText(data) === 'RM_QC_REJECT' && data.pre_replan_blocked) {
    assert(summaryText.includes(`重排前缺口 ${data.pre_replan_blocked.shortage_kg}kg`), `${label}: 事件摘要展示重排前缺口`);
  }
}
function expectedTypeText(data) { return data.event_type; }

async function triggerManualException(page, eventType, fillFn) {
  await page.locator(`[data-testid="v2-trigger-${eventType}"]`).click();
  await page.waitForSelector('[data-testid="v2-exception-modal"]');
  await fillFn();
  return waitPost(page, '/api/v1/v2/planning/exception', () => page.click('[data-testid="v2-exception-submit"]'), 90000);
}

async function runNormal1280Snapshots() {
  const label = 'normal-1280x800';
  const { bctx, page, network } = await newPage(bases.normal, label, 1280, 800);
  const token = await login(bases.normal, label);
  const scopes = (await api(bases.normal, '/api/v1/v2/planning/scopes', { token })).json.data.scopes;
  const scope = scopes[0];
  const ctxResp = await api(bases.normal, `/api/v1/v2/planning/context?tenant_id=${encodeURIComponent(scope.tenant_id)}&factory_code=${encodeURIComponent(scope.factory_code)}`, { token });
  const ctx = ctxResp.json.data;
  await page.goto(`${bases.normal}/v2`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="v2-open-ai-exception"]', { timeout: 20000 });
  await scrollMainTop(page);
  await assertNoForbiddenWords(page, '[data-testid="v2-workbench"]', label);
  await assertLayout(page, '[data-testid="v2-workbench"]', `${label} 工作台`);
  await shot(page, 'L1_workbench_normal_1280x800.png');

  const due = addDays(ctx.window.plan_start, 2);
  const r = await triggerManualException(page, 'RUSH_ORDER', async () => {
    await page.selectOption('[data-testid="v2-rush-item"]', 'FG-MTS-01');
    await page.fill('[data-testid="v2-rush-qty"]', '120');
    await page.fill('[data-testid="v2-rush-due"]', due);
    await page.fill('[data-testid="v2-rush-order"]', 'SO-2611');
    await page.fill('[data-testid="v2-rush-customer"]', 'CUST-KA-01');
  });
  assert(r.status === 200, `${label}: 紧急插单 200`);
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 40000 });
  await waitToastsGone(page);
  await scrollMainTop(page);
  await assertLayout(page, '[data-testid="v2-workbench"]', `${label} 三方案`);
  await page.locator('[data-testid="v2-brief-tab-B"]').click();
  await shot(page, 'L2_exception_rush_plans_1280x800.png');

  await page.goto(`${bases.normal}/v2/config`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="v2-section-rules"]', { timeout: 20000 });
  await page.waitForTimeout(500);
  await scrollMainTop(page);
  await assertNoForbiddenWords(page, '[data-testid="v2-config-center"]', label);
  await assertLayout(page, '[data-testid="v2-config-center"]', `${label} 配置中心`);
  await shot(page, 'L1_config_normal_1280x800.png');
  await assertNetworkClean(network, label);
  await bctx.close();
}

async function verifyMultiScopeSwitchControl() {
  // 真实数据只有 1 个范围；用路由拦截补充验证“多范围时顶栏下拉切换”控件请求参数闭环。
  const label = 'normal-multiscope-control';
  const { bctx, page, token } = await newPage(bases.normal, label, 1440, 900);
  const scopes = (await api(bases.normal, '/api/v1/v2/planning/scopes', { token })).json.data.scopes;
  const scope = scopes[0];
  const ctx = (await api(bases.normal, `/api/v1/v2/planning/context?tenant_id=${encodeURIComponent(scope.tenant_id)}&factory_code=${encodeURIComponent(scope.factory_code)}`, { token })).json.data;
  const alt = { tenant_id: `${scope.tenant_id}_ALT`, factory_code: `${scope.factory_code}_ALT`, label: 'ALT / ALT' };
  const seen = [];
  await page.route('**/api/v1/v2/planning/scopes', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ code: 'OK', data: { scopes: [scope, alt], count: 2 }, message: '' }),
  }));
  await page.route('**/api/v1/v2/planning/context*', async (route) => {
    const u = new URL(route.request().url());
    const t = u.searchParams.get('tenant_id');
    seen.push({ tenant_id: t, factory_code: u.searchParams.get('factory_code') });
    if (t === alt.tenant_id) {
      return route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ code: 'OK', data: { ...ctx, tenant_id: alt.tenant_id, factory_code: alt.factory_code }, message: '' }),
      });
    }
    return route.continue();
  });
  await page.goto(`${bases.normal}/v2`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="v2-scope-select"]', { timeout: 15000 });
  await page.selectOption('[data-testid="v2-scope-select"]', `${alt.tenant_id}::${alt.factory_code}`);
  await page.waitForFunction((t) => document.querySelector('[data-testid="v2-workbench"]')?.innerText.includes(`账套 ${t}`), alt.tenant_id, { timeout: 15000 });
  assert(seen.some((x) => x.tenant_id === alt.tenant_id && x.factory_code === alt.factory_code), `${label}: 顶栏范围切换后 context 请求携带新租户/工厂`);
  await page.selectOption('[data-testid="v2-scope-select"]', `${scope.tenant_id}::${scope.factory_code}`);
  await page.waitForFunction((t) => document.querySelector('[data-testid="v2-workbench"]')?.innerText.includes(`账套 ${t}`), scope.tenant_id, { timeout: 15000 });
  assert(seen.some((x) => x.tenant_id === scope.tenant_id && x.factory_code === scope.factory_code), `${label}: 切回原范围 context 请求携带原租户/工厂`);
  await bctx.close();
}

async function runNormalFullFlow() {
  const label = 'normal-1440x900';
  const base = bases.normal;
  const { bctx, page, network, token } = await newPage(base, label, 1440, 900);
  const scopes = (await api(base, '/api/v1/v2/planning/scopes', { token })).json.data.scopes;
  assert(scopes.length >= 1, `${label}: 正常态动态 scopes 至少 1 个`);
  const scope = scopes[0];
  const ctxResp = await api(base, `/api/v1/v2/planning/context?tenant_id=${encodeURIComponent(scope.tenant_id)}&factory_code=${encodeURIComponent(scope.factory_code)}`, { token });
  const ctx = ctxResp.json.data;
  assert(ctxResp.status === 200 && ctx.data_available === true, `${label}: 正常态 context data_available=true`);
  assert(ctx.baseline_work_order_count > 0 && ctx.baseline_kpi, `${label}: 正常态存在基线工单与 KPI`);
  const rep = (summary.states.normal = { flow: label, scope, scope_loader: {}, mode_switch: {}, exceptions: {}, export: {}, ai_exception: {}, tooltips: {}, config: {} });

  await page.goto(`${base}/v2`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="v2-open-ai-exception"]', { timeout: 20000 });
  const workbenchText = await page.locator('[data-testid="v2-workbench"]').innerText();
  assert(workbenchText.includes(scope.tenant_id) && workbenchText.includes(scope.factory_code), `${label}: 顶栏租户/工厂由后端动态范围接口填充`);
  assert(workbenchText.includes(ctx.window.plan_start) && workbenchText.includes(ctx.window.plan_end), `${label}: 主屏展示动态计划期`);
  assert((await page.locator('[data-testid="v2-empty-scope"]').count()) === 0, `${label}: 正常态不出现空范围引导`);
  await assertNoForbiddenWords(page, '[data-testid="v2-workbench"]', label);
  await scrollMainTop(page);
  await assertLayout(page, '[data-testid="v2-workbench"]', `${label} 初始工作台`);
  await shot(page, 'L1_workbench_normal_1440x900.png');

  // 1 级导航：执行台 -> 配置中心 -> 返回执行台
  await Promise.all([
    page.waitForURL('**/v2/config'),
    page.locator('[data-testid="v2-config-link"]').click(),
  ]);
  await page.waitForSelector('[data-testid="v2-config-center"]', { timeout: 15000 });
  assert(pathOf(page.url()) === '/v2/config', `${label}: 执行台跳转配置中心成功`);
  await Promise.all([
    page.waitForURL((u) => pathOf(u.toString()) === '/v2'),
    page.locator('[data-testid="v2-back-workbench"]').click(),
  ]);
  await page.waitForSelector('[data-testid="v2-open-ai-exception"]', { timeout: 15000 });
  assert(pathOf(page.url()) === '/v2', `${label}: 配置中心返回执行台成功`);
  rep.scope_loader.nav_roundtrip = true;

  // 2 级：SKU 下拉逐项切换
  const itemCodes = ctx.items.map((i) => i.item_code);
  const optionVals = await page.locator('[data-testid="v2-mode-item"] option').evaluateAll((opts) => opts.map((o) => o.value));
  assert(optionVals.length === itemCodes.length && optionVals.every((v) => itemCodes.includes(v)), `${label}: SKU 下拉选项与后端 context items 一致`);
  for (const code of optionVals) {
    await page.selectOption('[data-testid="v2-mode-item"]', code);
    const mi = ctx.planning_modes[code] || { plan_mode: 'MTS', forecast_weight: 1 };
    const expected = `当前 ${mi.plan_mode === 'MTO' ? 'MTO' : 'MTS'} · 预测权重 ${Number(mi.forecast_weight ?? (mi.plan_mode === 'MTO' ? 0 : 1))}`;
    await page.waitForFunction((exp) => document.querySelector('[data-testid="v2-mode-state"]')?.textContent?.includes(exp), expected, { timeout: 5000 });
  }
  assert(optionVals.length > 0, `${label}: 已逐项切换 SKU 下拉 (${optionVals.length} 项)`);
  const mtsItem = itemCodes.find((c) => (ctx.planning_modes[c]?.plan_mode || 'MTS') === 'MTS') || itemCodes[0];
  await page.selectOption('[data-testid="v2-mode-item"]', mtsItem);

  // 2 级：MTS -> MTO -> MTS 快切，核对预测权重 1↔0 与净需求变化
  const beforeSwitchCtx = (await api(base, `/api/v1/v2/planning/context?tenant_id=${encodeURIComponent(scope.tenant_id)}&factory_code=${encodeURIComponent(scope.factory_code)}`, { token })).json.data;
  assert((beforeSwitchCtx.planning_modes[mtsItem]?.plan_mode || 'MTS') === 'MTS', `${label}: 快切前 ${mtsItem} 为 MTS`);
  const mto = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-mode-MTO"]').click());
  assert(mto.status === 200 && mto.json?.code === 'OK', `${label}: MTS→MTO 快切接口 200 OK`);
  assert(mto.reqBody.tenant_id === scope.tenant_id && mto.reqBody.factory_code === scope.factory_code && mto.reqBody.item_code === mtsItem && mto.reqBody.plan_mode === 'MTO', `${label}: MTS→MTO 请求参数与界面范围/物料一致`);
  const mtoPr = mto.json.data.planning_result;
  assert(mtoPr.planning_mode === 'MTO' && mtoPr.forecast_weight === 0 && mtoPr.forecast_driven_work_orders === 0, `${label}: MTO 返回预测权重=0、预测驱动工单=0`);
  await page.waitForFunction((it) => document.querySelector('[data-testid="v2-mode-state"]')?.textContent?.includes(`当前 MTO · 预测权重 0`), mtsItem, { timeout: 20000 });
  const ctxMto = (await api(base, `/api/v1/v2/planning/context?tenant_id=${encodeURIComponent(scope.tenant_id)}&factory_code=${encodeURIComponent(scope.factory_code)}`, { token })).json.data;
  assert(ctxMto.planning_modes[mtsItem]?.plan_mode === 'MTO' && Number(ctxMto.planning_modes[mtsItem]?.forecast_weight) === 0, `${label}: 快切后 context 接口 ${mtsItem} 为 MTO/权重 0`);
  await shot(page, 'L2_mode_switch_MTO_1440x900.png');

  const mts = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-mode-MTS"]').click());
  assert(mts.status === 200 && mts.json?.code === 'OK', `${label}: MTO→MTS 快切接口 200 OK`);
  assert(mts.reqBody.plan_mode === 'MTS' && mts.reqBody.item_code === mtsItem, `${label}: MTO→MTS 请求参数正确`);
  const mtsPr = mts.json.data.planning_result;
  assert(mtsPr.planning_mode === 'MTS' && mtsPr.forecast_weight === 1 && mtsPr.forecast_driven_work_orders === 1, `${label}: MTS 返回预测权重=1、预测驱动工单=1`);
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-mode-state"]')?.textContent?.includes('当前 MTS · 预测权重 1'), null, { timeout: 20000 });
  const ctxMts = (await api(base, `/api/v1/v2/planning/context?tenant_id=${encodeURIComponent(scope.tenant_id)}&factory_code=${encodeURIComponent(scope.factory_code)}`, { token })).json.data;
  assert(ctxMts.planning_modes[mtsItem]?.plan_mode === 'MTS' && Number(ctxMts.planning_modes[mtsItem]?.forecast_weight) === 1, `${label}: 切回后 context 接口 ${mtsItem} 为 MTS/权重 1`);
  assert(Number.isFinite(Number(mtoPr.planned_production_total)) && Number.isFinite(Number(mtsPr.planned_production_total)), `${label}: 净需求/计划产出为确定性数值`);
  assert(Number(mtoPr.planned_production_total) !== Number(mtsPr.planned_production_total), `${label}: MTO 与 MTS 净需求(计划产出)发生变化 (${mtoPr.planned_production_total} -> ${mtsPr.planned_production_total})`);
  rep.mode_switch = {
    item_code: mtsItem,
    mto: { forecast_weight: mtoPr.forecast_weight, forecast_driven_work_orders: mtoPr.forecast_driven_work_orders, gross_requirement_total: mtoPr.gross_requirement_total, effective_safety_stock: mtoPr.effective_safety_stock, planned_production_total: mtoPr.planned_production_total, control_plane_version_no: mtoPr.control_plane_version_no },
    mts: { forecast_weight: mtsPr.forecast_weight, forecast_driven_work_orders: mtsPr.forecast_driven_work_orders, gross_requirement_total: mtsPr.gross_requirement_total, effective_safety_stock: mtsPr.effective_safety_stock, planned_production_total: mtsPr.planned_production_total, control_plane_version_no: mtsPr.control_plane_version_no },
  };
  await waitToastsGone(page);

  // 2/3 级：三类异常手工入口逐一点开、提交、三方案卡片/简报逐一切换
  const dueRush = addDays(ctx.window.plan_start, 2);
  const outageStart = addDays(ctx.window.plan_start, 3);
  const outageEnd = addDays(ctx.window.plan_start, 4);
  assert(dueRush === '2027-01-06' && outageStart === '2027-01-07' && outageEnd === '2027-01-08', `${label}: 计划期动态推导出 GS-03/04 黄金日期`);

  const rush = await triggerManualException(page, 'RUSH_ORDER', async () => {
    await page.selectOption('[data-testid="v2-rush-item"]', 'FG-MTS-01');
    await page.fill('[data-testid="v2-rush-qty"]', '120');
    await page.fill('[data-testid="v2-rush-due"]', dueRush);
    await page.fill('[data-testid="v2-rush-order"]', 'SO-2611');
    await page.fill('[data-testid="v2-rush-customer"]', 'CUST-KA-01');
  });
  assert(rush.status === 200 && rush.json?.code === 'OK', `${label}: 紧急插单异常接口 200 OK`);
  assert(rush.reqBody.tenant_id === scope.tenant_id && rush.reqBody.factory_code === scope.factory_code && rush.reqBody.event_type === 'RUSH_ORDER', `${label}: 紧急插单请求携带范围与事件类型`);
  assert(rush.reqBody.item_code === 'FG-MTS-01' && Number(rush.reqBody.affected_qty) === 120 && rush.reqBody.due_date === dueRush && rush.reqBody.order_no === 'SO-2611' && rush.reqBody.customer_code === 'CUST-KA-01' && rush.reqBody.source_channel === 'UI', `${label}: 紧急插单请求参数与表单逐项一致`);
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 40000 });
  await waitToastsGone(page);
  assertPlansResponse(rush.json.data, `${label} RUSH`, 'RUSH_ORDER');
  await verifyPlansAndBriefUI(page, rush.json.data, `${label} RUSH`);
  assert((await page.locator('.v2-result-head h2').innerText()).includes('紧急插单 · 方案对比'), `${label}: 结果区标题显示“紧急插单 · 方案对比”`);
  await scrollMainTop(page);
  await assertNoForbiddenWords(page, '[data-testid="v2-workbench"]', `${label} RUSH`);
  await assertLayout(page, '[data-testid="v2-workbench"]', `${label} RUSH 三方案`);
  await shot(page, 'L2_exception_rush_plans_1440x900.png');

  // 方案 B 选中态 -> 导出请求/下载文件与后端返回逐项闭环
  await page.locator('[data-testid="v2-plan-card-B"]').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-plan-card-B"]')?.classList.contains('is-selected'));
  const exportTitle = await page.locator('.v2-export-title').innerText();
  assert(exportTitle.includes('方案 B') && exportTitle.includes(rush.json.data.plans.B.name), `${label}: 选中方案 B 后导出栏标题同步`);
  const downloadPromise = page.waitForEvent('download', { timeout: 30000 });
  const exportWait = await waitPost(page, '/api/v1/v2/planning/exception/export', () => page.locator('[data-testid="v2-export-package"]').click(), 90000);
  const download = await downloadPromise;
  const dlPath = await download.path();
  const downloadedText = fs.readFileSync(dlPath, 'utf8');
  const downloaded = JSON.parse(downloadedText);
  const exported = exportWait.json.data;
  assert(exportWait.status === 200 && exportWait.json?.code === 'OK', `${label}: 标准工单包导出接口 200 OK`);
  assert(exportWait.reqBody.plan_label === 'B' && exportWait.reqBody.event_type === 'RUSH_ORDER' && exportWait.reqBody.item_code === 'FG-MTS-01' && Number(exportWait.reqBody.affected_qty) === 120, `${label}: 导出请求携带选中方案 B 与原异常参数`);
  assert(download.suggestedFilename().endsWith('.json') && download.suggestedFilename().includes('标准工单包'), `${label}: 下载文件名为标准工单包 JSON`);
  assert(downloadedText.length > 0 && JSON.stringify(downloaded) === JSON.stringify(exported), `${label}: 下载 JSON 内容与后端导出返回逐字节一致`);
  assert(exported.standard_executable === true && exported.external_write_performed === false && exported.profit_calculation_performed === false, `${label}: 工单包标准可执行且不直写外部系统、不做利润计算`);
  assert(exported.profit_amount_nullable === null, `${label}: 工单包 profit_amount_nullable 严格为 null`);
  assert(exported.work_order_count > 0 && Array.isArray(exported.work_orders) && exported.work_orders.length === exported.work_order_count, `${label}: 工单包 work_order_count 与工单列表长度一致 (${exported.work_order_count})`);
  assert(String(exported.exported_by || '').includes('admin'), `${label}: 导出人来自 trusted_actor_name=admin`);
  assert(exported.work_order_count === rush.json.data.plans.B.work_order_package.work_order_count, `${label}: 导出工单数与界面方案 B 工单包工单数一致`);
  rep.export = { selected_plan: 'B', suggested_filename: download.suggestedFilename(), bytes: downloadedText.length, work_order_count: exported.work_order_count, external_write_performed: exported.external_write_performed, profit_amount_nullable: exported.profit_amount_nullable };
  rep.exceptions.RUSH_ORDER = {
    request: rush.reqBody, recommended_plan: rush.json.data.recommended_plan,
    plans: Object.fromEntries(['A', 'B', 'C'].map((l) => [l, { name: rush.json.data.plans[l].name, otif_rate: rush.json.data.plans[l].kpis.otif_rate, changeover_count: rush.json.data.plans[l].kpis.changeover_count, shortage_qty: rush.json.data.plans[l].kpis.shortage_qty }])),
  };
  await waitToastsGone(page);

  // 产线停机缺人
  const outage = await triggerManualException(page, 'LINE_OUTAGE', async () => {
    await page.selectOption('[data-testid="v2-outage-line"]', 'LN-02');
    await page.fill('[data-testid="v2-outage-start"]', outageStart);
    await page.fill('[data-testid="v2-outage-end"]', outageEnd);
  });
  assert(outage.status === 200 && outage.json?.code === 'OK', `${label}: 产线停机异常接口 200 OK`);
  assert(outage.reqBody.event_type === 'LINE_OUTAGE' && outage.reqBody.line_code === 'LN-02' && outage.reqBody.outage_start_time === outageStart && outage.reqBody.outage_end_time === outageEnd && outage.reqBody.source_channel === 'UI', `${label}: 产线停机请求参数与表单一致`);
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 40000 });
  await waitToastsGone(page);
  assertPlansResponse(outage.json.data, `${label} OUTAGE`, 'LINE_OUTAGE');
  assert(outage.json.data.outage_window_output_and_load === 0, `${label}: LN-02 停机窗口产出为 0`);
  assert((outage.json.data.plans.B.kpis.deferred_orders || []).some((x) => String(x).includes('SO-2610')), `${label}: 停机场景方案 B 顺延 SO-2610 与黄金真值一致`);
  await verifyPlansAndBriefUI(page, outage.json.data, `${label} OUTAGE`);
  assert((await page.locator('.v2-result-head h2').innerText()).includes('产线停机缺人 · 方案对比'), `${label}: 结果区标题显示“产线停机缺人 · 方案对比”`);
  await scrollMainTop(page);
  await assertLayout(page, '[data-testid="v2-workbench"]', `${label} OUTAGE 三方案`);
  await shot(page, 'L2_exception_outage_plans_1440x900.png');
  rep.exceptions.LINE_OUTAGE = { request: outage.reqBody, outage_window_output_and_load: outage.json.data.outage_window_output_and_load, recommended_plan: outage.json.data.recommended_plan, plan_b_deferred: outage.json.data.plans.B.kpis.deferred_orders };

  // 来料质检不合格
  const qc = await triggerManualException(page, 'RM_QC_REJECT', async () => {
    await page.selectOption('[data-testid="v2-qc-item"]', 'RM-01');
    await page.selectOption('[data-testid="v2-qc-batch"]', 'B-RM01-2606');
  });
  assert(qc.status === 200 && qc.json?.code === 'OK', `${label}: 来料质检不合格接口 200 OK`);
  assert(qc.reqBody.event_type === 'RM_QC_REJECT' && qc.reqBody.item_code === 'RM-01' && qc.reqBody.batch_no === 'B-RM01-2606' && Number(qc.reqBody.affected_qty) === 600 && qc.reqBody.source_channel === 'UI', `${label}: 来料拒收请求参数与表单一致`);
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 40000 });
  await waitToastsGone(page);
  assertPlansResponse(qc.json.data, `${label} QC`, 'RM_QC_REJECT');
  assert(qc.json.data.pre_replan_blocked?.shortage_kg === 171.52, `${label}: 来料拒收重排前缺口 171.52kg 与黄金真值一致`);
  assert(qc.json.data.rejected_batch?.['B-RM01-2606']?.qc_status === 'REJECTED' && qc.json.data.rejected_batch?.['B-RM01-2606']?.allocated_qty === 0, `${label}: 拒收批次冻结为 REJECTED 且零领料`);
  for (const l of ['A', 'B', 'C']) assert(qc.json.data.plans[l].kpis.rejected_batch_allocs === 0, `${label}: 方案 ${l} 拒收批次分配数为 0`);
  await verifyPlansAndBriefUI(page, qc.json.data, `${label} QC`);
  await scrollMainTop(page);
  await assertLayout(page, '[data-testid="v2-workbench"]', `${label} QC 三方案`);
  await shot(page, 'L2_exception_qc_plans_1440x900.png');
  rep.exceptions.RM_QC_REJECT = { request: qc.reqBody, pre_replan_blocked: qc.json.data.pre_replan_blocked, inventory_effect: qc.json.data.inventory_effect, recommended_plan: qc.json.data.recommended_plan };

  // 3 级：逐个指标 ? 悬停字典提示
  const dictByCode = Object.fromEntries((ctx.dictionary || []).map((d) => [d.term_code, d]));
  const tipCodes = ['otif_rate', 'inventory_dos_days', 'changeover_standard', 'usable_available_qty', 'net_requirement_qty'];
  const tipReport = {};
  let tipShotTaken = false;
  for (const code of tipCodes) {
    const trigger = page.locator(`[data-testid="v2-dict-tip-trigger-${code}"]`).first();
    assert((await trigger.count()) > 0, `${label}: 指标 ${code} 存在字典悬停入口 ?`);
    await trigger.scrollIntoViewIfNeeded();
    await trigger.hover();
    await page.waitForSelector('[data-testid="v2-dict-tip"]', { state: 'visible', timeout: 8000 });
    const tipText = await page.locator('[data-testid="v2-dict-tip"]').innerText();
    const term = dictByCode[code];
    if (term) {
      assert(tipText.includes(term.display_name_zh), `${label}: 指标 ${code} 悬停提示显示字典中文名`);
      assert(tipText.includes(String(term.plain_explanation_zh).slice(0, 12)), `${label}: 指标 ${code} 悬停提示读取 cfg_business_dictionary 白话说明`);
      assert(tipText.includes('字典版本 v'), `${label}: 指标 ${code} 悬停提示显示字典版本号`);
      tipReport[code] = { source: 'cfg_business_dictionary', display_name_zh: term.display_name_zh, version_no: term.version_no };
    } else {
      // 冻结黄金字典 6 条未包含 changeover_standard：记录真实配置缺口，验证界面优雅降级不报错、不空白
      assert(tipText.includes('业务数据字典') && tipText.includes('配置中心业务数据字典维护'), `${label}: 指标 ${code} 未配置字典术语时显示通用字典口径兜底`);
      tipReport[code] = { source: 'fallback', note: '冻结黄金字典 6 条中无 changeover_standard 术语，悬停显示通用字典说明（不崩溃）' };
    }
    if (!tipShotTaken) {
      await shot(page, 'L3_dict_tooltip_1440x900.png');
      tipShotTaken = true;
    }
    await page.mouse.move(4, 4);
    await page.waitForTimeout(120);
  }
  rep.tooltips = tipReport;
  if (Object.values(tipReport).some((x) => x.source === 'fallback')) {
    summary.observations.push('主屏“换型”悬停 termCode=changeover_standard 不在冻结黄金字典 6 条中，界面按通用字典口径兜底显示且不崩溃；建议在配置中心后续补该术语（不改冻结黄金真值）。');
  }

  // 3 级：一句话录入异常（示例快捷填入 + 手填 + mock LLM 解析 + 人工确认喂给确定性引擎重排）
  const aiMockDraft = {
    event_type: 'RUSH_ORDER', line_code: null, item_code: 'FG-MTS-01', batch_no: null,
    order_no: 'SO-2611', affected_qty: 120, due_date: dueRush,
    customer_code: 'CUST-KA-01', customer_tier: 'KA', priority_level: 1,
    outage_start_time: null, outage_end_time: null, raw_description: '大客户急插 120 箱，1月6日交货',
  };
  let aiParseReq = null;
  await page.route('**/api/v1/v2/ai/parse-exception', async (route) => {
    aiParseReq = route.request().postDataJSON();
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        code: 'OK',
        data: {
          degraded: false, reason: '', model: 'mock:deepseek-chat', reference_date: ctx.window.plan_start,
          draft: aiMockDraft, missing_fields: [], ready: true, persisted: false, requires_confirmation: true,
          requested_by: 'mock(admin)', constraint_note: 'mock',
        },
        message: 'ok',
      }),
    });
  });
  await page.locator('[data-testid="v2-open-ai-exception"]').click();
  await page.waitForSelector('[data-testid="v2-ai-exception-modal"]');
  assert((await page.locator('.v2-ai-example-chip').count()) === 3, `${label}: 一句话异常弹窗提供 3 个泛化示例`);
  const exTexts = await page.locator('.v2-ai-example-chip').allInnerTexts();
  assert(exTexts.every((t) => !/\d{4}-\d{2}-\d{2}|B-RM01-2606|CUST-KA-01/.test(t)), `${label}: AI 异常示例不含魔术日期/夹具批次号`);
  await page.locator('.v2-ai-example-chip').nth(0).click();
  assert((await page.inputValue('[data-testid="v2-ai-exception-text"]')) === exTexts[0], `${label}: 点击示例快捷填入输入框`);
  await page.locator('.v2-ai-example-chip').nth(2).click();
  await page.fill('[data-testid="v2-ai-exception-text"]', '大客户急插 120 箱 FG-MTS-01，1月6日交货，SO-2611');
  await page.locator('[data-testid="v2-ai-exception-parse"]').click();
  await page.waitForSelector('[data-testid="v2-ai-exception-draft"]', { timeout: 15000 });
  assert(aiParseReq?.tenant_id === scope.tenant_id && aiParseReq?.factory_code === scope.factory_code && aiParseReq?.reference_date === ctx.window.plan_start && aiParseReq?.text.includes('大客户急插 120 箱'), `${label}: 一句话解析请求参数（租户/工厂/参考日/口语）正确`);
  assert((await page.inputValue('[data-testid="v2-ai-field-item_code"]')) === 'FG-MTS-01' && (await page.inputValue('[data-testid="v2-ai-field-affected_qty"]')) === '120' && (await page.inputValue('[data-testid="v2-ai-field-due_date"]')) === dueRush && (await page.inputValue('[data-testid="v2-ai-field-order_no"]')) === 'SO-2611' && (await page.inputValue('[data-testid="v2-ai-field-customer_code"]')) === 'CUST-KA-01', `${label}: 解析草案逐项回填输入框`);
  await assertModalInViewport(page, 'v2-ai-exception-modal', `${label} AI 异常弹窗`);
  await shot(page, 'L3_ai_exception_draft_1440x900.png');
  const aiConfirm = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-ai-exception-confirm"]').click(), 90000);
  assert(aiConfirm.status === 200 && aiConfirm.json?.code === 'OK', `${label}: AI 草案人工确认后确定性引擎排程 200 OK`);
  assert(aiConfirm.reqBody.source_channel === 'AI_CONFIRMED' && aiConfirm.reqBody.event_type === 'RUSH_ORDER' && aiConfirm.reqBody.item_code === 'FG-MTS-01' && Number(aiConfirm.reqBody.affected_qty) === 120 && aiConfirm.reqBody.due_date === dueRush && aiConfirm.reqBody.order_no === 'SO-2611' && aiConfirm.reqBody.customer_code === 'CUST-KA-01', `${label}: 确认请求携带人工确认后的结构化异常字段`);
  assert(!('otif_rate' in aiConfirm.reqBody) && !('kpis' in aiConfirm.reqBody) && !('plans' in aiConfirm.reqBody), `${label}: 确认请求不携带 LLM KPI/排程字段`);
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 40000 });
  await waitToastsGone(page);
  assertPlansResponse(aiConfirm.json.data, `${label} AI_CONFIRMED`, 'RUSH_ORDER');
  await verifyPlansAndBriefUI(page, aiConfirm.json.data, `${label} AI_CONFIRMED`);
  await page.unroute('**/api/v1/v2/ai/parse-exception');
  rep.ai_exception = { parse_request: aiParseReq, confirm_request: aiConfirm.reqBody, recommended_plan: aiConfirm.json.data.recommended_plan };
  await scrollMainTop(page);

  // 3 级：配置中心全量走查
  await Promise.all([
    page.waitForURL('**/v2/config'),
    page.locator('[data-testid="v2-config-link"]').click(),
  ]);
  await page.waitForSelector('[data-testid="v2-section-rules"]', { timeout: 20000 });
  await page.waitForTimeout(600);
  await assertNoForbiddenWords(page, '[data-testid="v2-config-center"]', `${label} 配置中心`);
  await scrollMainTop(page);
  await assertLayout(page, '[data-testid="v2-config-center"]', `${label} 配置中心初始`);
  await shot(page, 'L1_config_normal_1440x900.png');

  // 2 级：导航锚点点击
  for (const [anchor, section] of [['#v2-config-control-plane', 'v2-section-control-plane'], ['#v2-config-dictionary', 'v2-section-dictionary'], ['#v2-config-rules', 'v2-section-rules']]) {
    await page.locator(`.v2-config-nav-item[href="${anchor}"]`).click();
    await page.waitForFunction((h) => window.location.hash === h, anchor);
    assert(await page.locator(`[data-testid="${section}"]`).isVisible(), `${label}: 配置中心导航 ${anchor} 对应区块可见`);
  }
  await scrollMainTop(page);

  const apiVersions = (await api(base, `/api/v1/v2/control-plane/versions?tenant_id=${encodeURIComponent(scope.tenant_id)}`, { token })).json.data;
  const apiTerms = (await api(base, `/api/v1/v2/dictionary/terms?tenant_id=${encodeURIComponent(scope.tenant_id)}`, { token })).json.data;
  const apiRulesInit = (await api(base, `/api/v1/v2/experience-rules?tenant_id=${encodeURIComponent(scope.tenant_id)}`, { token })).json.data;
  assert(Array.isArray(apiVersions) && apiVersions.length >= 4, `${label}: 控制面 4 个域均有版本记录`);
  const cpText = await page.locator('[data-testid="v2-section-control-plane"]').innerText();
  for (const dom of ['LINES', 'SHIFTS_CALENDAR', 'CONSTRAINTS_5M1E', 'PLANNING_MODE']) {
    assert(apiVersions.some((v) => v.config_domain === dom && v.status === 'ACTIVE'), `${label}: 控制面 ${dom} 存在 ACTIVE 版本`);
  }
  assert(cpText.includes('产线配置') && cpText.includes('班次日历') && cpText.includes('5M1E 约束') && cpText.includes('计划模式'), `${label}: 控制面 4 个域卡片全部渲染`);
  assert(cpText.includes('LN-01') && cpText.includes('LN-02') && cpText.includes('LN-03'), `${label}: 产线配置卡片展示动态产线列表`);
  const cpRows = page.locator('[data-testid="v2-section-control-plane"] tbody tr');
  assert((await cpRows.count()) === apiVersions.length, `${label}: 控制面版本表行数与后端一致 (${apiVersions.length})`);
  assert(!/undefined|NaN/.test(cpText), `${label}: 控制面文案无 undefined/NaN`);

  // 字典全行核验 + 每行“编辑公式”弹窗打开/关闭
  const dictRows = page.locator('[data-testid="v2-section-dictionary"] tbody tr');
  assert((await dictRows.count()) === apiTerms.length, `${label}: 字典表行数与后端一致 (${apiTerms.length})`);
  for (let i = 0; i < await dictRows.count(); i += 1) {
    const row = dictRows.nth(i);
    const rowText = await row.innerText();
    assert(rowText.trim().length > 0 && !/undefined|NaN/.test(rowText), `${label}: 字典行 ${i} 文案完整无 undefined/NaN`);
    await row.locator('button').click();
    await page.waitForSelector('[data-testid="v2-dict-modal"]');
    const modalLabel = await page.locator('[data-testid="v2-dict-modal"]').getAttribute('aria-label');
    assert(!!modalLabel && modalLabel.includes('编辑业务数据字典'), `${label}: 字典行 ${i} 打开编辑公式弹窗`);
    const eff = await page.inputValue('[data-testid="v2-dict-effective-from"]');
    const name = await page.inputValue('[data-testid="v2-dict-name"]');
    assert(/^\d{4}-\d{2}-\d{2}$/.test(eff) && name.trim().length > 0, `${label}: 字典行 ${i} 模板回填名称与动态生效日期`);
    await assertModalInViewport(page, 'v2-dict-modal', `${label} 字典行 ${i} 弹窗`);
    await closeModal(page, 'v2-dict-modal');
  }
  const dictTableText = await page.locator('[data-testid="v2-section-dictionary"]').innerText();
  assert(dictTableText.includes('otif_rate') && dictTableText.includes('订单满足率') && dictTableText.includes('profit_amount_nullable'), `${label}: 字典表展示核心术语与公式`);

  // 3 级：编辑公式 -> 试算 30 天历史影响 -> 未勾选禁用确认生效 -> 勾选后保存并生效
  const otifRow = page.locator('[data-testid="v2-section-dictionary"] tbody tr').filter({ hasText: 'otif_rate' }).filter({ hasText: 'ACTIVE' }).first();
  assert((await otifRow.count()) === 1, `${label}: 找到 otif_rate ACTIVE 行`);
  await otifRow.locator('button').click();
  await page.waitForSelector('[data-testid="v2-dict-modal"]');
  await page.fill('[data-testid="v2-dict-formula"]', '');
  await page.locator('[data-testid="v2-dict-preview-btn"]').click();
  await page.waitForSelector('[data-testid="v2-dict-modal"] .v2-form-error', { timeout: 8000 });
  assert((await page.locator('[data-testid="v2-dict-modal"] .v2-form-error').innerText()).includes('公式不能为空'), `${label}: 空公式试算被拦截并提示“公式不能为空”`);
  assert((await page.locator('[data-testid="v2-dict-preview"]').count()) === 0, `${label}: 空公式不产生试算结果`);
  const candidateFormula = 'AVG_over_item(SUM(on_time_qty) / SUM(shipped_qty))';
  await page.fill('[data-testid="v2-dict-formula"]', candidateFormula);
  const preview = await waitGet(page, '/api/v1/v2/dictionary/terms/otif_rate/preview', () => page.locator('[data-testid="v2-dict-preview-btn"]').click());
  assert(preview.status === 200 && preview.json?.code === 'OK', `${label}: 30 天历史影响试算接口 200 OK`);
  const previewUrl = new URL(preview.resp.url());
  assert(previewUrl.searchParams.get('tenant_id') === scope.tenant_id && previewUrl.searchParams.get('candidate_formula_expression') === candidateFormula && previewUrl.searchParams.get('days') === '30' && previewUrl.searchParams.get('date_to') === ctx.window.snapshot_date, `${label}: 试算请求携带租户/候选公式/30天/动态快照日`);
  const pd = preview.json.data;
  assert(pd.old_value != null && pd.new_value != null && pd.delta != null && Math.abs(Number(pd.new_value) - Number(pd.old_value) - Number(pd.delta)) < 1e-6, `${label}: 试算返回 old/new/delta 数值自洽`);
  if (apiTerms.find((t) => t.term_code === 'otif_rate' && t.status === 'ACTIVE' && t.version_no === 1)) {
    assert(Number(pd.old_value) === 0.9 && Number(pd.new_value) === 0.875 && Math.abs(Number(pd.delta) + 0.025) < 1e-9, `${label}: GS-07 试算 0.9→0.875（delta -0.025）`);
  }
  await page.waitForSelector('[data-testid="v2-dict-preview"]', { timeout: 8000 });
  const previewText = await page.locator('[data-testid="v2-dict-preview"]').innerText();
  assert(previewText.includes(fmtNum(pd.old_value, 4)) && previewText.includes(fmtNum(pd.new_value, 4)) && previewText.includes(`${fmtNum(pd.delta, 4)} / ${fmtNum(pd.delta_pp, 2)} pp`), `${label}: 试算弹窗展示数值与接口返回一致`);
  assert(await page.locator('[data-testid="v2-dict-activate-btn"]').isDisabled(), `${label}: 未勾选确认时“确认生效”按钮禁用`);
  await assertModalInViewport(page, 'v2-dict-modal', `${label} 字典试算弹窗`);
  await shot(page, 'L3_config_dict_preview_1440x900.png');
  await page.locator('[data-testid="v2-dict-confirm-check"]').check();
  assert(!(await page.locator('[data-testid="v2-dict-activate-btn"]').isDisabled()), `${label}: 勾选确认后“确认生效”按钮启用`);
  const draftWait = page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/dictionary/terms/otif_rate/drafts', { timeout: 30000 });
  const activateWait = page.waitForResponse((r) => r.request().method() === 'POST' && /\/api\/v1\/v2\/dictionary\/terms\/otif_rate\/versions\/\d+\/activate$/.test(pathOf(r.url())), { timeout: 30000 });
  await page.locator('[data-testid="v2-dict-activate-btn"]').click();
  const draftResp = await draftWait;
  const draftReq = draftResp.request().postDataJSON();
  const draftJson = await draftResp.json();
  const actResp = await activateWait;
  const actJson = await actResp.json();
  assert(draftResp.status() === 200 && draftJson?.code === 'OK', `${label}: 字典草稿保存接口 200 OK`);
  assert(draftReq.tenant_id === scope.tenant_id && draftReq.formula_expression === candidateFormula && draftReq.effective_from === ctx.window.plan_start && draftReq.date_to === ctx.window.snapshot_date && draftReq.days === 30, `${label}: 字典草稿请求携带新公式/动态生效日/动态快照日`);
  const newVer = draftJson.data.draft.version_no;
  assert(actResp.status() === 200 && actJson?.code === 'OK' && actJson.data.status === 'ACTIVE' && actJson.data.version_no === newVer, `${label}: 字典新版本 ${newVer} 确认生效成功`);
  await page.waitForSelector('[data-testid="v2-dict-modal"]', { state: 'detached', timeout: 15000 });
  await page.waitForFunction((v) => document.querySelector('[data-testid="v2-section-dictionary"]')?.innerText.includes(`v${v}`), newVer, { timeout: 15000 });
  const otifAfter = (await api(base, `/api/v1/v2/dictionary/terms/otif_rate?tenant_id=${encodeURIComponent(scope.tenant_id)}`, { token })).json.data;
  assert((otifAfter.version_no === newVer && otifAfter.status === 'ACTIVE') || (Array.isArray(otifAfter) && otifAfter.some((x) => x.version_no === newVer && x.status === 'ACTIVE')), `${label}: 字典生效状态流转到 v${newVer} ACTIVE（接口回读）`);
  await waitToastsGone(page);
  await page.locator('[data-testid="v2-section-dictionary"]').scrollIntoViewIfNeeded();
  await shot(page, 'L3_config_dict_activated_1440x900.png');
  rep.config.dictionary = { term_code: 'otif_rate', preview: { old_value: pd.old_value, new_value: pd.new_value, delta: pd.delta, delta_pp: pd.delta_pp, window_start: pd.window_start, window_end: pd.window_end }, new_active_version: newVer, request: draftReq };

  // 3 级：控制面新建版本弹窗（非法 JSON -> 合法草稿 -> 状态流转 ACTIVE）
  const activePm = apiVersions.find((v) => v.config_domain === 'PLANNING_MODE' && v.status === 'ACTIVE');
  assert(!!activePm, `${label}: 找到当前 ACTIVE 的 PLANNING_MODE 版本`);
  await scrollMainTop(page);
  await page.locator('[data-testid="v2-cp-new-version"]').click();
  await page.waitForSelector('[data-testid="v2-cp-modal"]');
  await page.fill('[data-testid="v2-cp-payload"]', '{bad json');
  await page.locator('[data-testid="v2-cp-save-draft"]').click();
  await page.waitForSelector('[data-testid="v2-cp-modal"] .v2-form-error', { timeout: 8000 });
  assert((await page.locator('[data-testid="v2-cp-modal"] .v2-form-error').innerText()).includes('payload JSON 非法'), `${label}: 控制面非法 JSON 被拦截并提示`);
  const validPayload = JSON.stringify(activePm.payload_json, null, 2);
  await page.fill('[data-testid="v2-cp-payload"]', validPayload);
  const cpSaved = await waitPost(page, '/api/v1/v2/control-plane/versions', () => page.locator('[data-testid="v2-cp-save-draft"]').click());
  assert(cpSaved.status === 200 && cpSaved.json?.code === 'OK', `${label}: 控制面草稿版本保存 200 OK`);
  assert(cpSaved.reqBody.tenant_id === scope.tenant_id && cpSaved.reqBody.config_domain === 'PLANNING_MODE' && cpSaved.reqBody.status === 'DRAFT' && JSON.stringify(cpSaved.reqBody.payload_json) === JSON.stringify(activePm.payload_json), `${label}: 控制面草稿请求参数与弹窗一致`);
  await page.waitForSelector('[data-testid="v2-cp-modal"]', { state: 'detached', timeout: 15000 });
  const newCpVer = cpSaved.json.data.version_no;
  assert(cpSaved.json.data.status === 'DRAFT' && cpSaved.json.data.effective_from === ctx.window.plan_start, `${label}: 控制面新版本 v${newCpVer} 保存为 DRAFT 且生效日动态`);
  const cpActBtn = page.locator(`[data-testid="v2-cp-activate-PLANNING_MODE-${newCpVer}"]`);
  await cpActBtn.scrollIntoViewIfNeeded();
  const cpAct = await waitPost(page, `/api/v1/v2/control-plane/versions/PLANNING_MODE/${newCpVer}/activate`, () => cpActBtn.click());
  assert(cpAct.status === 200 && cpAct.json?.code === 'OK' && cpAct.json.data.status === 'ACTIVE', `${label}: 控制面新版本 v${newCpVer} 一键确认生效 ACTIVE`);
  await page.waitForFunction((v) => {
    const row = document.querySelector(`[data-testid="v2-cp-activate-PLANNING_MODE-${v}"]`);
    return !row && document.querySelector('[data-testid="v2-section-control-plane"]')?.innerText.includes(`v${v}`);
  }, newCpVer, { timeout: 15000 });
  const versionsAfter = (await api(base, `/api/v1/v2/control-plane/versions?tenant_id=${encodeURIComponent(scope.tenant_id)}`, { token })).json.data;
  assert(versionsAfter.some((v) => v.config_domain === 'PLANNING_MODE' && v.version_no === newCpVer && v.status === 'ACTIVE'), `${label}: 控制面生效版本回读为 v${newCpVer} ACTIVE`);
  await waitToastsGone(page);
  rep.config.control_plane = { new_version: newCpVer, payload_unchanged: true };

  // 2/3 级：AI 经验规则卡片全量核验 + 空提交拦截 + 一句话沉淀经验（mock LLM -> 默认 SOFT/DRAFT -> 冲突预检 -> 确认生效）
  await page.locator('[data-testid="v2-section-rules"]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(200);
  const rulesTextInitial = await page.locator('[data-testid="v2-section-rules"]').innerText();
  assert(rulesTextInitial.includes('默认 SOFT') && rulesTextInitial.includes('人工显式升格才为 HARD'), `${label}: 规则区展示默认 SOFT 红线说明`);
  const ruleCardsInit = page.locator('.v2-rule-card');
  assert((await ruleCardsInit.count()) === apiRulesInit.length, `${label}: 规则卡片数与后端一致 (${apiRulesInit.length})`);
  const softDefault = apiRulesInit.find((r) => r.constraint_strength === 'SOFT' && r.status === 'ACTIVE');
  const hardSpecial = apiRulesInit.find((r) => r.constraint_strength === 'HARD');
  assert(!!softDefault && !!hardSpecial, `${label}: 规则库包含默认 SOFT 生效规则与 HARD 特例`);
  const hardCardText = await page.locator(`[data-testid="v2-rule-${hardSpecial.rule_code}"]`).innerText();
  assert(hardCardText.includes('HARD') && hardCardText.includes('人工显式升格 HARD 特例'), `${label}: HARD 规则卡片标注“人工显式升格 HARD 特例”`);
  const softCardText = await page.locator(`[data-testid="v2-rule-${softDefault.rule_code}"]`).innerText();
  assert(softCardText.includes('SOFT') && softCardText.includes('ACTIVE') && softCardText.includes('PASSED'), `${label}: 默认 SOFT 规则卡片展示 SOFT/ACTIVE/PASSED`);

  await page.locator('[data-testid="v2-open-ai-rule"]').click();
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"]');
  await page.locator('[data-testid="v2-ai-rule-compile"]').click();
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"] .v2-form-error', { timeout: 8000 });
  assert((await page.locator('[data-testid="v2-ai-rule-modal"] .v2-form-error').innerText()).includes('请先用一句话描述业务经验'), `${label}: 空经验文本提交被拦截`);
  await closeModal(page, 'v2-ai-rule-modal');

  let ruleCompileReq = null;
  await page.route('**/api/v1/v2/ai/compile-rule', async (route) => {
    ruleCompileReq = route.request().postDataJSON();
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        code: 'OK',
        data: {
          degraded: false, reason: '', model: 'mock:deepseek-chat',
          draft: {
            rule_code: '', title_zh: '同品类优先连产', raw_nl_text: '同品类尽量连着做，少换型',
            constraint_strength: 'SOFT', priority_weight: 40,
            scope_json: { factory_code: scope.factory_code },
            compiled_dsl_json: { type: 'PREFER_CONSECUTIVE_SAME_CATEGORY', group_by: 'category_code', soft_penalty_weight: 40, allow_violation: true },
            status: 'DRAFT', conflict_check_status: 'PASSED', conflict_detail_json: { conflicts: [], result: 'PASSED' },
          },
          conflict_check: { status: 'PASSED', detail: { conflicts: [], result: 'PASSED' } },
          guardrail_notes: [], persisted: false, requires_confirmation: true, status: 'DRAFT',
          requested_by: 'mock(admin)', message: '已生成默认 SOFT 草案，需人工确认',
        },
        message: 'ok',
      }),
    });
  });
  const ruleCode = `EXP-AUDIT-${Date.now().toString(36).toUpperCase().slice(-6)}`;
  await page.locator('[data-testid="v2-open-ai-rule"]').click();
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"]');
  await page.fill('[data-testid="v2-ai-rule-text"]', '同品类尽量连着做，少换型');
  await page.locator('[data-testid="v2-ai-rule-compile"]').click();
  await page.waitForSelector('[data-testid="v2-ai-rule-draft"]', { timeout: 15000 });
  assert(ruleCompileReq?.tenant_id === scope.tenant_id && ruleCompileReq?.factory_code === scope.factory_code && ruleCompileReq?.raw_nl_text === '同品类尽量连着做，少换型', `${label}: 一句话经验编译请求参数正确`);
  const ruleDraftText = await page.locator('[data-testid="v2-ai-rule-draft"]').innerText();
  assert(ruleDraftText.includes('SOFT') && ruleDraftText.includes('40') && ruleDraftText.includes('PASSED'), `${label}: 编译草案展示 SOFT/优先级 40/冲突预检 PASSED`);
  assert(await page.locator('[data-testid="v2-ai-rule-save"]').isDisabled(), `${label}: 规则编码为空时“确认保存为草稿”按钮禁用（不跳过人工确认）`);
  await assertModalInViewport(page, 'v2-ai-rule-modal', `${label} 一句话经验弹窗`);
  await shot(page, 'L3_config_ai_rule_draft_1440x900.png');
  await page.fill('[data-testid="v2-ai-rule-code"]', ruleCode);
  const ruleSaved = await waitPost(page, '/api/v1/v2/experience-rules', () => page.locator('[data-testid="v2-ai-rule-save"]').click());
  assert(ruleSaved.status === 200 && ruleSaved.json?.code === 'OK', `${label}: 规则草案保存接口 200 OK`);
  assert(ruleSaved.reqBody.rule_code === ruleCode && ruleSaved.reqBody.constraint_strength === 'SOFT' && ruleSaved.reqBody.explicit_hard_escalation === false && ruleSaved.reqBody.priority_weight === 40 && ruleSaved.reqBody.factory_code === scope.factory_code && ruleSaved.reqBody.compiled_dsl_json.type === 'PREFER_CONSECUTIVE_SAME_CATEGORY', `${label}: 规则保存请求强制默认 SOFT、显式升格=false、权重/范围正确`);
  assert(ruleSaved.json.data.status === 'DRAFT' && ruleSaved.json.data.constraint_strength === 'SOFT' && ruleSaved.json.data.conflict_check_status === 'PASSED', `${label}: AI 规则落库为 SOFT/DRAFT/PASSED（不自动生效）`);
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"]', { state: 'detached', timeout: 15000 });
  await page.waitForSelector(`[data-testid="v2-rule-${ruleCode}"]`, { timeout: 15000 });
  await page.unroute('**/api/v1/v2/ai/compile-rule');
  const savedCardText = await page.locator(`[data-testid="v2-rule-${ruleCode}"]`).innerText();
  assert(savedCardText.includes('SOFT') && savedCardText.includes('DRAFT') && savedCardText.includes('40') && savedCardText.includes('PASSED'), `${label}: 新规则卡片展示 SOFT/DRAFT/40/PASSED`);
  await waitToastsGone(page);
  await page.locator(`[data-testid="v2-rule-${ruleCode}"]`).scrollIntoViewIfNeeded();
  await shot(page, 'L3_config_rule_saved_draft_1440x900.png');

  // 逐张规则卡点击“冲突预检”
  const rulesNow = (await api(base, `/api/v1/v2/experience-rules?tenant_id=${encodeURIComponent(scope.tenant_id)}`, { token })).json.data;
  for (const r of rulesNow) {
    const btn = page.locator(`[data-testid="v2-rule-conflict-${encodeURIComponent(r.rule_code)}"]`);
    await btn.scrollIntoViewIfNeeded();
    const cc = await waitPost(page, `/api/v1/v2/experience-rules/${encodeURIComponent(r.rule_code)}/conflict-check`, () => btn.click(), 30000);
    assert(cc.status === 200 && cc.json?.code === 'OK' && cc.json.data.status === 'PASSED', `${label}: 规则 ${r.rule_code} 冲突预检 200/PASSED`);
    await page.waitForTimeout(350);
  }
  // 新 SOFT 规则一键确认生效
  const actRuleBtn = page.locator(`[data-testid="v2-rule-activate-${ruleCode}"]`);
  await actRuleBtn.scrollIntoViewIfNeeded();
  const ruleAct = await waitPost(page, `/api/v1/v2/experience-rules/${ruleCode}/activate`, () => actRuleBtn.click(), 30000);
  assert(ruleAct.status === 200 && ruleAct.json?.code === 'OK' && ruleAct.json.data.status === 'ACTIVE', `${label}: 新 SOFT 规则一键确认生效 ACTIVE`);
  await page.waitForFunction((code) => document.querySelector(`[data-testid="v2-rule-${code}"]`)?.innerText.includes('ACTIVE'), ruleCode, { timeout: 15000 });
  // HARD 特例一键确认生效
  const hardActBtn = page.locator(`[data-testid="v2-rule-activate-${hardSpecial.rule_code}"]`);
  if (await hardActBtn.count()) {
    await hardActBtn.scrollIntoViewIfNeeded();
    const hardAct = await waitPost(page, `/api/v1/v2/experience-rules/${encodeURIComponent(hardSpecial.rule_code)}/activate`, () => hardActBtn.click(), 30000);
    assert(hardAct.status === 200 && hardAct.json?.code === 'OK' && hardAct.json.data.status === 'ACTIVE', `${label}: HARD 特例 ${hardSpecial.rule_code} 一键确认生效 ACTIVE`);
  }
  const rulesAfter = (await api(base, `/api/v1/v2/experience-rules?tenant_id=${encodeURIComponent(scope.tenant_id)}`, { token })).json.data;
  assert(rulesAfter.find((r) => r.rule_code === ruleCode)?.status === 'ACTIVE' && rulesAfter.find((r) => r.rule_code === ruleCode)?.constraint_strength === 'SOFT', `${label}: 新规则回读为 SOFT/ACTIVE`);
  assert(rulesAfter.find((r) => r.rule_code === hardSpecial.rule_code)?.status === 'ACTIVE' && rulesAfter.find((r) => r.rule_code === hardSpecial.rule_code)?.constraint_strength === 'HARD', `${label}: HARD 特例回读为 HARD/ACTIVE`);
  await waitToastsGone(page);
  await page.locator('[data-testid="v2-section-rules"]').scrollIntoViewIfNeeded();
  await shot(page, 'L3_config_rules_activated_1440x900.png');
  rep.config.rules = { initial_rules: apiRulesInit.map((r) => ({ rule_code: r.rule_code, constraint_strength: r.constraint_strength, status: r.status, conflict_check_status: r.conflict_check_status })), ai_compile_request: ruleCompileReq, save_request: ruleSaved.reqBody, new_rule_code: ruleCode, conflict_checked_codes: rulesNow.map((r) => r.rule_code), hard_special: hardSpecial.rule_code };

  // 返回执行台链接
  await scrollMainTop(page);
  await Promise.all([
    page.waitForURL((u) => pathOf(u.toString()) === '/v2'),
    page.locator('[data-testid="v2-back-workbench"]').click(),
  ]);
  await page.waitForSelector('[data-testid="v2-open-ai-exception"]', { timeout: 15000 });
  assert(pathOf(page.url()) === '/v2', `${label}: 配置中心走查完成后返回执行台`);
  await assertNetworkClean(network, label);
  await bctx.close();
}

async function runDisconnectedState() {
  const state = (summary.states.disconnected = { state: 'disconnected', base: bases.disconnected });
  const results = {};
  for (const [w, h, vp] of [[1440, 900, '1440x900'], [1280, 800, '1280x800']]) {
    const label = `disconnected-${vp}`;
    const { bctx, page, network, token } = await newPage(bases.disconnected, label, w, h, { expectedStatuses: [503], expectNoHttpErrors: false });
    await page.goto(`${bases.disconnected}/v2`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.v2-state-card.is-error', { timeout: 15000 });
    const errText = await page.locator('.v2-state-card.is-error').innerText();
    assert(errText.includes('可用账套与工厂加载失败'), `${label}: 断数仓显示受控错误卡片而非裸 500/空数据`);
    assert(errText.includes('数仓服务暂不可用') && errText.includes('不会回退本地模拟数据或历史种子'), `${label}: 断数仓给出白话 503 提示且声明不回退`);
    assert((await page.locator('[data-testid="v2-empty-scope"]').count()) === 0, `${label}: 断数库不伪装为空范围`);
    assert(!errText.includes('T_GD01') && !errText.includes('FAC01') && !errText.includes('方案 A'), `${label}: 断数库不展示任何黄金演示数据/方案`);
    const before = network.v2.length;
    await Promise.all([
      page.waitForResponse((r) => pathOf(r.url()) === '/api/v1/v2/planning/scopes', { timeout: 15000 }),
      page.locator('.v2-state-card.is-error button').click(),
    ]);
    await page.waitForSelector('.v2-state-card.is-error', { timeout: 15000 });
    await page.waitForTimeout(200);
    assert(network.v2.length > before && network.v2.some((x) => x.path === '/api/v1/v2/planning/scopes' && x.status === 503), `${label}: 点击“重试”真实再次请求 scopes 且仍为 503（按钮不死、无转圈）`);
    assert((await page.locator('.v2-state-card.is-error').count()) === 1, `${label}: 重试后仍显示受控错误态`);
    await page.waitForTimeout(200);
    await shot(page, `state2_disconnected_workbench_${vp}.png`);

    if (vp === '1440x900') {
      await page.goto(`${bases.disconnected}/v2/config`, { waitUntil: 'networkidle' });
      await page.waitForSelector('.v2-state-card.is-error', { timeout: 15000 });
      const cfgErr = await page.locator('.v2-state-card.is-error').innerText();
      assert(cfgErr.includes('数仓服务暂不可用') && cfgErr.includes('不会回退') && (cfgErr.includes('配置中心加载失败') || cfgErr.includes('可用账套与工厂加载失败')), `${label}: 断数仓配置中心显示同一受控 503 错误`);
      assert((await page.locator('[data-testid="v2-config-empty-scope"]').count()) === 0 && (await page.locator('[data-testid="v2-section-control-plane"]').count()) === 0, `${label}: 断数库配置中心不退回空 scope 也不渲染配置面板`);
      const beforeCfg = network.v2.length;
      await Promise.all([
        page.waitForResponse((r) => pathOf(r.url()) === '/api/v1/v2/planning/scopes', { timeout: 15000 }),
        page.locator('.v2-state-card.is-error button').click(),
      ]);
      await page.waitForSelector('.v2-state-card.is-error', { timeout: 15000 });
      assert(network.v2.length > beforeCfg, `${label}: 配置中心“重试”按钮触发真实请求`);
      await page.waitForTimeout(200);
      await shot(page, 'state2_disconnected_config_1440x900.png');
    }
    assert(network.v2.length > 0 && network.v2.every((x) => x.status === 503), `${label}: 断数仓态所有 v2 前端请求均为受控 503 (${network.v2.length} 次)`);
    const scopesProbe = await api(bases.disconnected, '/api/v1/v2/planning/scopes', { token });
    assert(scopesProbe.status === 503 && scopesProbe.json?.code === 'WAREHOUSE_UNAVAILABLE' && scopesProbe.json?.data === null && String(scopesProbe.json?.message).includes('不会回退'), `${label}: 后端 503 响应结构 WAREHOUSE_UNAVAILABLE/data=null/白话提示完整`);
    results[vp] = { v2_requests: network.v2.length, all_503: network.v2.every((x) => x.status === 503), expected_network_console_errors: summary.expected_network_console_errors.filter((e) => e.label === label).length };
    await bctx.close();
  }
  state.results = results;
}

async function runZeroDataState() {
  const state = (summary.states.zero = { state: 'zero_data', base: bases.zero });
  const label = 'zero-1440x900';
  const base = bases.zero;
  const { bctx, page, network, token } = await newPage(base, label, 1440, 900);
  const scopes = await api(base, '/api/v1/v2/planning/scopes', { token });
  assert(scopes.status === 200 && scopes.json?.data?.count === 0 && Array.isArray(scopes.json?.data?.scopes) && scopes.json.data.scopes.length === 0, `${label}: 0 行空库 scopes 返回 200 空数组（不硬填租户）`);
  for (const pathName of [
    `/api/v1/v2/planning/context?tenant_id=T_GD01&factory_code=FAC01`,
    `/api/v1/v2/control-plane/versions?tenant_id=T_GD01`,
    `/api/v1/v2/dictionary/terms?tenant_id=T_GD01`,
    `/api/v1/v2/experience-rules?tenant_id=T_GD01`,
  ]) {
    const r = await api(base, pathName, { token });
    assert(r.status === 200, `${label}: 0 行空库 ${pathName} 返回 200 受控空数据`);
    assert(!/Traceback|ZeroDivision|IndexError|KeyError|NoneType/.test(r.text), `${label}: 0 行空库 ${pathName} 无异常堆栈`);
  }
  const emptyCtx = (await api(base, `/api/v1/v2/planning/context?tenant_id=T_GD01&factory_code=FAC01`, { token })).json.data;
  assert(emptyCtx.data_available === false && emptyCtx.baseline_kpi === null && emptyCtx.items.length === 0 && emptyCtx.baseline_work_order_count === 0, `${label}: 0 行空库 context data_available=false、items/baseline 全空、KPI=null`);

  await page.goto(`${base}/v2`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="v2-empty-scope"]', { timeout: 15000 });
  const emptyText = await page.locator('[data-testid="v2-empty-scope"]').innerText();
  assert(emptyText.includes('当前没有可用的租户 / 工厂计划范围') && emptyText.includes('不会自动填充任何演示账套'), `${label}: 0 行空库工作台显示清晰空态引导，不硬填演示账套`);
  const bodyText = await page.locator('[data-testid="v2-workbench"]').innerText();
  assert(!bodyText.includes('T_GD01') && !bodyText.includes('FAC01') && !bodyText.includes('方案 A'), `${label}: 0 行空库页面不展示任何演示租户/工厂/方案数字`);
  await assertLayout(page, '[data-testid="v2-workbench"]', `${label} 空库工作台`);
  const beforeClick = network.v2.length;
  await Promise.all([
    page.waitForResponse((r) => pathOf(r.url()) === '/api/v1/v2/planning/scopes' && r.status() === 200, { timeout: 15000 }),
    page.locator('[data-testid="v2-empty-scope"] button').click(),
  ]);
  await page.waitForTimeout(250);
  assert(network.v2.length > beforeClick && (await page.locator('[data-testid="v2-empty-scope"]').count()) === 1, `${label}: 空态“重新检查”按钮真实重发 scopes 且保持空态（无死按钮）`);
  await shot(page, 'state3_zero_workbench_1440x900.png');

  await Promise.all([
    page.waitForURL('**/v2/config'),
    page.locator('[data-testid="v2-empty-scope"] a.v2-link-btn').click(),
  ]);
  await page.waitForSelector('[data-testid="v2-config-empty-scope"]', { timeout: 15000 });
  const emptyCfgText = await page.locator('[data-testid="v2-config-empty-scope"]').innerText();
  assert(emptyCfgText.includes('当前没有可用的租户 / 工厂配置范围') && emptyCfgText.includes('不会自动填充任何演示账套'), `${label}: 0 行空库配置中心显示清晰空态引导`);
  assert((await page.locator('[data-testid="v2-section-control-plane"]').count()) === 0 && (await page.locator('[data-testid="v2-section-dictionary"]').count()) === 0 && (await page.locator('[data-testid="v2-section-rules"]').count()) === 0, `${label}: 0 行空库配置中心不渲染空白面板/假数据`);
  const cfgTextAll = await page.locator('[data-testid="v2-config-center"]').innerText();
  assert(!cfgTextAll.includes('T_GD01') && !cfgTextAll.includes('FAC01') && !/undefined|NaN/.test(cfgTextAll), `${label}: 0 行空库配置中心无硬编码租户/NaN/undefined`);
  await Promise.all([
    page.waitForResponse((r) => pathOf(r.url()) === '/api/v1/v2/planning/scopes' && r.status() === 200, { timeout: 15000 }),
    page.locator('[data-testid="v2-config-empty-scope"] button').click(),
  ]);
  await page.waitForTimeout(200);
  assert((await page.locator('[data-testid="v2-config-empty-scope"]').count()) === 1, `${label}: 配置中心空态“重新检查”按钮真实可用`);
  await shot(page, 'state3_zero_config_1440x900.png');
  await Promise.all([
    page.waitForURL((u) => pathOf(u.toString()) === '/v2'),
    page.locator('[data-testid="v2-config-empty-scope"] a.v2-link-btn').click(),
  ]);
  await page.waitForSelector('[data-testid="v2-empty-scope"]', { timeout: 15000 });
  assert(pathOf(page.url()) === '/v2', `${label}: 0 行空库配置中心返回执行台链接可用`);
  await assertNetworkClean(network, label);
  await bctx.close();

  // 1280 空态截图
  const p2 = await newPage(base, 'zero-1280x800', 1280, 800);
  await p2.page.goto(`${base}/v2`, { waitUntil: 'networkidle' });
  await p2.page.waitForSelector('[data-testid="v2-empty-scope"]', { timeout: 15000 });
  await assertLayout(p2.page, '[data-testid="v2-workbench"]', 'zero-1280x800 工作台');
  await shot(p2.page, 'state3_zero_workbench_1280x800.png');
  await p2.page.goto(`${base}/v2/config`, { waitUntil: 'networkidle' });
  await p2.page.waitForSelector('[data-testid="v2-config-empty-scope"]', { timeout: 15000 });
  await assertLayout(p2.page, '[data-testid="v2-config-center"]', 'zero-1280x800 配置中心');
  await shot(p2.page, 'state3_zero_config_1280x800.png');
  await assertNetworkClean(p2.network, 'zero-1280x800');
  await p2.bctx.close();

  // 0 数据但 PG scopes 仍有范围时：context data_available=false 的界面显式空数据态守卫
  const p3 = await newPage(base, 'zero-context-nodata', 1440, 900);
  await p3.page.route('**/api/v1/v2/planning/scopes', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ code: 'OK', data: { scopes: [{ tenant_id: 'T_GD01', factory_code: 'FAC01', label: 'T_GD01 / FAC01' }], count: 1 }, message: '' }),
  }));
  await p3.page.goto(`${base}/v2`, { waitUntil: 'networkidle' });
  await p3.page.waitForSelector('[data-testid="v2-no-data-context"]', { timeout: 15000 });
  const nodataText = await p3.page.locator('[data-testid="v2-no-data-context"]').innerText();
  assert(nodataText.includes('暂无可排程事实数据') && nodataText.includes('基线工单'), `${label}: has-scope 但 0 事实时展示显式空数据提示`);
  assert((await p3.page.locator('[data-testid="v2-plan-card-A"]').count()) === 0 && (await p3.page.locator('[data-testid="v2-mode-switch"]').count()) === 0, `${label}: 0 事实时不渲染可编辑模式/假三方案`);
  await shot(p3.page, 'state3_zero_context_nodata_1440x900.png');
  await p3.bctx.close();
  state.results = { scopes_count: 0, empty_context_data_available: false, screenshots: ['state3_zero_workbench_1440x900.png', 'state3_zero_workbench_1280x800.png', 'state3_zero_config_1440x900.png', 'state3_zero_config_1280x800.png', 'state3_zero_context_nodata_1440x900.png'] };
}

async function runNoKeyState() {
  const state = (summary.states.nokey = { state: 'no_llm_key', base: bases.nokey });
  const label = 'nokey-1440x900';
  const base = bases.nokey;
  const { bctx, page, network, token } = await newPage(base, label, 1440, 900);
  const rulesBefore = (await api(base, `/api/v1/v2/experience-rules?tenant_id=T_GD01`, { token })).json.data;
  await page.goto(`${base}/v2`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="v2-open-ai-exception"]', { timeout: 20000 });
  await page.locator('[data-testid="v2-open-ai-exception"]').click();
  await page.waitForSelector('[data-testid="v2-ai-exception-modal"]');
  await page.fill('[data-testid="v2-ai-exception-text"]', '某产线明天停机半天');
  const parseWait = page.waitForResponse((r) => pathOf(r.url()) === '/api/v1/v2/ai/parse-exception', { timeout: 20000 });
  await page.locator('[data-testid="v2-ai-exception-parse"]').click();
  const parseResp = await parseWait;
  const parseJson = await parseResp.json();
  await page.waitForSelector('[data-testid="v2-ai-exception-degraded"]', { timeout: 15000 });
  const degText = await page.locator('[data-testid="v2-ai-exception-degraded"]').innerText();
  assert(parseResp.status() === 200 && parseJson?.data?.degraded === true && parseJson?.data?.draft === null, `${label}: 无 LLM Key 时异常解析 200 优雅降级（不 500 不编字段）`);
  assert(degText.includes('API Key') && degText.includes('手工异常入口'), `${label}: 无 Key 异常弹窗显示 API Key 降级提示与手工替代路径`);
  assert(!(await page.locator('.v2-ai-draft').count()), `${label}: 无 Key 时不展示任何伪造解析草案`);
  await assertModalInViewport(page, 'v2-ai-exception-modal', `${label} AI 异常降级弹窗`);
  await shot(page, 'state4_nokey_ai_exception_1440x900.png');
  await closeModal(page, 'v2-ai-exception-modal');

  await Promise.all([
    page.waitForURL('**/v2/config'),
    page.locator('[data-testid="v2-config-link"]').click(),
  ]);
  await page.waitForSelector('[data-testid="v2-section-rules"]', { timeout: 20000 });
  await page.locator('[data-testid="v2-open-ai-rule"]').scrollIntoViewIfNeeded();
  await page.locator('[data-testid="v2-open-ai-rule"]').click();
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"]');
  await page.fill('[data-testid="v2-ai-rule-text"]', '交期接近时，同品类产品尽量排在一起连续生产，减少换型');
  const compileWait = page.waitForResponse((r) => pathOf(r.url()) === '/api/v1/v2/ai/compile-rule', { timeout: 20000 });
  await page.locator('[data-testid="v2-ai-rule-compile"]').click();
  const compileResp = await compileWait;
  const compileJson = await compileResp.json();
  await page.waitForSelector('[data-testid="v2-ai-rule-degraded"]', { timeout: 15000 });
  const ruleDeg = await page.locator('[data-testid="v2-ai-rule-degraded"]').innerText();
  assert(compileResp.status() === 200 && compileJson?.data?.degraded === true && compileJson?.data?.draft === null, `${label}: 无 LLM Key 时经验规则编译 200 优雅降级`);
  assert(ruleDeg.includes('API Key') && ruleDeg.includes('不会自动生成'), `${label}: 无 Key 规则弹窗显示降级提示且不自动生成/保存规则`);
  await assertModalInViewport(page, 'v2-ai-rule-modal', `${label} AI 规则降级弹窗`);
  await shot(page, 'state4_nokey_ai_rule_1440x900.png');
  await closeModal(page, 'v2-ai-rule-modal');
  const rulesAfter = (await api(base, `/api/v1/v2/experience-rules?tenant_id=T_GD01`, { token })).json.data;
  assert(rulesAfter.length === rulesBefore.length, `${label}: 无 Key 降级不新增任何经验规则（${rulesBefore.length} 条不变）`);
  await assertNetworkClean(network, label);
  state.results = { parse_http: parseResp.status(), parse_degraded: parseJson?.data?.degraded, compile_http: compileResp.status(), compile_degraded: compileJson?.data?.degraded, rules_unchanged: rulesAfter.length === rulesBefore.length };
  await bctx.close();
}

async function runInvalidFormState() {
  const state = (summary.states.invalid = { state: 'invalid_empty_forms', base: bases.normal, api_negative: {} });
  const label = 'invalid-1440x900';
  const base = bases.normal;
  const { bctx, page, network, token } = await newPage(base, label, 1440, 900);
  await page.goto(`${base}/v2`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="v2-open-ai-exception"]', { timeout: 20000 });

  // HTML required 校验：清空必填项后点击提交，不发出 POST、不关闭弹窗
  await page.locator('[data-testid="v2-trigger-RUSH_ORDER"]').click();
  await page.waitForSelector('[data-testid="v2-exception-modal"]');
  await page.fill('[data-testid="v2-rush-qty"]', '0');
  await page.fill('[data-testid="v2-rush-order"]', '');
  let exceptionPosts = 0;
  const countPosts = (r) => { if (r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/planning/exception') exceptionPosts += 1; };
  page.on('request', countPosts);
  await page.locator('[data-testid="v2-exception-submit"]').click();
  await page.waitForTimeout(400);
  const invalidCount = await page.evaluate(() => document.querySelectorAll('[data-testid="v2-exception-modal"] :invalid').length);
  assert(invalidCount >= 1, `${label}: 手动异常表单空/越界必填项触发原生校验 (:invalid=${invalidCount})`);
  assert(exceptionPosts === 0 && (await page.locator('[data-testid="v2-exception-modal"]').count()) === 1, `${label}: 非法手动异常表单不发出 POST 且弹窗保持打开`);
  await shot(page, 'state5_invalid_manual_exception_1440x900.png');
  page.off('request', countPosts);
  await page.locator('[data-testid="v2-exception-modal"] button[type="button"].v2-btn-ghost').click();
  await page.waitForSelector('[data-testid="v2-exception-modal"]', { state: 'detached' });

  // AI 异常空/纯空格提交
  let parsePosts = 0;
  const countParse = (r) => { if (r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/ai/parse-exception') parsePosts += 1; };
  page.on('request', countParse);
  await page.locator('[data-testid="v2-open-ai-exception"]').click();
  await page.waitForSelector('[data-testid="v2-ai-exception-modal"]');
  await page.locator('[data-testid="v2-ai-exception-parse"]').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-ai-exception-modal"]')?.innerText.includes('请先用一句话描述异常'), null, { timeout: 5000 });
  await page.fill('[data-testid="v2-ai-exception-text"]', '   ');
  await page.locator('[data-testid="v2-ai-exception-parse"]').click();
  await page.waitForTimeout(250);
  assert(parsePosts === 0, `${label}: AI 异常空/纯空格输入不发出解析请求`);
  await shot(page, 'state5_invalid_ai_exception_1440x900.png');
  page.off('request', countParse);
  await closeModal(page, 'v2-ai-exception-modal');

  // 配置中心：空规则文本、非法控制面 JSON、空字典公式
  await page.goto(`${base}/v2/config`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="v2-section-rules"]', { timeout: 20000 });
  await page.locator('[data-testid="v2-open-ai-rule"]').scrollIntoViewIfNeeded();
  let compilePosts = 0;
  const countCompile = (r) => { if (r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/ai/compile-rule') compilePosts += 1; };
  page.on('request', countCompile);
  await page.locator('[data-testid="v2-open-ai-rule"]').click();
  await page.waitForSelector('[data-testid="v2-ai-rule-modal"]');
  await page.locator('[data-testid="v2-ai-rule-compile"]').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-ai-rule-modal"]')?.innerText.includes('请先用一句话描述业务经验'), null, { timeout: 5000 });
  assert(compilePosts === 0, `${label}: AI 规则空文本不发出编译请求`);
  await closeModal(page, 'v2-ai-rule-modal');
  page.off('request', countCompile);

  await scrollMainTop(page);
  await page.locator('[data-testid="v2-cp-new-version"]').click();
  await page.waitForSelector('[data-testid="v2-cp-modal"]');
  await page.fill('[data-testid="v2-cp-payload"]', 'not-json{');
  let cpPosts = 0;
  const countCp = (r) => { if (r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/control-plane/versions') cpPosts += 1; };
  page.on('request', countCp);
  await page.locator('[data-testid="v2-cp-save-draft"]').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-cp-modal"]')?.innerText.includes('payload JSON 非法'), null, { timeout: 5000 });
  assert(cpPosts === 0, `${label}: 控制面非法 JSON 不发出保存请求`);
  await closeModal(page, 'v2-cp-modal');
  page.off('request', countCp);

  const otifRow = page.locator('[data-testid="v2-section-dictionary"] tbody tr').filter({ hasText: 'otif_rate' }).filter({ hasText: 'ACTIVE' }).first();
  await otifRow.scrollIntoViewIfNeeded();
  await otifRow.locator('button').click();
  await page.waitForSelector('[data-testid="v2-dict-modal"]');
  await page.fill('[data-testid="v2-dict-formula"]', '   ');
  await page.locator('[data-testid="v2-dict-preview-btn"]').click();
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-dict-modal"]')?.innerText.includes('公式不能为空'), null, { timeout: 5000 });
  assert((await page.locator('[data-testid="v2-dict-preview"]').count()) === 0, `${label}: 字典空白公式不产生预览结果`);
  await shot(page, 'state5_invalid_dict_formula_1440x900.png');
  await closeModal(page, 'v2-dict-modal');
  await assertNetworkClean(network, label);
  await bctx.close();

  // 后端非法请求负面路径（受控 4xx，不 500/不吐堆栈）
  const negative = [
    ['planning/exception 缺必填字段', 'POST', '/api/v1/v2/planning/exception', { tenant_id: 'T_GD01', factory_code: 'FAC01', event_type: 'RUSH_ORDER', item_code: 'FG-MTS-01' }],
    ['dictionary/preview 缺候选公式', 'GET', '/api/v1/v2/dictionary/terms/otif_rate/preview?tenant_id=T_GD01', null],
    ['control-plane/versions 非法配置域', 'POST', '/api/v1/v2/control-plane/versions', { tenant_id: 'T_GD01', config_domain: 'UNKNOWN_DOMAIN', payload_json: {}, status: 'DRAFT' }],
    ['ai/compile-rule 空文本', 'POST', '/api/v1/v2/ai/compile-rule', { tenant_id: 'T_GD01', raw_nl_text: '   ' }],
  ];
  for (const [name, method, pathName, body] of negative) {
    const r = await api(base, pathName, { method, token, body });
    assert(r.status >= 400 && r.status < 500, `${label}: 非法请求 ${name} 返回受控 4xx（实际 ${r.status}）`);
    assert(!/Traceback|ZeroDivision|KeyError|TypeError/.test(r.text), `${label}: 非法请求 ${name} 不泄漏堆栈`);
    state.api_negative[name] = { status: r.status, code: r.json?.code ?? null, message: r.json?.message ?? (typeof r.json?.detail === 'string' ? r.json.detail : 'validation error') };
  }
}

let fatal = null;
try {
  if (process.env.V2_AUDIT_SKIP_NORMAL !== '1') {
    console.log('\n=== 1. normal 1280x800 snapshots ===');
    await runNormal1280Snapshots();
    console.log('\n=== 1b. multi-scope switch control ===');
    await verifyMultiScopeSwitchControl();
    console.log('\n=== 1c. normal 1440x900 full chain flow ===');
    await runNormalFullFlow();
  }
  console.log('\n=== 2. disconnected warehouse (503) ===');
  await runDisconnectedState();
  console.log('\n=== 3. zero-data warehouse + PG ===');
  await runZeroDataState();
  console.log('\n=== 4. no LLM key degradation ===');
  await runNoKeyState();
  console.log('\n=== 5. invalid / empty forms ===');
  await runInvalidFormState();

  assert(summary.page_errors.length === 0, `全流程 pageerror 数为 0 (实际 ${summary.page_errors.length}: ${JSON.stringify(summary.page_errors.slice(0, 3))})`);
  assert(summary.console_errors.length === 0, `全流程非预期 console error 数为 0 (实际 ${summary.console_errors.length}: ${JSON.stringify(summary.console_errors.slice(0, 3))})`);
} catch (err) {
  fatal = err;
  console.error('\n[AUDIT FAILED]', err?.stack || err);
} finally {
  await browser.close().catch(() => {});
  summary.finished_at = new Date().toISOString();
  summary.assertions = assertions;
  summary.passed = !fatal;
  summary.failure = fatal ? String(fatal.message || fatal) : null;
  fs.writeFileSync(path.join(outDir, 'full_audit_result.json'), JSON.stringify(summary, null, 2));
  console.log('\nFULL_CHAIN_AUDIT_RESULT=' + JSON.stringify({
    passed: summary.passed,
    assertions,
    checks: Object.keys(summary.checks).length,
    screenshots: summary.screenshots.length,
    console_errors: summary.console_errors.length,
    page_errors: summary.page_errors.length,
    expected_network_console_errors: summary.expected_network_console_errors.length,
    states: Object.keys(summary.states),
  }));
}
if (fatal) process.exit(1);
console.log('FULL_CHAIN_AUDIT_EXIT=0');
