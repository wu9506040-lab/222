/**
 * SCM 前端合一整合（v2 能力回归 v1 界面体系）实机验收 + VRT 截图。
 * 覆盖：导航/全局范围/无空白账套横幅；经营总览 KPI 与字典悬停；/aps 与 /mps（MTS/MTO、四阶段折叠、锁定快照、原样导出、保留甘特/负荷图）；
 *       /decisions（3 类异常、A/B/C 对比图与卡片、四段式简报、未配置成本单价不展示假 0 元、配置后真实成本、锁定快照、导出）；
 *       /config（版本化控制面+草稿/生效/回滚+成本单价；业务字典纯术语/公式 30 天回测+确认门控；规则预检/生效/停用）；
 *       /v2 与 /v2/config 自动重定向；1440×900 与 1280×800；零 console/page error；零横向溢出；零违禁词。
 *
 * 用法（frontend 目录）：node scripts/v2_unified_ui_audit.mjs
 */
import { chromium } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const base = process.env.V2_AUDIT_BASE || process.env.V2_AUDIT_NORMAL || 'http://127.0.0.1:8021';
const outDir = path.resolve(process.env.V2_AUDIT_OUT || '../docs/v2_ui_unification/screenshots');
fs.mkdirSync(outDir, { recursive: true });
const chromeCandidates = [
  process.env.V2_CHROME,
  'C:/Users/zw/AppData/Local/ms-playwright/chromium-1248/chrome-win64/chrome.exe',
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
].filter(Boolean);
const CHROME = chromeCandidates.find((p) => fs.existsSync(p));
const TENANT = 'T_GD01';
const FACTORY = 'FAC01';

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
  route_redirects: {},
  mode_switch: [],
  cost_rates: {},
  notes: [],
};
const assert = (cond, msg) => {
  if (!cond) throw new Error(`UI_UNIFICATION_ASSERT_FAIL: ${msg}`);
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

async function ctxApi() {
  const r = await api(`/api/v1/v2/planning/context?tenant_id=${TENANT}&factory_code=${FACTORY}`, { token });
  assert(r.status === 200 && r.json?.data, '读取 v2 规划上下文 200');
  return r.json.data;
}
async function stagesApi() {
  const r = await api(`/api/v1/v2/planning/stages?tenant_id=${TENANT}&factory_code=${FACTORY}`, { token });
  assert(r.status === 200 && r.json?.data, '读取 v2 四阶段数据 200');
  return r.json.data;
}
async function rulesApi() {
  const r = await api(`/api/v1/v2/experience-rules?tenant_id=${TENANT}`, { token });
  assert(r.status === 200 && Array.isArray(r.json?.data), '读取经验规则列表 200');
  return r.json.data;
}

const initCtx = await ctxApi();
const initialCostConfigured = initCtx?.baseline_financials?.cost_rates_configured === true;
summary.cost_rates.initial_cost_rates_configured = initialCostConfigured;
assert(initialCostConfigured === false, '审计起点：黄金数据未配置成本单价（cost_rates_configured=false）');
const baseKpi = initCtx.baseline_kpi;
const itemList = (initCtx.items || []).map((x) => x.item_code);
const rawList = (initCtx.raw_items || []).map((x) => x.item_code);
assert(itemList.length > 0 && rawList.length > 0 && (initCtx.lines || []).length > 0, '黄金上下文含 SKU/来料/产线真实主数据');

const browser = await chromium.launch({ headless: true, executablePath: CHROME || undefined, args: ['--disable-gpu', '--disable-dev-shm-usage'] });

function newPage(width, height, label) {
  return browser.newContext({ viewport: { width, height }, acceptDownloads: true }).then(async (bctx) => {
    await bctx.addInitScript((tok) => {
      localStorage.setItem('platform_auth_token', tok);
      localStorage.setItem('platform_session_token', tok);
      localStorage.setItem('smart_mfg_token', tok);
      localStorage.removeItem('v2_tenant_id');
      localStorage.removeItem('v2_factory_code');
    }, token);
    const page = await bctx.newPage();
    page.setDefaultTimeout(30000);
    page.setDefaultNavigationTimeout(60000);
    const net = { label, api: [], bad: [] };
    page.on('console', (msg) => {
      if (msg.type() === 'error') summary.console_errors.push({ label, text: msg.text(), url: msg.location()?.url || '' });
    });
    page.on('pageerror', (err) => summary.page_errors.push({ label, message: err.message }));
    page.on('response', (resp) => {
      const p = pathOf(resp.url());
      if (!p.startsWith('/api/')) return;
      const st = resp.status();
      const rec = { method: resp.request().method(), path: p, status: st };
      net.api.push(rec);
      if (st >= 400) {
        net.bad.push(rec);
        summary.unexpected_http_errors.push({ ...rec, label });
      }
    });
    return { bctx, page, net };
  });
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
      await sleep(600 + attempt * 500);
    }
  }
  throw lastErr;
}

async function assertLayout(page, label, { allowModal = false } = {}) {
  const r = await page.evaluate(() => {
    const doc = document.documentElement;
    const body = document.body;
    const modal = document.querySelector('.v2-modal');
    const modalRect = modal ? modal.getBoundingClientRect() : null;
    return {
      innerWidth: window.innerWidth,
      innerHeight: window.innerHeight,
      scrollWidth: Math.max(doc.scrollWidth, body.scrollWidth),
      modal: modalRect ? { left: modalRect.left, right: modalRect.right, top: modalRect.top, bottom: modalRect.bottom } : null,
    };
  });
  const ok = r.scrollWidth <= r.innerWidth + 2;
  const modalOk = !r.modal || (r.modal.left >= -1 && r.modal.right <= r.innerWidth + 1 && r.modal.top >= -1 && r.modal.bottom <= r.innerHeight + 1);
  summary.layout.push({ label, ...r, ok, modalOk });
  assert(ok, `${label}: 无横向溢出 (${r.scrollWidth} <= ${r.innerWidth})`);
  if (r.modal) assert(modalOk, `${label}: 弹窗完整位于视口内`);
  if (!allowModal && r.modal) summary.notes.push(`${label}: 存在未关闭弹窗`);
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
  let reqBody = null;
  try { reqBody = resp.request().postDataJSON(); } catch { /* empty */ }
  return { status: resp.status(), json, body: reqBody };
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
  summary.downloads.push({ suggested: entry.suggested, bytes: entry.bytes, snapshot_id: json.snapshot_id || null, plan_type: json.plan_type || null, plan_label: json.plan_label || null, work_order_count: (json.work_orders || []).length, profit_amount_nullable: json.profit_amount_nullable, external_write_performed: json.external_write_performed });
  return entry;
}
async function scrollTop(page) {
  await page.evaluate(() => {
    document.documentElement.scrollTop = 0;
    document.body.scrollTop = 0;
    document.querySelectorAll('*').forEach((el) => { if (el.scrollTop) el.scrollTop = 0; });
    window.scrollTo(0, 0);
  });
  await sleep(240);
}
async function cleanForShot(page) {
  await page.mouse.move(4, 4);
  await waitToastsGone(page);
  await scrollTop(page);
  await sleep(220);
}
async function waitToastsGone(page) {
  await page.waitForFunction(() => document.querySelectorAll('.toast-item').length === 0, null, { timeout: 9000 }).catch(() => {});
  await sleep(120);
}
async function gotoReady(page, url, selector) {
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector(selector, { timeout: 40000 });
  await sleep(650);
}

async function checkHeaderAndNav(page, label, expectedPath) {
  assert(pathOf(page.url()) === expectedPath, `${label}: 当前路径 ${expectedPath}（实际 ${pathOf(page.url())}）`);
  assert((await page.locator('[data-testid="blank-tenant-banner"]').count()) === 0, `${label}: 真实数据下不显示空白企业账套横幅`);
  const bodyText = await page.locator('body').innerText();
  assert(!bodyText.includes('当前为空白企业账套'), `${label}: 页面无空白账套穿帮文案`);
  const navPaths = await page.locator('[data-testid="v136-top-nav"] [data-nav-path]').evaluateAll((els) => els.map((e) => e.getAttribute('data-nav-path')));
  assert(JSON.stringify(navPaths) === JSON.stringify(['/', '/mps', '/aps', '/inventory', '/decisions']), `${label}: 顶栏保留 5 个精简一级入口且无孤立 /v2`);
  const navText = await page.locator('[data-testid="v136-top-nav"]').innerText();
  assert(!navText.includes('V2 轻量计划') && !navText.includes('V2 配置中心'), `${label}: 一级导航无 V2 字样`);
  const scopeSel = page.locator('[data-testid="global-v2-scope-select"]');
  assert(await scopeSel.count() === 1 && await scopeSel.isVisible(), `${label}: 顶栏显示全局账套/工厂切换器`);
  const optionTexts = await scopeSel.locator('option').allTextContents();
  const selectedText = await scopeSel.locator('option:checked').textContent();
  assert(optionTexts.length >= 1 && optionTexts.every((t) => !t.includes('::')), `${label}: 全局范围选项无 :: 分隔符`);
  assert(String(selectedText || '').includes(TENANT) && String(selectedText || '').includes(FACTORY), `${label}: 全局范围选中当前真实账套/工厂`);
}

async function verifyCockpit(page, label) {
  await gotoReady(page, `${base}/`, '[data-testid="v2-unified-kpi-strip"]');
  await page.waitForSelector('[data-testid="v2-kpi-otif"], [data-testid="v2-kpi-empty"], [data-testid="v2-kpi-error"]', { timeout: 30000 });
  await sleep(350);
  await checkHeaderAndNav(page, label, '/');
  assert(await page.locator('[data-testid="v2-kpi-otif"]').isVisible(), `${label}: 经营总览展示 OTIF 大指标卡`);
  const otifText = await page.locator('[data-testid="v2-kpi-otif"]').innerText();
  assert(otifText.includes(`${(Number(baseKpi.otif_rate) * 100).toFixed(2)}%`), `${label}: OTIF 指标与真实上下文一致 (${otifText.replace(/\n/g, ' | ')})`);
  const endingText = await page.locator('[data-testid="v2-kpi-ending"]').innerText();
  assert(endingText.includes(String(Math.round(Number(baseKpi.ending_fg_inventory)))), `${label}: 期末有效库存与真实上下文一致`);
  assert(await page.locator('[data-testid="v2-kpi-open-aps"]').isVisible() && await page.locator('[data-testid="v2-kpi-open-decisions"]').isVisible(), `${label}: 经营总览提供标准排产与异常处理快捷入口`);
  const v1KpiCount = await page.locator('.v3-cockpit').locator('svg').count();
  assert(v1KpiCount > 0, `${label}: 经营总览保留原 v1 指标/图表元素 (${v1KpiCount} svg)`);
  assert(await page.locator('.v3-filter-bar').isVisible(), `${label}: 原 v1 经营总览筛选条保留`);
  await scrollTop(page);
  await shot(page, `01_cockpit_${label}.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);
  // 悬停 ? 字典提示
  const trigger = page.locator('[data-testid="v2-kpi-otif"] [data-testid="v2-dict-tip-trigger-otif_rate"]');
  await trigger.hover();
  await page.waitForSelector('[data-testid="v2-dict-tip"]', { timeout: 5000 });
  const tipText = await page.locator('[data-testid="v2-dict-tip"]').first().innerText();
  assert(tipText.length > 8 && (tipText.includes('订单') || tipText.includes('准时') || tipText.includes('OTIF')), `${label}: 指标 ? 悬停读出业务字典白话解释`);
  await shot(page, `02_cockpit_dict_tip_${label}.png`);
  await page.mouse.move(4, 4);
  // 快捷入口跳转验证
  await page.locator('[data-testid="v2-kpi-open-aps"]').click();
  await page.waitForSelector('[data-testid="v2-plan-workflow-panel"]', { timeout: 30000 });
  assert(pathOf(page.url()) === '/aps', `${label}: 经营总览一键进入标准排产 /aps`);
  await page.locator('[data-testid="v136-top-nav"] [data-nav-path="/"]').click();
  await page.waitForSelector('[data-testid="v2-unified-kpi-strip"]', { timeout: 30000 });
  await page.locator('[data-testid="v2-kpi-open-decisions"]').click();
  await page.waitForSelector('[data-testid="v2-exc-panel"]', { timeout: 30000 });
  assert(pathOf(page.url()) === '/decisions', `${label}: 经营总览一键进入异常处理 /decisions`);
}

async function verifyApsAndMps(page, label, { full = false } = {}) {
  await gotoReady(page, `${base}/aps`, '[data-testid="v2-plan-workflow-panel"]');
  await page.waitForFunction(() => {
    const sel = document.querySelector('[data-testid="v2-plan-item-select"]');
    return Boolean(sel && !sel.disabled && sel.options.length > 0) || Boolean(document.querySelector('[data-testid="v2-plan-empty"], [data-testid="v2-plan-error"]'));
  }, null, { timeout: 30000 });
  await sleep(350);
  await checkHeaderAndNav(page, label, '/aps');
  assert(await page.locator('[data-testid="v2-plan-workflow-panel"]').isVisible(), `${label}: /aps 顶部标准四阶段作业条可见`);
  assert((await page.locator('[data-testid="schedule-readiness-blocked"]:visible').count()) === 0, `${label}: /aps 不显示旧版“排产前就绪检查未通过”误导红条`);
  const apsText = await page.locator('body').innerText();
  assert(apsText.includes('甘特') || apsText.includes('排程'), `${label}: /aps 保留原高级排程甘特/负荷视图`);
  assert((await page.locator('.v3-aps svg').count()) > 0 || (await page.locator('[class*="gantt"]').count()) > 0, `${label}: /aps 保留可视化图表/甘特容器`);
  await scrollTop(page);
  await shot(page, `03_aps_${label}.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);

  if (full) {
    assert((await page.locator('[data-testid="v2-plan-stage-drawer"]').count()) === 0, `${label}: 四阶段明细默认折叠不挤占首屏`);
    const itemSelect = page.locator('[data-testid="v2-plan-item-select"]');
    const itemOptions = await itemSelect.locator('option').allTextContents();
    assert(itemOptions.length >= 1, `${label}: SKU 下拉框按真实上下文加载`);
    // 固定选择 FG-MTS-01 以核对 MTS/MTO 预测权重 1↔0
    const targetItem = itemList.includes('FG-MTS-01') ? 'FG-MTS-01' : itemList[0];
    await itemSelect.selectOption(targetItem);
    const beforeCtx = await ctxApi();
    const beforeModeText = await page.locator('[data-testid="v2-plan-mode-state"]').innerText();
    const initialMode = beforeModeText.includes('MTO') ? 'MTO' : 'MTS';
    if (initialMode !== 'MTS') {
      const r = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-plan-mode-MTS"]').click());
      assert(r.status === 200 && r.body?.plan_mode === 'MTS', `${label}: 预置切回 MTS 成功`);
    }
    const stagesMts = await stagesApi();
    const s1Mts = stagesMts.stage1_demand_sources?.by_item?.[targetItem] || stagesMts.stages?.stage1_demand_sources?.by_item?.[targetItem];
    const netMts = stagesMts.stage2_net_requirements?.by_item?.[targetItem]?.total_net_requirement ?? stagesMts.stages?.stage2_net_requirements?.by_item?.[targetItem]?.total_net_requirement;
    assert(s1Mts && Number(s1Mts.forecast_weight) === 1, `${label}: MTS 状态下 ${targetItem} 预测权重=1`);
    const mto = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-plan-mode-MTO"]').click());
    assert(mto.status === 200 && mto.body?.plan_mode === 'MTO' && mto.body?.item_code === targetItem, `${label}: MTO 快切请求参数正确且 200`);
    await page.waitForFunction(() => document.querySelector('[data-testid="v2-plan-mode-state"]')?.textContent?.includes('预测权重 0.0'), null, { timeout: 15000 });
    const mtoStateText = await page.locator('[data-testid="v2-plan-mode-state"]').innerText();
    assert(mtoStateText.includes('MTO') && mtoStateText.includes('预测权重 0.0'), `${label}: MTO 快切后界面预测权重=0（${mtoStateText}）`);
    const stagesMto = await stagesApi();
    const s1Mto = stagesMto.stage1_demand_sources?.by_item?.[targetItem] || stagesMto.stages?.stage1_demand_sources?.by_item?.[targetItem];
    const netMto = stagesMto.stage2_net_requirements?.by_item?.[targetItem]?.total_net_requirement ?? stagesMto.stages?.stage2_net_requirements?.by_item?.[targetItem]?.total_net_requirement;
    assert(s1Mto && Number(s1Mto.forecast_weight) === 0, `${label}: MTO 状态下 ${targetItem} 预测权重=0`);
    summary.mode_switch.push({ item: targetItem, mts: { weight: s1Mts.forecast_weight, forecast_total: s1Mts.forecast_total, net: netMts }, mto: { weight: s1Mto.forecast_weight, forecast_total: s1Mto.forecast_total, net: netMto } });
    await shot(page, `04_aps_mode_mto_${label}.png`);
    const mtsBack = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-plan-mode-MTS"]').click());
    assert(mtsBack.status === 200 && mtsBack.body?.plan_mode === 'MTS', `${label}: 切回 MTS 200`);
    await page.waitForFunction(() => document.querySelector('[data-testid="v2-plan-mode-state"]')?.textContent?.includes('预测权重 1.0'), null, { timeout: 15000 });

    // 四阶段折叠抽屉
    await page.locator('[data-testid="v2-plan-toggle-stages"]').click();
    await page.waitForSelector('[data-testid="v2-plan-stage-drawer"]', { timeout: 15000 });
    for (const [tabKey, expectText] of [['demand', '需求'], ['net', '净需求'], ['mps', 'MPS'], ['aps', 'APS']]) {
      await page.locator(`[data-testid="v2-plan-stage-tab-${tabKey}"]`).click();
      await sleep(220);
      const drawerText = await page.locator('[data-testid="v2-plan-stage-drawer"]').innerText();
      assert(drawerText.includes(expectText), `${label}: 四阶段明细 Tab ${tabKey} 可切换展示`);
    }
    await page.locator('[data-testid="v2-plan-stage-tab-demand"]').click();
    await sleep(220);
    await cleanForShot(page);
    await shot(page, `05_aps_stages_drawer_${label}.png`);
    await page.locator('[data-testid="v2-plan-toggle-stages"]').click();

    // 确认排程并锁定快照 -> 原样导出工单包
    const confirm = await waitPost(page, '/api/v1/v2/planning/confirm', () => page.locator('[data-testid="v2-plan-confirm"]').click());
    assert(confirm.status === 200 && String(confirm.json?.data?.snapshot_id || '').startsWith('SNP-'), `${label}: 基线确认锁定快照 200`);
    const planSnap = await page.locator('[data-testid="v2-plan-snapshot-id"]').innerText();
    assert(planSnap.includes('SNP-'), `${label}: 界面展示锁定快照号`);
    assert(!(await page.locator('[data-testid="v2-plan-export"]').isDisabled()), `${label}: 锁定后工单包导出按钮启用`);
    const baseDl = await waitDownload(page, () => page.locator('[data-testid="v2-plan-export"]').click());
    assert(baseDl.bytes > 2000 && Array.isArray(baseDl.json.work_orders) && baseDl.json.work_orders.length > 0, `${label}: 基线导出的标准工单包非空且含工单`);
    assert(baseDl.json.profit_amount_nullable === null, `${label}: 基线工单包 profit_amount_nullable=null（不做利润计算）`);
    assert(baseDl.json.external_write_performed === false, `${label}: 基线工单包 external_write_performed=false（不直写外部系统）`);
  }

  // /mps 保留 KPI/负荷图 + 顶部作业条
  await gotoReady(page, `${base}/mps`, '[data-testid="v2-plan-workflow-panel"]');
  await page.waitForSelector('[data-testid="v2-plan-load-chart"] svg, [data-testid="v2-plan-inventory-chart"] svg', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2-plan-kpi-grid"]', { timeout: 30000 });
  await sleep(350);
  assert(pathOf(page.url()) === '/mps', `${label}: /mps 可访问`);
  assert((await page.locator('.v136-kpi-card').count()) >= 4, `${label}: /mps 保留原 v1 KPI 指标卡布局`);
  for (const kpiId of ['v2-plan-kpi-orders', 'v2-plan-kpi-otif', 'v2-plan-kpi-load', 'v2-plan-kpi-risk']) {
    assert(await page.locator(`[data-testid="${kpiId}"]`).isVisible(), `${label}: /mps 顶部 4 大指标卡 ${kpiId} 可见且绑定 v2 真实数据`);
  }
  const mpsOtifText = await page.locator('[data-testid="v2-plan-kpi-otif"]').innerText();
  assert(mpsOtifText.includes(`${(Number(baseKpi.otif_rate) * 100).toFixed(2)}%`), `${label}: /mps OTIF 指标卡与真实上下文一致`);
  assert((await page.locator('.v136-page').locator('svg').count()) > 0, `${label}: /mps 保留负荷/库存图表可视化`);
  assert((await page.locator('[data-testid="v2-plan-inventory-chart"] svg.recharts-surface').count()) > 0, `${label}: /mps 用 v2 真实 stages 渲染产线负荷柱状图与库存平衡图`);
  assert((await page.locator('[data-testid="schedule-readiness-blocked"]:visible').count()) === 0, `${label}: Doris 实测数据下不显示旧版“排产前就绪检查未通过”误导红条`);
  await scrollTop(page);
  await shot(page, `06_mps_${label}.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);
}

async function triggerException(page, type) {
  await scrollTop(page);
  await page.locator(`[data-testid="v2-exc-trigger-${type}"]`).click();
  await page.waitForSelector('[data-testid="v2-exc-modal"]', { timeout: 10000 });
}

async function assertUnconfiguredFinance(page, label, expected) {
  for (const l of ['A', 'B', 'C']) {
    const boxText = await page.locator(`[data-testid="v2-exc-plan-finance-${l}"]`).innerText();
    if (expected) {
      assert(boxText.includes('未配置成本单价（去配置中心维护）'), `${label}: 方案 ${l} 明确提示未配置成本单价`);
      assert(!/0\.00\s*元/.test(boxText), `${label}: 方案 ${l} 不展示虚假 0.00 元`);
      assert(boxText.includes('加班') && boxText.includes('缺口'), `${label}: 方案 ${l} 列出加班/缺口物理量差异`);
      assert(boxText.includes('换型'), `${label}: 方案 ${l} 列出换型物理量差异`);
    } else {
      assert(!boxText.includes('未配置成本单价'), `${label}: 方案 ${l} 已配置成本单价不显示未配置提示`);
      assert(boxText.includes('元'), `${label}: 方案 ${l} 展示真实作业成本/利润金额`);
    }
  }
}

async function verifyDecisionsInitial(page, label, { costConfigured = false, full = true } = {}) {
  await gotoReady(page, `${base}/decisions`, '[data-testid="v2-exc-panel"]');
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="v2-exc-trigger-RUSH_ORDER"]');
    return Boolean(el && !el.disabled) || Boolean(document.querySelector('[data-testid="v2-exc-empty"], [data-testid="v2-exc-error"]'));
  }, null, { timeout: 30000 });
  await sleep(300);
  await checkHeaderAndNav(page, label, '/decisions');
  for (const t of ['RUSH_ORDER', 'LINE_OUTAGE', 'RM_QC_REJECT']) {
    assert(await page.locator(`[data-testid="v2-exc-trigger-${t}"]`).isVisible(), `${label}: /decisions 顶部异常入口 ${t} 可见`);
  }
  await shot(page, `07_decisions_entry_${label}.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);

  if (!full) {
    // 1280 轻量复测：紧急插单 → 三方案卡片无横向溢出 + 截图
    await triggerException(page, 'RUSH_ORDER');
    const itemSel = page.locator('[data-testid="v2-exc-rush-item"]');
    if (itemList.includes('FG-MTS-01')) await itemSel.selectOption('FG-MTS-01');
    await page.locator('[data-testid="v2-exc-rush-qty"]').fill('120');
    await page.locator('[data-testid="v2-exc-rush-customer"]').fill('KA-AUDIT');
    const r = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
    assert(r.status === 200 && r.json?.data?.plans?.A && r.json?.data?.plans?.B && r.json?.data?.plans?.C, `${label}: 1280 紧急插单生成 A/B/C 三方案`);
    await page.waitForSelector('[data-testid="v2-exc-plan-card-C"]', { timeout: 15000 });
    await sleep(500);
    await assertUnconfiguredFinance(page, label, !costConfigured);
    await cleanForShot(page);
    await shot(page, `12_decisions_result_${label}.png`);
    await assertLayout(page, label);
    await assertCleanText(page, label);
    return;
  }

  // 1) 紧急插单（含空/非法表单拦截）
  await triggerException(page, 'RUSH_ORDER');
  await shot(page, '08_decisions_rush_modal_1440.png');
  await assertLayout(page, `${label}-rush-modal`, { allowModal: true });
  await page.locator('[data-testid="v2-exc-rush-qty"]').fill('0');
  let posted = false;
  page.once('request', (req) => { if (req.method() === 'POST' && pathOf(req.url()) === '/api/v1/v2/planning/exception') posted = true; });
  await page.locator('[data-testid="v2-exc-submit"]').click();
  await page.waitForSelector('[data-testid="v2-exc-form-error"]', { timeout: 5000 });
  const errText = await page.locator('[data-testid="v2-exc-form-error"]').innerText();
  assert(errText.includes('大于 0'), `${label}: 非法插单数量被表单校验拦截并给出白话提示`);
  assert(!posted, `${label}: 非法表单不发出异常求解请求`);
  const rushItemSel = page.locator('[data-testid="v2-exc-rush-item"]');
  if (itemList.includes('FG-MTS-01')) await rushItemSel.selectOption('FG-MTS-01');
  await page.locator('[data-testid="v2-exc-rush-qty"]').fill('120');
  await page.locator('[data-testid="v2-exc-rush-order"]').fill('SO-AUDIT-001');
  await page.locator('[data-testid="v2-exc-rush-customer"]').fill('KA-AUDIT');
  const rushReq = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(rushReq.status === 200 && rushReq.body?.event_type === 'RUSH_ORDER' && rushReq.body?.affected_qty === 120 && rushReq.body?.item_code === (itemList.includes('FG-MTS-01') ? 'FG-MTS-01' : itemList[0]), `${label}: 紧急插单请求参数 payload 正确且 200`);
  await page.waitForSelector('[data-testid="v2-exc-modal"]', { state: 'detached', timeout: 10000 });
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(450);
  for (const l of ['A', 'B', 'C']) {
    assert(await page.locator(`[data-testid="v2-exc-plan-card-${l}"]`).isVisible(), `${label}: 紧急插单展示方案 ${l} 对比卡`);
  }
  assert((await page.locator('[data-testid="v2-exc-chart-kpi"] svg').count()) > 0 && (await page.locator('[data-testid="v2-exc-chart-finance"] svg').count()) > 0, `${label}: 展示 OTIF/库存天数与成本/物理量对比图`);
  await assertUnconfiguredFinance(page, label, true);
  assert(await page.locator('[data-testid="v2-exc-cost-unconfigured"]').isVisible(), `${label}: 成本单价未配置提示与配置中心入口可见`);
  for (const key of ['changed', 'before_after', 'impact', 'why']) {
    const t = await page.locator(`[data-testid="v2-exc-brief-${key}"]`).innerText();
    assert(t.replace(/\s/g, '').length > 8 && !t.endsWith('—'), `${label}: 四段式白话简报 ${key} 非空`);
  }
  await page.locator('[data-testid="v2-exc-brief-tab-A"]').click();
  assert((await page.locator('[data-testid="v2-exc-brief"]').innerText()).includes('方案 A') && await page.locator('[data-testid="v2-exc-plan-card-A"]').getAttribute('aria-pressed') === 'true', `${label}: 简报 A/B/C 标签切换与方案卡选中联动`);
  await page.locator('[data-testid="v2-exc-brief-tab-B"]').click();
  assert((await page.locator('[data-testid="v2-exc-brief"]').innerText()).includes('方案 B'), `${label}: 简报切换方案 B`);
  await page.locator('[data-testid="v2-exc-brief-tab-C"]').click();
  await cleanForShot(page);
  await shot(page, `09_decisions_rush_unconfigured_1440.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);

  // 确认采纳并锁定快照 → 原样导出
  const excConfirm = await waitPost(page, '/api/v1/v2/planning/confirm', () => page.locator('[data-testid="v2-exc-confirm"]').click());
  assert(excConfirm.status === 200 && excConfirm.body?.plan_type === 'EXCEPTION' && excConfirm.body?.plan_label === 'C' && String(excConfirm.json?.data?.snapshot_id || '').startsWith('SNP-'), `${label}: 异常方案 C 确认采纳并锁定快照 200`);
  const excSnap = await page.locator('[data-testid="v2-exc-snapshot-id"]').innerText();
  assert(excSnap.includes('SNP-'), `${label}: 异常方案界面展示锁定快照号`);
  assert(!(await page.locator('[data-testid="v2-exc-export"]').isDisabled()), `${label}: 异常锁定后导出按钮启用`);
  const excDl = await waitDownload(page, () => page.locator('[data-testid="v2-exc-export"]').click());
  assert(excDl.suggested.includes('方案C') && excDl.bytes > 2000 && (excDl.json.work_orders || []).length > 0, `${label}: 异常方案导出标准工单包非空且命中方案 C`);
  assert(excDl.json.profit_amount_nullable === null && excDl.json.external_write_performed === false, `${label}: 异常工单包 profit_amount_nullable=null 且 external_write_performed=false`);
  assert(excDl.json.profit_calculation_performed === false, `${label}: 异常工单包不做利润计算`);

  // 2) 产线降载 50% (DERATING)
  await triggerException(page, 'LINE_OUTAGE');
  const lineSel = page.locator('[data-testid="v2-exc-outage-line"]');
  const lineCodes = (initCtx.lines || []);
  if (lineCodes.includes('LN-02')) await lineSel.selectOption('LN-02');
  await page.locator('[data-testid="v2-exc-outage-mode"]').selectOption('DERATING');
  await page.locator('[data-testid="v2-exc-outage-ratio"]').fill('0.5');
  const derateReq = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(derateReq.status === 200 && derateReq.body?.event_type === 'LINE_OUTAGE' && derateReq.body?.disruption_mode === 'DERATING' && Number(derateReq.body?.capacity_ratio) === 0.5, `${label}: 产线降载 50% 请求参数正确且 200`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(450);
  const derateSummary = await page.locator('[data-testid="v2-exc-event-summary"]').innerText();
  assert(derateSummary.includes('产线') && (derateSummary.includes('降载') || derateSummary.includes('LN-')), `${label}: 产线降载结果摘要展示事件信息（${derateSummary}）`);
  await assertUnconfiguredFinance(page, label, true);
  await cleanForShot(page);
  await shot(page, `10_decisions_derating_50_1440.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);

  // FULL_OUTAGE 模式校验
  await triggerException(page, 'LINE_OUTAGE');
  await page.locator('[data-testid="v2-exc-outage-mode"]').selectOption('FULL_OUTAGE');
  assert((await page.locator('[data-testid="v2-exc-outage-ratio"]').count()) === 0, `${label}: FULL_OUTAGE 全停模式隐藏降载比例字段`);
  const fullReq = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(fullReq.status === 200 && fullReq.body?.event_type === 'LINE_OUTAGE' && fullReq.body?.disruption_mode === 'FULL_OUTAGE' && fullReq.body?.capacity_ratio === undefined, `${label}: 产线全停 FULL_OUTAGE 请求参数正确且 200`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(350);
  await cleanForShot(page);
  await shot(page, `11_decisions_full_outage_1440.png`);

  // 3) 来料质检不合格（单位严格读 base_uom）
  await triggerException(page, 'RM_QC_REJECT');
  const qcItemSel = page.locator('[data-testid="v2-exc-qc-item"]');
  const qcBatchSel = page.locator('[data-testid="v2-exc-qc-batch"]');
  let chosenRaw = rawList[0];
  const batchOpts = await qcBatchSel.locator('option').allTextContents();
  if (!batchOpts.some((t) => !t.includes('暂无'))) {
    for (const raw of rawList) {
      await qcItemSel.selectOption(raw);
      const opts2 = await qcBatchSel.locator('option').allTextContents();
      if (opts2.some((t) => !t.includes('暂无'))) { chosenRaw = raw; break; }
    }
  }
  if (rawList.includes('B-RM01-2606')) {
    await qcItemSel.selectOption('B-RM01-2606');
    chosenRaw = 'B-RM01-2606';
  }
  const batchTexts = await qcBatchSel.locator('option').allTextContents();
  const firstBatchVal = await qcBatchSel.locator('option').first().getAttribute('value');
  assert(!!firstBatchVal && batchTexts.some((t) => /kg|g|L|ml|个|箱|包|件|吨/.test(t)), `${label}: 来料批次选项显示 base_uom 真实单位（${batchTexts.join(' / ')}）`);
  const qcQtyLabel = await page.locator('[data-testid="v2-exc-modal"] .v2-field:has([data-testid="v2-exc-qc-qty"]) > span').innerText();
  assert(/kg|g|L|ml|个|箱|包|件|吨/.test(qcQtyLabel), `${label}: 来料质检扣减数量标签读取 base_uom（${qcQtyLabel}）`);
  await page.locator('[data-testid="v2-exc-qc-qty"]').fill('600');
  await shot(page, `13_decisions_qc_modal_1440.png`);
  await assertLayout(page, `${label}-qc-modal`, { allowModal: true });
  const qcReq = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(qcReq.status === 200 && qcReq.body?.event_type === 'RM_QC_REJECT' && qcReq.body?.batch_no === firstBatchVal && qcReq.body?.affected_qty === 600 && qcReq.body?.item_code === chosenRaw, `${label}: 来料质检不合格请求参数正确且 200`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(450);
  await assertUnconfiguredFinance(page, label, true);
  await cleanForShot(page);
  await shot(page, `14_decisions_qc_result_1440.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);
}

async function verifyConfigControl(page, label, { full = true } = {}) {
  await gotoReady(page, `${base}/config?tab=v2_control`, '[data-testid="v2-cfg-control-panel"]');
  await page.waitForSelector('[data-testid="v2-cfg-cp-table"] tbody tr', { timeout: 30000 });
  await sleep(350);
  await checkHeaderAndNav(page, label, '/config');
  assert(await page.locator('.settings-shell[data-cc-page="1"]').isVisible(), `${label}: /config 为原管理员配置中心壳层，不存在第二套配置中心`);
  for (const d of ['LINES', 'SHIFTS_CALENDAR', 'CONSTRAINTS_5M1E', 'PLANNING_MODE']) {
    assert(await page.locator(`[data-testid="v2-cfg-cp-card-${d}"]`).isVisible(), `${label}: 版本化控制面展示 ${d} 当前生效版本`);
  }
  assert(await page.locator('[data-testid="v2-cfg-cp-table"]').isVisible(), `${label}: 展示控制面历史版本表`);
  await scrollTop(page);
  await shot(page, `15_config_control_${label}.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);
  if (!full) return;

  // 成本单价：空表单校验 → 填写并生效
  await page.locator('[data-testid="v2-cfg-cost-overtime"]').fill('');
  await page.locator('[data-testid="v2-cfg-cost-changeover"]').fill('');
  await page.locator('[data-testid="v2-cfg-cost-shortage"]').fill('');
  await page.locator('[data-testid="v2-cfg-cost-save"]').click();
  await page.waitForSelector('[data-testid="v2-cfg-cost-error"]', { timeout: 5000 });
  assert((await page.locator('[data-testid="v2-cfg-cost-error"]').innerText()).includes('请完整填写'), `${label}: 成本单价空表单给出明确校验提示`);
  await page.locator('[data-testid="v2-cfg-cost-overtime"]').fill('120');
  await page.locator('[data-testid="v2-cfg-cost-changeover"]').fill('15');
  await page.locator('[data-testid="v2-cfg-cost-shortage"]').fill('8');
  const createReq = page.waitForRequest((r) => r.method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/control-plane/versions', { timeout: 30000 });
  const createRespPromise = page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/control-plane/versions', { timeout: 30000 });
  const costActivateRespPromise = page.waitForResponse((r) => r.request().method() === 'POST' && /\/api\/v1\/v2\/control-plane\/versions\/CONSTRAINTS_5M1E\/\d+\/activate$/.test(pathOf(r.url())), { timeout: 30000 });
  await page.locator('[data-testid="v2-cfg-cost-save"]').click();
  const createResp = await createRespPromise;
  const createReqObj = await createReq;
  const costActivateResp = await costActivateRespPromise;
  const createJson = await createResp.json().catch(() => null);
  const createBody = createReqObj.postDataJSON();
  assert(createResp.status() === 200 && createBody?.config_domain === 'CONSTRAINTS_5M1E' && createBody?.payload_json?.overtime_cost_per_hour === 120 && createBody?.payload_json?.changeover_cost_per_event === 15 && createBody?.payload_json?.shortage_penalty_per_unit === 8, `${label}: 成本单价保存生成 CONSTRAINTS_5M1E 新版本且 payload 正确`);
  const costVersionNo = createJson?.data?.version_no;
  assert(costVersionNo != null, `${label}: 成本单价版本返回 version_no`);
  assert(costActivateResp.status() === 200 && pathOf(costActivateResp.url()) === `/api/v1/v2/control-plane/versions/CONSTRAINTS_5M1E/${costVersionNo}/activate`, `${label}: 成本单价新版本自动确认生效 200`);
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-cfg-cost-status"]')?.textContent?.includes('已配置成本单价'), null, { timeout: 20000 });
  const afterCostCtx = await ctxApi();
  assert(afterCostCtx.baseline_financials?.cost_rates_configured === true && Number(afterCostCtx.baseline_financials?.params?.overtime_cost_per_hour) === 120, `${label}: 成本单价生效后上下文 baseline_financials.cost_rates_configured=true 且单价=120`);
  summary.cost_rates.configured_after_save = afterCostCtx.baseline_financials.params;
  await cleanForShot(page);
  await shot(page, `16_config_control_cost_configured_1440.png`);

  // 新建草稿版本 → 确认生效 → 回滚旧版本
  const versionsBefore = (await api(`/api/v1/v2/control-plane/versions?tenant_id=${TENANT}`, { token })).json?.data || [];
  const activePlan = versionsBefore.find((v) => v.config_domain === 'PLANNING_MODE' && v.status === 'ACTIVE');
  assert(activePlan, `${label}: 控制面存在生效中的 PLANNING_MODE 版本`);
  await page.locator('[data-testid="v2-cfg-cp-new"]').click();
  await page.waitForSelector('[data-testid="v2-cfg-cp-modal"]', { timeout: 10000 });
  await page.locator('[data-testid="v2-cfg-cp-domain"]').selectOption('PLANNING_MODE');
  await page.locator('[data-testid="v2-cfg-cp-summary"]').fill('UI 合一审计草稿（确认后可回滚）');
  await shot(page, `17_config_cp_modal_1440.png`);
  await assertLayout(page, `${label}-cp-modal`, { allowModal: true });
  const draftResp = await waitPost(page, '/api/v1/v2/control-plane/versions', () => page.locator('[data-testid="v2-cfg-cp-save-draft"]').click());
  assert(draftResp.status === 200 && draftResp.body?.status === 'DRAFT' && draftResp.body?.config_domain === 'PLANNING_MODE', `${label}: 新建控制面草稿版本成功（DRAFT）`);
  await page.waitForSelector('[data-testid="v2-cfg-cp-modal"]', { state: 'detached', timeout: 10000 });
  const newVersionNo = draftResp.json?.data?.version_no;
  assert(newVersionNo != null && newVersionNo !== activePlan.version_no, `${label}: 草稿版本号递增`);
  await page.waitForSelector(`[data-testid="v2-cfg-cp-activate-PLANNING_MODE-${newVersionNo}"]`, { timeout: 15000 });
  const activateDraft = await waitPost(page, `/api/v1/v2/control-plane/versions/PLANNING_MODE/${newVersionNo}/activate`, () => page.locator(`[data-testid="v2-cfg-cp-activate-PLANNING_MODE-${newVersionNo}"]`).click());
  assert(activateDraft.status === 200, `${label}: 草稿版本一键确认生效 200`);
  await page.waitForSelector(`[data-testid="v2-cfg-cp-activate-PLANNING_MODE-${activePlan.version_no}"]`, { timeout: 15000 });
  const rollback = await waitPost(page, `/api/v1/v2/control-plane/versions/PLANNING_MODE/${activePlan.version_no}/activate`, () => page.locator(`[data-testid="v2-cfg-cp-activate-PLANNING_MODE-${activePlan.version_no}"]`).click());
  assert(rollback.status === 200, `${label}: 历史归档版本一键回滚生效 200`);
  await page.waitForFunction((no) => {
    const row = document.querySelector(`[data-testid="v2-cfg-cp-activate-PLANNING_MODE-${no}"]`);
    return !row || row.textContent?.includes('确认生效') || row.textContent?.includes('回滚生效');
  }, activePlan.version_no, { timeout: 15000 });
  await waitToastsGone(page);
}

async function verifyConfigDictionary(page, label, { full = true } = {}) {
  await page.locator('[data-cc-tab="v2_dictionary"]').click();
  await page.waitForSelector('[data-testid="v2-cfg-dictionary-panel"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="v2-cfg-dict-table"] tbody tr', { timeout: 20000 });
  const rowCount = await page.locator('[data-testid="v2-cfg-dict-table"] tbody tr').count();
  assert(rowCount >= 7, `${label}: 业务数据字典展示全量词条行（${rowCount} 行）`);
  await scrollTop(page);
  await shot(page, `18_config_dictionary_${label}.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);
  if (!full) return;

  // 指标公式词条：试算 30 天历史影响 → 未勾选禁用 → 勾选后生效 → 版本状态流转
  const formulaRow = page.locator('tr[data-term-code="otif_rate"]').filter({ hasText: 'ACTIVE' }).first();
  assert((await formulaRow.count()) === 1, `${label}: 字典包含生效中的 otif_rate 指标公式行`);
  await formulaRow.locator('button').click();
  await page.waitForSelector('[data-testid="v2-cfg-dict-modal"]', { timeout: 10000 });
  const previewResp = await waitGet(page, '/api/v1/v2/dictionary/terms/otif_rate/preview', () => page.locator('[data-testid="v2-cfg-dict-preview-btn"]').click());
  assert(previewResp.status === 200 && previewResp.json?.data?.no_data === false, `${label}: otif_rate 30 天历史影响试算 200 且有历史数据`);
  await page.waitForSelector('[data-testid="v2-cfg-dict-preview"]', { timeout: 10000 });
  const previewText = await page.locator('[data-testid="v2-cfg-dict-preview"]').innerText();
  assert(previewText.includes('30 天历史影响预览') && previewText.includes('当前生效值') && previewText.includes('候选公式值'), `${label}: 30 天历史影响预览弹窗展示前后值`);
  assert(await page.locator('[data-testid="v2-cfg-dict-activate-btn"]').isDisabled(), `${label}: 未勾选确认时“确认生效”按钮禁用`);
  const explanationInput = page.locator('[data-testid="v2-cfg-dict-explanation"]');
  const oldExplanation = await explanationInput.inputValue();
  await explanationInput.fill(`${oldExplanation}（合一审计：口径与主屏悬停同步）`);
  await shot(page, `19_config_dict_preview_gate_1440.png`);
  await assertLayout(page, `${label}-dict-modal`, { allowModal: true });
  await page.locator('[data-testid="v2-cfg-dict-confirm-check"]').check();
  assert(!(await page.locator('[data-testid="v2-cfg-dict-activate-btn"]').isDisabled()), `${label}: 勾选确认后“确认生效”按钮启用`);
  const dictActivateRespPromise = page.waitForResponse((r) => r.request().method() === 'POST' && /\/api\/v1\/v2\/dictionary\/terms\/otif_rate\/versions\/\d+\/activate$/.test(pathOf(r.url())), { timeout: 30000 });
  const dictDraft = await waitPost(page, '/api/v1/v2/dictionary/terms/otif_rate/drafts', () => page.locator('[data-testid="v2-cfg-dict-activate-btn"]').click());
  assert(dictDraft.status === 200 && dictDraft.body?.formula_expression?.includes('on_time_qty'), `${label}: otif_rate 新版本草稿保存成功`);
  const newDictVer = dictDraft.json?.data?.draft?.version_no;
  const dictActivateResp = await dictActivateRespPromise;
  assert(dictActivateResp.status() === 200 && pathOf(dictActivateResp.url()) === `/api/v1/v2/dictionary/terms/otif_rate/versions/${newDictVer}/activate`, `${label}: otif_rate 新版本确认生效 200`);
  await page.waitForSelector('[data-testid="v2-cfg-dict-modal"]', { state: 'detached', timeout: 15000 });
  await sleep(700);
  const termsAfter = (await api(`/api/v1/v2/dictionary/terms?tenant_id=${TENANT}`, { token })).json?.data || [];
  const activeOtif = termsAfter.filter((t) => t.term_code === 'otif_rate' && t.status === 'ACTIVE');
  assert(activeOtif.length === 1 && activeOtif[0].version_no === newDictVer && String(activeOtif[0].plain_explanation_zh).includes('合一审计'), `${label}: otif_rate 新版本已确认生效且旧 ACTIVE 归档`);
  await waitToastsGone(page);

  // 纯术语：只维护白话释义，保存后直接生效
  const plainRow = page.locator('[data-testid="v2-cfg-dict-table"] tbody tr').filter({ hasText: '纯术语 TERM' }).filter({ hasText: 'ACTIVE' }).first();
  assert((await plainRow.count()) === 1, `${label}: 字典包含 ACTIVE 纯术语行`);
  await plainRow.locator('button').click();
  await page.waitForSelector('[data-testid="v2-cfg-dict-modal"]', { timeout: 10000 });
  assert(await page.locator('[data-testid="v2-cfg-dict-plain-term-note"]').isVisible(), `${label}: 纯术语词条隐藏公式与 30 天回测并展示纯术语说明`);
  assert((await page.locator('[data-testid="v2-cfg-dict-formula"]').count()) === 0 && (await page.locator('[data-testid="v2-cfg-dict-preview-btn"]').count()) === 0, `${label}: 纯术语不展示公式编辑/回测入口`);
  const plainExpl = page.locator('[data-testid="v2-cfg-dict-explanation"]');
  await plainExpl.fill('纯术语白话释义（合一审计确认）');
  await shot(page, `20_config_dict_plain_term_1440.png`);
  const pDraftResp = page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()).startsWith('/api/v1/v2/dictionary/terms/') && pathOf(r.url()).endsWith('/drafts'), { timeout: 30000 });
  const pActResp = page.waitForResponse((r) => r.request().method() === 'POST' && /\/api\/v1\/v2\/dictionary\/terms\/[^/]+\/versions\/\d+\/activate$/.test(pathOf(r.url())), { timeout: 30000 });
  await page.locator('[data-testid="v2-cfg-dict-activate-btn"]').click();
  const pd = await pDraftResp; const pa = await pActResp;
  const pdJson = await pd.json().catch(() => null);
  const plainFormula = pdJson?.data?.draft?.formula_expression ?? '';
  assert(pd.status() === 200 && pa.status() === 200 && !String(plainFormula).trim(), `${label}: 纯术语保存白话释义并直接生效 200（formula 为空）`);
  await page.waitForSelector('[data-testid="v2-cfg-dict-modal"]', { state: 'detached', timeout: 15000 });
  await waitToastsGone(page);
}

async function verifyConfigRules(page, label, { full = true } = {}) {
  await page.locator('[data-cc-tab="v2_rules"]').click();
  await page.waitForSelector('[data-testid="v2-cfg-rules-panel"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="v2-cfg-rule-EXP-DEFAULT-SOFT-01"]', { timeout: 20000 });
  const softCard = page.locator('[data-testid="v2-cfg-rule-EXP-DEFAULT-SOFT-01"]');
  const hardCard = page.locator('[data-testid="v2-cfg-rule-EXP-GS06-R01"]');
  assert(await softCard.count() === 1 && await hardCard.count() === 1, `${label}: 规则库展示默认 SOFT 规则与 HARD 特例规则`);
  const softText = await softCard.innerText();
  const hardText = await hardCard.innerText();
  assert(softText.includes('SOFT') && softText.includes('默认 SOFT 软约束'), `${label}: 默认规则明确标注为 SOFT 软约束`);
  assert(hardText.includes('HARD') && hardText.includes('人工显式升格 HARD 特例'), `${label}: EXP-GS06-R01 明确标注为人工显式升格 HARD 特例`);
  assert((await page.locator('[data-testid^="v2-cfg-rule-compile"], [data-testid="v2-open-ai-rule"]').count()) === 0, `${label}: 规则面板不新增 AI 编译弹窗入口`);
  await scrollTop(page);
  await shot(page, `21_config_rules_${label}.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);
  if (!full) return;

  const rulesBefore = await rulesApi();
  const gsRule = rulesBefore.find((r) => r.rule_code === 'EXP-GS06-R01');
  if (gsRule?.status === 'DISABLED') {
    await page.locator('[data-testid="v2-cfg-rule-conflict-EXP-GS06-R01"]').click();
    await page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/experience-rules/EXP-GS06-R01/conflict-check', { timeout: 30000 });
    await sleep(400);
  }
  if (gsRule?.status !== 'ACTIVE') {
    const conflict = await waitPost(page, '/api/v1/v2/experience-rules/EXP-GS06-R01/conflict-check', () => page.locator('[data-testid="v2-cfg-rule-conflict-EXP-GS06-R01"]').click());
    assert(conflict.status === 200, `${label}: EXP-GS06-R01 冲突预检 200（${conflict.json?.data?.status || conflict.json?.status || ''}）`);
    await sleep(350);
    const act = await waitPost(page, '/api/v1/v2/experience-rules/EXP-GS06-R01/activate', () => page.locator('[data-testid="v2-cfg-rule-activate-EXP-GS06-R01"]').click());
    assert(act.status === 200, `${label}: EXP-GS06-R01 一键确认生效 200（人工确认门控）`);
    await page.waitForSelector('[data-testid="v2-cfg-rule-active-EXP-GS06-R01"]', { timeout: 15000 });
  }
  assert((await page.locator('[data-testid="v2-cfg-rule-active-EXP-GS06-R01"]').count()) === 1, `${label}: 规则确认生效后状态变为 ACTIVE`);
  await shot(page, `22_config_rules_active_1440.png`);
  const dis = await waitPost(page, '/api/v1/v2/experience-rules/EXP-GS06-R01/disable', () => page.locator('[data-testid="v2-cfg-rule-disable-EXP-GS06-R01"]').click());
  assert(dis.status === 200, `${label}: EXP-GS06-R01 一键停用 200`);
  await sleep(600);
  const rulesAfter = await rulesApi();
  const afterGs = rulesAfter.find((r) => r.rule_code === 'EXP-GS06-R01');
  assert(afterGs && afterGs.status === 'DISABLED', `${label}: 规则停用后落库状态为 DISABLED`);
  await waitToastsGone(page);
}

async function verifyDecisionsAfterCost(page, label) {
  await gotoReady(page, `${base}/decisions`, '[data-testid="v2-exc-panel"]');
  await triggerException(page, 'RUSH_ORDER');
  const itemSel = page.locator('[data-testid="v2-exc-rush-item"]');
  if (itemList.includes('FG-MTS-01')) await itemSel.selectOption('FG-MTS-01');
  await page.locator('[data-testid="v2-exc-rush-qty"]').fill('120');
  const r = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(r.status === 200, `${label}: 配置成本单价后紧急插单重算 200`);
  const plans = r.json?.data?.plans || {};
  const configuredList = ['A', 'B', 'C'].map((l) => plans[l]?.financials?.cost_rates_configured === true);
  assert(configuredList.every(Boolean), `${label}: 配置成本单价后三方案 financials.cost_rates_configured 均为 true`);
  const deltas = ['A', 'B', 'C'].map((l) => Number(plans[l]?.financials?.operational_cost_delta || 0));
  summary.cost_rates.plan_operational_cost_deltas = { A: deltas[0], B: deltas[1], C: deltas[2] };
  assert(deltas.every((v) => v > 0) && new Set(deltas).size >= 2, `${label}: 三方案作业成本影响真实计算且拉出区分度（${deltas.join(' / ')} 元）`);
  assert(plans.A?.kpis?.profit_amount_nullable === null && plans.B?.kpis?.profit_amount_nullable === null && plans.C?.kpis?.profit_amount_nullable === null, `${label}: 三方案 kpis.profit_amount_nullable 保持 null 契约`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(450);
  await assertUnconfiguredFinance(page, label, false);
  const chartTitle = await page.locator('[data-testid="v2-exc-chart-finance"] .v2u-chart-title').innerText();
  assert(chartTitle.includes('作业成本') && chartTitle.includes('对比（元）'), `${label}: 配置单价后对比图切换为真实作业成本口径（${chartTitle}）`);
  assert((await page.locator('[data-testid="v2-exc-cost-unconfigured"]').count()) === 0, `${label}: 配置单价后不再显示未配置提示`);
  await cleanForShot(page);
  await shot(page, `23_decisions_cost_configured_1440.png`);
  await assertLayout(page, label);
  await assertCleanText(page, label);
}

async function verifyRedirects(page, label) {
  await page.goto(`${base}/v2`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="v2-unified-kpi-strip"]', { timeout: 30000 });
  summary.route_redirects[`${label}_v2`] = pathOf(page.url());
  assert(pathOf(page.url()) === '/', `${label}: /v2 自动重定向到 /`);
  await page.goto(`${base}/v2/config`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.settings-shell[data-cc-page="1"]', { timeout: 30000 });
  await sleep(500);
  summary.route_redirects[`${label}_v2_config`] = pathOf(page.url());
  assert(pathOf(page.url()) === '/config', `${label}: /v2/config 自动重定向到 /config`);
}

try {
  // ─────────────── 1440×900 主流程 ───────────────
  const { bctx: ctx1440, page: p1440, net: net1440 } = await newPage(1440, 900, '1440x900');
  await verifyCockpit(p1440, '1440x900');
  await verifyApsAndMps(p1440, '1440x900', { full: true });
  await verifyDecisionsInitial(p1440, '1440x900', { costConfigured: false, full: true });

  await verifyConfigControl(p1440, '1440x900', { full: true });
  await verifyConfigDictionary(p1440, '1440x900', { full: true });
  await verifyConfigRules(p1440, '1440x900', { full: true });
  await verifyDecisionsAfterCost(p1440, '1440x900');
  await verifyRedirects(p1440, '1440x900');
  await assertLayout(p1440, '1440x900-final');
  await assertCleanText(p1440, '1440x900-final');
  summary.network.push({ label: '1440x900', api_calls: net1440.api.length, bad: net1440.bad });
  await ctx1440.close();

  // ─────────────── 1280×800 兼容性 + 关键弹窗/布局 ───────────────
  const { bctx: ctx1280, page: p1280, net: net1280 } = await newPage(1280, 800, '1280x800');
  await verifyCockpit(p1280, '1280x800');
  await verifyApsAndMps(p1280, '1280x800', { full: false });
  await verifyDecisionsInitial(p1280, '1280x800', { costConfigured: true, full: false });
  await verifyConfigControl(p1280, '1280x800', { full: false });
  await verifyConfigDictionary(p1280, '1280x800', { full: false });
  await verifyConfigRules(p1280, '1280x800', { full: false });
  // 1280 弹窗布局校验（紧急插单弹窗）
  await gotoReady(p1280, `${base}/decisions`, '[data-testid="v2-exc-panel"]');
  await triggerException(p1280, 'RUSH_ORDER');
  await shot(p1280, '24_decisions_modal_1280.png');
  await assertLayout(p1280, '1280x800-rush-modal', { allowModal: true });
  await p1280.locator('[data-testid="v2-exc-modal"] .v2-icon-btn').click();
  await verifyRedirects(p1280, '1280x800');
  await assertLayout(p1280, '1280x800-final');
  await assertCleanText(p1280, '1280x800-final');
  summary.network.push({ label: '1280x800', api_calls: net1280.api.length, bad: net1280.bad });
  await ctx1280.close();

  assert(summary.console_errors.length === 0, `零 console error（实际 ${summary.console_errors.length}）`);
  assert(summary.page_errors.length === 0, `零 page error（实际 ${summary.page_errors.length}）`);
  assert(summary.unexpected_http_errors.length === 0, `零 4xx/5xx API 响应（实际 ${summary.unexpected_http_errors.length}）`);
  assert(summary.forbidden_hits.length === 0, '零“白盒/沙盘/利润计算”违禁词');
  summary.status = 'PASS';
} catch (err) {
  summary.status = 'FAIL';
  summary.error = err instanceof Error ? err.stack || err.message : String(err);
  process.exitCode = 1;
} finally {
  await browser.close();
  summary.finished_at = new Date().toISOString();
  fs.writeFileSync(path.join(outDir, 'audit_result.json'), JSON.stringify(summary, null, 2));
  console.log(`UNIFIED_UI_AUDIT ${summary.status} assertions=${summary.assertions} screenshots=${summary.screenshots.length} console_errors=${summary.console_errors.length} page_errors=${summary.page_errors.length} http_errors=${summary.unexpected_http_errors.length}`);
  if (summary.status !== 'PASS') console.error(summary.error);
  else console.log(JSON.stringify({ downloads: summary.downloads, mode_switch: summary.mode_switch, cost_rates: summary.cost_rates, route_redirects: summary.route_redirects }, null, 2));
}
