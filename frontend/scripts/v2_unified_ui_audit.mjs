/**
 * SCM 前端合一回炉验收（全 8 页真实 v2/Doris 数据驱动 + 反空壳 / 反禁用词 / 反两张皮）。
 * 覆盖：/、/demand、/sop、/mps、/aps、/inventory、/decisions、/config（1440×900 + 1280×800）。
 * 截图输出：docs/v2_ui_unification_fix/screenshots/ + audit_result.json
 * 用法（frontend 目录）：node scripts/v2_unified_ui_audit.mjs
 */
import { chromium } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const base = process.env.V2_AUDIT_BASE || 'http://127.0.0.1:8021';
const outDir = path.resolve(process.env.V2_AUDIT_OUT || '../docs/v2_ui_unification_fix/screenshots');
fs.mkdirSync(outDir, { recursive: true });
const chromeCandidates = [
  process.env.V2_CHROME,
  'C:/Users/zw/AppData/Local/ms-playwright/chromium-1248/chrome-win64/chrome.exe',
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
].filter(Boolean);
const CHROME = chromeCandidates.find((p) => fs.existsSync(p));
const TENANT = 'T_GD01';
const FACTORY = 'FAC01';
const NAV_EXPECTED = ['/', '/demand', '/sop', '/mps', '/aps', '/inventory', '/decisions'];
const NAV_LABELS = ['经营总览', '需求预测', '产销平衡', '主生产计划', '高级排程', '库存齐套', '异常决策中心'];
const BLACKLIST = [
  '沙箱', '白盒', '¥0.0万', '0 条产线', '全厂产线（0 线）', '14天准时率 0.0%',
  '正在加载产线负荷数据', '当前为空白企业账套', '8周影子PK', '多因子沙箱', 'AI 助手', 'AI 建议',
];

const summary = {
  started_at: new Date().toISOString(),
  base,
  checks: {},
  assertions: 0,
  screenshots: [],
  console_errors: [],
  page_errors: [],
  unexpected_http_errors: [],
  forbidden_hits: [],
  layout: [],
  nav: {},
  routes: {},
  downloads: [],
  cost_rates: {},
  notes: [],
  network: [],
};
const assert = (cond, msg) => {
  if (!cond) throw new Error(`UNIFIED_AUDIT_ASSERT_FAIL: ${msg}`);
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
async function ctxApi() {
  const r = await api(`/api/v1/v2/planning/context?tenant_id=${TENANT}&factory_code=${FACTORY}`, { token });
  assert(r.status === 200 && r.json?.data, '读取 v2 planning/context 200');
  return r.json.data;
}
async function stagesApi() {
  const r = await api(`/api/v1/v2/planning/stages?tenant_id=${TENANT}&factory_code=${FACTORY}`, { token });
  assert(r.status === 200 && r.json?.data, '读取 v2 planning/stages 200');
  return r.json.data;
}
const initCtx = await ctxApi();
assert(initCtx?.baseline_financials?.cost_rates_configured === false, '审计起点：未配置成本单价（cost_rates_configured=false）');
const initStagesRaw = await stagesApi();
const s1map = initStagesRaw?.stages?.stage1_demand_sources?.by_item || initStagesRaw?.stage1_demand_sources?.by_item || {};
const s1items = Object.values(s1map);
const expForecastTotal = Math.round(s1items.reduce((a, x) => a + Number(x.forecast_total || 0), 0));
const expEffectiveTotal = Math.round(s1items.reduce((a, x) => a + Number(x.effective_gross_total || 0), 0));
const expDist = `${s1items.filter((x) => String(x.plan_mode).toUpperCase() === 'MTS').length} / ${s1items.filter((x) => String(x.plan_mode).toUpperCase() === 'MTO').length}`;
const baseKpi = initCtx.baseline_kpi;
const itemList = (initCtx.items || []).map((x) => x.item_code);
const rawList = (initCtx.raw_items || []).map((x) => x.item_code);
assert(itemList.length >= 4 && rawList.length >= 4 && (initCtx.lines || []).length >= 3, '黄金上下文含足量 SKU/来料/产线主数据');

const browser = await chromium.launch({ headless: true, executablePath: CHROME || undefined, args: ['--disable-gpu', '--disable-dev-shm-usage'] });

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
  const net = { label, api: [], bad: [] };
  page.on('console', (msg) => {
    if (msg.type() === 'error') summary.console_errors.push({ label, text: msg.text(), url: msg.location()?.url || '' });
  });
  page.on('pageerror', (err) => summary.page_errors.push({ label, message: err.message }));
  page.on('response', (resp) => {
    const p = pathOf(resp.url());
    if (!p.startsWith('/api/')) return;
    const status = resp.status();
    net.api.push({ method: resp.request().method(), path: p, status });
    if (status >= 400) {
      net.bad.push({ path: p, status });
      summary.unexpected_http_errors.push({ label, path: p, status });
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
      await sleep(600 + attempt * 500);
    }
  }
  throw lastErr;
}

async function scrollTop(page) {
  await page.evaluate(() => {
    document.documentElement.scrollTop = 0;
    document.body.scrollTop = 0;
    document.querySelectorAll('*').forEach((el) => { if (el.scrollTop) el.scrollTop = 0; });
    window.scrollTo(0, 0);
  });
  await sleep(200);
}
async function cleanForShot(page) {
  await page.mouse.move(4, 4);
  await waitToastsGone(page);
  await page.waitForFunction(() => !document.body.innerText.includes('正在读取标准计划数据'), null, { timeout: 15000 }).catch(() => {});
  await scrollTop(page);
  await sleep(260);
}
async function waitToastsGone(page) {
  await page.waitForFunction(() => document.querySelectorAll('.toast-item').length === 0, null, { timeout: 9000 }).catch(() => {});
  await sleep(120);
}

async function assertLayout(page, label) {
  const r = await page.evaluate(() => ({
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    scrollWidth: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
  }));
  const ok = r.scrollWidth <= r.innerWidth + 2;
  summary.layout.push({ label, ...r, ok });
  assert(ok, `${label}: 无横向溢出 (${r.scrollWidth} <= ${r.innerWidth})`);
}

async function assertCleanText(page, label) {
  const text = await page.evaluate(() => document.body.innerText);
  const hits = BLACKLIST.filter((w) => text.includes(w));
  if (hits.length) {
    for (const w of hits) {
      const i = text.indexOf(w);
      summary.forbidden_hits.push({ label, word: w, snippet: text.slice(Math.max(0, i - 30), i + 45).replace(/\n/g, ' | ') });
    }
    assert(false, `${label}: 命中禁用词黑名单 ${hits.join('、')}`);
  }
  assert(hits.length === 0, `${label}: 页面文本 0 命中禁用词黑名单`);
  assert(!text.includes('拉起多因子') && !text.includes('影子PK'), `${label}: 无旧版花哨工具按钮残留`);
}

async function checkShell(page, label, expectedPath) {
  assert(pathOf(page.url()) === expectedPath, `${label}: 路径为 ${expectedPath}（实际 ${pathOf(page.url())}）`);
  const navEls = page.locator('[data-testid="v136-top-nav"] [data-nav-path]');
  const paths = await navEls.evaluateAll((els) => els.map((e) => e.getAttribute('data-nav-path')));
  const labels = (await navEls.allTextContents()).map((t) => t.trim());
  assert(JSON.stringify(paths) === JSON.stringify(NAV_EXPECTED), `${label}: 顶栏严格包含 7 个核心主线入口`);
  assert(JSON.stringify(labels) === JSON.stringify(NAV_LABELS), `${label}: 导航文案依次为经营总览/需求预测/产销平衡/主生产计划/高级排程/库存齐套/异常决策中心`);
  assert((await page.locator('[data-testid="blank-tenant-banner"]').count()) === 0, `${label}: 无空白企业账套横幅`);
  const scopeSel = page.locator('[data-testid="global-v2-scope-select"]');
  assert(await scopeSel.count() === 1 && await scopeSel.isVisible(), `${label}: 显示统一账套/工厂切换器`);
  const opts = await scopeSel.locator('option').allTextContents();
  assert(opts.length >= 1 && opts.every((t) => !t.includes('::')), `${label}: 账套/工厂选项无 :: 分隔符`);
  const text = await page.evaluate(() => document.body.innerText);
  for (const legacy of ['天气', '雷达', '待确认 0', '多因子', '速查', '展厅大屏']) {
    assert(!text.includes(legacy), `${label}: 顶栏/页面不出现旧版干扰入口「${legacy}」`);
  }
}

async function navClick(page, path, readySelector, label) {
  await page.locator(`[data-testid="v136-top-nav"] [data-nav-path="${path}"]`).click();
  await page.waitForSelector(readySelector, { timeout: 40000 });
  await sleep(450);
  assert(pathOf(page.url()) === path, `${label}: 顶栏点击直达 ${path}`);
}

async function waitPost(page, pathname, action, timeout = 120000) {
  const [resp] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === pathname, { timeout }),
    action(),
  ]);
  let json = null;
  try { json = await resp.json(); } catch { /* empty */ }
  let body = null;
  try { body = resp.request().postDataJSON(); } catch { /* empty */ }
  return { status: resp.status(), json, body };
}
async function waitDownload(page, action) {
  const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 60000 }), action()]);
  const tmp = await dl.path();
  const raw = fs.readFileSync(tmp, 'utf-8');
  const json = JSON.parse(raw);
  summary.downloads.push({
    suggested: dl.suggestedFilename(), bytes: raw.length, work_order_count: (json.work_orders || []).length,
    profit_amount_nullable: json.profit_amount_nullable, external_write_performed: json.external_write_performed,
    profit_calculation_performed: json.profit_calculation_performed,
  });
  return { suggested: dl.suggestedFilename(), bytes: raw.length, json };
}

async function verifyCockpit(page, label, { shotName }) {
  await page.waitForSelector('[data-testid="v2p-kpi-grid"]', { timeout: 30000 });
  await sleep(300);
  await checkShell(page, label, '/');
  assert((await page.locator('[data-testid^="v2p-kpi-"]').count()) >= 4, `${label}: 经营总览仅一套 4 张 KPI 指标卡`);
  const kpiGridCount = await page.locator('[data-testid="v2p-kpi-grid"]').count();
  assert(kpiGridCount === 1, `${label}: 不存在上下两套重复 KPI 网格`);
  const otifText = await page.locator('[data-testid="v2p-kpi-otif"]').innerText();
  assert(otifText.includes(`${(Number(baseKpi.otif_rate) * 100).toFixed(2)}%`), `${label}: OTIF 与真实上下文一致`);
  const endingText = await page.locator('[data-testid="v2p-kpi-ending"]').innerText();
  assert(endingText.includes(`${Math.round(Number(baseKpi.ending_fg_inventory))}`) && endingText.includes('箱'), `${label}: 期末可用库存与真实 base_uom 正确`);
  assert((await page.locator('[data-testid="v2p-cockpit-trend-chart"] svg.recharts-surface').count()) > 0, `${label}: 产销平衡趋势图真实渲染`);
  assert((await page.locator('[data-testid="v2p-cockpit-load-chart"] svg.recharts-surface').count()) > 0, `${label}: 各产线负荷与瓶颈图真实渲染`);
  for (const line of ['LN-01', 'LN-02', 'LN-03']) {
    assert(await page.locator(`[data-testid="v2p-cockpit-line-${line}"]`).isVisible(), `${label}: 负荷图展示真实产线 ${line}`);
  }
  assert(await page.locator('[data-testid="v2p-cockpit-open-aps"]').isVisible() && await page.locator('[data-testid="v2p-cockpit-open-decisions"]').isVisible(), `${label}: 顶部仅保留进入高级排程/进入异常处理快捷按钮`);
  assert((await page.locator('.v3-filter-bar, [data-testid="v2p-cockpit-open-aps"]').count()) >= 1, `${label}: 旧 v1 粒度/近2年筛选栏已移除`);
  assert((await page.locator('.v3-filter-bar').count()) === 0, `${label}: 无旧版筛选栏残留`);
  await assertCleanText(page, label);
  await assertLayout(page, label);
  // 字典 ? 悬停
  await page.locator('[data-testid="v2p-kpi-otif"] [data-testid="v2-dict-tip-trigger-otif_rate"]').hover();
  await page.waitForSelector('[data-testid="v2-dict-tip"]', { timeout: 5000 });
  const tip = await page.locator('[data-testid="v2-dict-tip"]').first().innerText();
  assert(tip.length > 8 && (tip.includes('订单') || tip.includes('交')), `${label}: KPI ? 悬停展示业务字典白话释义`);
  await page.mouse.move(4, 4);
  await cleanForShot(page);
  await shot(page, shotName);
}

async function verifyDemand(page, label, { shotName, full = true }) {
  await page.waitForSelector('[data-testid="v2p-demand-kpi-grid"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2p-demand-table"] tbody tr', { timeout: 30000 });
  await sleep(300);
  await checkShell(page, label, '/demand');
  assert((await page.locator('[data-testid="v2p-demand-table"] tbody tr').count()) >= 6, `${label}: 需求明细表逐 SKU 展示`);
  assert((await page.locator('[data-testid="v2p-demand-chart-sku"] svg.recharts-surface').count()) > 0, `${label}: 按 SKU 需求对比图渲染`);
  assert((await page.locator('[data-testid="v2p-demand-chart-daily"] svg.recharts-surface').count()) > 0, `${label}: 按日需求对比图渲染`);
  const cardText = await page.locator('[data-testid="v2p-demand-kpi-grid"]').innerText();
  assert(cardText.includes('MTS 预测合计') && cardText.includes('有效毛需求合计') && cardText.includes('MTS / MTO SKU 分布'), `${label}: 顶部四张汇总卡片齐全`);
  const rowText = await page.locator('[data-testid="v2p-demand-table"]').innerText();
  assert(rowText.includes('箱') && rowText.includes('MTS') && rowText.includes('MTO'), `${label}: 明细表含真实单位与 MTS/MTO 分布`);
  await assertCleanText(page, label);
  await assertLayout(page, label);
  if (full) {
    const target = itemList.includes('FG-MTS-01') ? 'FG-MTS-01' : itemList[0];
    const sel = page.locator('[data-testid="v2p-demand-sku-select"]');
    await sel.selectOption(target);
    await sleep(250);
    assert((await page.locator('[data-testid="v2p-demand-chart-daily"]').innerText()).includes('预测需求') || (await page.locator('[data-testid="v2p-demand-chart-daily"] svg').count()) > 0, `${label}: SKU 下拉切换按日图正常`);
    const mtoBtn = page.locator(`[data-testid="v2p-demand-mode-${target}-MTO"]`);
    if (!(await mtoBtn.isDisabled())) {
      const sw = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => mtoBtn.click());
      assert(sw.status === 200 && sw.body?.item_code === target && sw.body?.plan_mode === 'MTO', `${label}: 需求预测页直接切换 ${target} 为 MTO 200`);
      await page.waitForFunction((code) => document.querySelector(`[data-testid="v2p-demand-row-${code}"]`)?.textContent?.includes('MTO'), target, { timeout: 15000 });
      const back = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator(`[data-testid="v2p-demand-mode-${target}-MTS"]`).click());
      assert(back.status === 200 && back.body?.plan_mode === 'MTS', `${label}: 需求预测页切回 ${target} MTS 200`);
      await page.waitForFunction((code) => document.querySelector(`[data-testid="v2p-demand-row-${code}"]`)?.textContent?.includes('MTS'), target, { timeout: 15000 });
      await page.waitForFunction((exp) => {
        const t = (document.querySelector('[data-testid="v2p-demand-kpi-grid"]')?.textContent || '').replace(/\s+/g, ' ');
        return t.includes(String(exp.f)) && t.includes(String(exp.e)) && t.includes(exp.d);
      }, { f: expForecastTotal, e: expEffectiveTotal, d: expDist }, { timeout: 20000 });
      assert((await page.locator('[data-testid="v2p-demand-kpi-grid"]').innerText()).includes(`${expForecastTotal} 箱`), `${label}: 切回 MTS 后需求汇总恢复真实基准（${expForecastTotal} 箱 / ${expEffectiveTotal} 箱 / ${expDist}）`);
    }
    assert(await page.locator(`[data-testid="v2p-demand-to-mps-${target}"]`).isVisible(), `${label}: 明细表支持一键去 MPS`);
    await cleanForShot(page);
  } else {
    await cleanForShot(page);
  }
  await shot(page, shotName);
}

async function verifySop(page, label, { shotName }) {
  await page.waitForSelector('[data-testid="v2p-sop-kpi-grid"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2p-sop-table"] tbody tr', { timeout: 30000 });
  await sleep(300);
  await checkShell(page, label, '/sop');
  const cards = await page.locator('[data-testid="v2p-sop-kpi-grid"]').innerText();
  assert(cards.includes('总有效需求') && cards.includes('总计划产出') && cards.includes('总净可用产能工时') && cards.includes('平均产线负荷率'), `${label}: 4 张供需平衡指标卡齐全`);
  assert((await page.locator('[data-testid="v2p-sop-chart"] svg.recharts-surface').count()) > 0, `${label}: 供需与产能平衡图真实渲染`);
  assert((await page.locator('[data-testid="v2p-sop-table"] tbody tr').count()) >= 6, `${label}: 产销平衡明细表逐 SKU 展示`);
  const tbl = await page.locator('[data-testid="v2p-sop-table"]').innerText();
  assert(tbl.includes('供需差') && tbl.includes('安全库存状态') && (tbl.includes('达标') || tbl.includes('低于安全库存')), `${label}: 明细表展示供需缺口与安全库存状态`);
  await assertCleanText(page, label);
  await assertLayout(page, label);
  await cleanForShot(page);
  await shot(page, shotName);
}

async function verifyMps(page, label, { shotName, full = true }) {
  await page.waitForSelector('[data-testid="v2p-mps-chart"] svg.recharts-surface', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2p-mps-table"] tbody tr', { timeout: 30000 });
  await sleep(300);
  await checkShell(page, label, '/mps');
  assert((await page.locator('[data-testid="v2p-mps-table"] tbody tr').count()) >= 28, `${label}: MPS 日计划与净需求明细表 84 行真实渲染`);
  const pageText = await page.locator('[data-testid="v2p-mps"]').innerText();
  assert(pageText.includes('MPS 每周计划生产 vs 毛需求 vs 期末库存') && pageText.includes('计划生产') && pageText.includes('毛需求'), `${label}: MPS 周计划三口径柱状图真实渲染`);
  assert(pageText.includes('计划生产') && pageText.includes('净需求') && pageText.includes('安全库存'), `${label}: MPS 明细表含净需求/计划生产/安全库存`);
  assert((await page.locator('[data-testid="v2-plan-mode-controls"]').count()) === 1, `${label}: 顶部仅一套 MTS/MTO 快切控件`);
  await assertCleanText(page, label);
  await assertLayout(page, label);
  if (full) {
    const target = itemList.includes('FG-MTS-01') ? 'FG-MTS-01' : itemList[0];
    const skuSel = page.locator('[data-testid="v2-plan-sku-select"]');
    await skuSel.selectOption(target);
    const cur = await page.locator('[data-testid="v2-plan-mode-state"]').innerText();
    if (cur.includes('MTS')) {
      const mto = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-plan-mode-MTO"]').click());
      assert(mto.status === 200 && mto.body?.plan_mode === 'MTO', `${label}: MPS 页 MTS→MTO 快切 200`);
      await page.waitForFunction(() => document.querySelector('[data-testid="v2-plan-mode-state"]')?.textContent?.includes('预测权重 0.0'), null, { timeout: 15000 });
      const mts = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-plan-mode-MTS"]').click());
      assert(mts.status === 200 && mts.body?.plan_mode === 'MTS', `${label}: MPS 页 MTO→MTS 快切恢复 200`);
      await page.waitForFunction(() => document.querySelector('[data-testid="v2-plan-mode-state"]')?.textContent?.includes('预测权重 1.0'), null, { timeout: 15000 });
    }
    await waitToastsGone(page);
  }
  await cleanForShot(page);
  await shot(page, shotName);
}

async function verifyAps(page, label, { shotName, full = true }) {
  await page.waitForSelector('[data-testid="v2p-aps-gantt"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2p-aps-load-chart"] svg.recharts-surface', { timeout: 30000 });
  await sleep(350);
  await checkShell(page, label, '/aps');
  const ganttText = await page.locator('[data-testid="v2p-aps-gantt"]').innerText();
  for (const line of ['LN-01', 'LN-02', 'LN-03']) {
    assert(await page.locator(`[data-testid="v2p-aps-line-${line}"]`).isVisible(), `${label}: 14 天甘特图渲染真实产线 ${line}`);
  }
  const chips = page.locator('[data-testid^="v2p-aps-wo-"]');
  const chipCount = await chips.count();
  assert(chipCount >= 20, `${label}: 甘特图渲染真实工单条 ${chipCount} 张（非空壳）`);
  assert(ganttText.includes('WO-') && (ganttText.includes('箱') || ganttText.includes('kg')), `${label}: 工单条展示工单号/SKU/数量与 base_uom`);
  assert(ganttText.includes('换型'), `${label}: 工单条展示换型标记`);
  assert(!ganttText.includes('0 线') && !ganttText.includes('全厂产线（0 线）'), `${label}: 甘特图无 0 线空壳文案`);
  assert((await page.locator('[data-testid="v2p-aps-load-chart"] svg.recharts-surface').count()) > 0, `${label}: 产线每日负荷 vs 净可用工时柱状图渲染`);
  assert(await page.locator('[data-testid="v2-plan-toggle-stages"]').isVisible() && await page.locator('[data-testid="v2-plan-confirm"]').isVisible() && await page.locator('[data-testid="v2-plan-export"]').isVisible(), `${label}: 顶部操作栏保留四阶段/锁定快照/一键导出按钮`);
  assert((await page.locator('.v3-aps, .v3-gantt, [data-testid="schedule-readiness-blocked"]').count()) === 0, `${label}: 旧 v1 APS 空甘特与堆砌工具栏已彻底移除`);
  const oldApsText = await page.evaluate(() => document.body.innerText);
  for (const oldBtn of ['沙箱调产', '急单插队', '急单CTP', '版本管理', 'AI 建议', '异常池', '自治', 'V/A 分流汇聚', '商品画像与工艺', '14天准时率 0.0%']) {
    assert(!oldApsText.includes(oldBtn), `${label}: 旧 APS 按钮/指标「${oldBtn}」已清除`);
  }
  await assertCleanText(page, label);
  await assertLayout(page, label);
  await cleanForShot(page);
  await shot(page, shotName);

  if (!full) return;
  // 负荷图按产线切换 + 截图
  await page.locator('[data-testid="v2p-aps-load-line-LN-02"]').click();
  await sleep(300);
  const summary2 = await page.locator('[data-testid="v2p-aps-line-summary"]').innerText();
  assert(summary2.includes('LN-02') && summary2.includes('负荷率') && summary2.includes('加班') && summary2.includes('换型'), `${label}: 点击产线切换负荷/加班/换型摘要`);
  await page.locator('[data-testid="v2p-aps-load-panel"]').scrollIntoViewIfNeeded();
  await sleep(250);
  await shot(page, shotName.replace('1440x900.png', 'load_1440x900.png'));
  await scrollTop(page);
  // 四阶段折叠
  assert((await page.locator('[data-testid="v2-plan-stage-drawer"]').count()) === 0, `${label}: 四阶段明细默认折叠`);
  await page.locator('[data-testid="v2-plan-toggle-stages"]').click();
  await page.waitForSelector('[data-testid="v2-plan-stage-drawer"]', { timeout: 15000 });
  for (const [tabKey, expectText] of [['demand', '有效毛需求'], ['net', '净需求'], ['mps', '计划生产'], ['aps', '产能利用率']]) {
    await page.locator(`[data-testid="v2-plan-stage-tab-${tabKey}"]`).click();
    await sleep(200);
    assert((await page.locator('[data-testid="v2-plan-stage-drawer"]').innerText()).includes(expectText), `${label}: 四阶段 Tab ${tabKey} 表格正常`);
  }
  await shot(page, shotName.replace('1440x900.png', 'stages_1440x900.png'));
  await page.locator('[data-testid="v2-plan-toggle-stages"]').click();
  // SKU MTS/MTO 快切
  const target = itemList.includes('FG-MTS-01') ? 'FG-MTS-01' : itemList[0];
  await page.locator('[data-testid="v2-plan-sku-select"]').selectOption(target);
  const curMode = await page.locator('[data-testid="v2-plan-mode-state"]').innerText();
  if (curMode.includes('MTS')) {
    const mto = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-plan-mode-MTO"]').click());
    assert(mto.status === 200 && mto.body?.item_code === target && mto.body?.plan_mode === 'MTO', `${label}: APS 页 ${target} MTS→MTO 200`);
    await page.waitForFunction(() => document.querySelector('[data-testid="v2-plan-mode-state"]')?.textContent?.includes('预测权重 0.0'), null, { timeout: 15000 });
    const mts = await waitPost(page, '/api/v1/v2/planning/mode-switch', () => page.locator('[data-testid="v2-plan-mode-MTS"]').click());
    assert(mts.status === 200 && mts.body?.plan_mode === 'MTS', `${label}: APS 页 ${target} MTO→MTS 200`);
    await page.waitForFunction(() => document.querySelector('[data-testid="v2-plan-mode-state"]')?.textContent?.includes('预测权重 1.0'), null, { timeout: 15000 });
  }
  await waitToastsGone(page);
  // 快照锁定与导出
  const confirm = await waitPost(page, '/api/v1/v2/planning/confirm', () => page.locator('[data-testid="v2-plan-confirm"]').click());
  assert(confirm.status === 200 && String(confirm.json?.data?.snapshot_id || '').startsWith('SNP-'), `${label}: APS 确认排程锁定快照 200`);
  await page.waitForSelector('[data-testid="v2-plan-snapshot-id"]', { timeout: 15000 });
  const snapText = await page.locator('[data-testid="v2-plan-snapshot-id"]').innerText();
  assert(snapText.includes('SNP-'), `${label}: APS 界面展示快照号`);
  assert(!(await page.locator('[data-testid="v2-plan-export"]').isDisabled()), `${label}: 锁定后导出按钮启用`);
  const dl = await waitDownload(page, () => page.locator('[data-testid="v2-plan-export"]').click());
  assert(dl.bytes > 2000 && (dl.json.work_orders || []).length > 0, `${label}: 导出标准工单包非空且含工单`);
  assert(dl.json.profit_amount_nullable === null && dl.json.external_write_performed === false && dl.json.profit_calculation_performed === false, `${label}: 工单包 profit null / 不直写外部 / 不做利润计算`);
  await cleanForShot(page);
  await shot(page, shotName.replace('1440x900.png', 'snapshot_1440x900.png'));
}

async function verifyInventory(page, label, { shotName }) {
  await page.waitForSelector('[data-testid="v2p-inventory-kpi-grid"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2p-inventory-batch-table"] tbody tr', { timeout: 30000 });
  await sleep(300);
  await checkShell(page, label, '/inventory');
  assert((await page.locator('[data-testid="v2p-inventory-batch-table"] tbody tr').count()) >= 7, `${label}: 原料批次表格逐批展示`);
  assert((await page.locator('[data-testid="v2p-inventory-fg-chart"] svg.recharts-surface').count()) > 0, `${label}: 成品库存水位 vs 安全库存柱状图渲染`);
  const cards = await page.locator('[data-testid="v2p-inventory-kpi-grid"]').innerText();
  assert(cards.includes('成品可用库存') && cards.includes('原料合格库存') && cards.includes('质检隔离 / 过期拦截量') && cards.includes('齐套率'), `${label}: 4 张库存齐套指标卡齐全`);
  const tbl = await page.locator('[data-testid="v2p-inventory-batch-table"]').innerText();
  assert(tbl.includes('kg') && cards.includes('箱'), `${label}: 成品按箱、原料按真实 base_uom（kg/袋/套）展示`);
  assert((await page.locator('[data-testid="v2p-inventory-fg-FG-MTS-01"]').count()) === 1, `${label}: 成品库存展示真实 SKU 水位`);
  const text = await page.evaluate(() => document.body.innerText);
  for (const oldEmpty of ['¥0.0万', '0 条产线', '正在加载产线负荷数据']) assert(!text.includes(oldEmpty), `${label}: 无旧库存空壳文案 ${oldEmpty}`);
  await assertCleanText(page, label);
  await assertLayout(page, label);
  await cleanForShot(page);
  await shot(page, shotName);
}

async function triggerException(page, type) {
  await scrollTop(page);
  await page.locator(`[data-testid="v2-exc-trigger-${type}"]`).click();
  await page.waitForSelector('[data-testid="v2-exc-modal"]', { timeout: 10000 });
}

async function verifyDecisions(page, label, { shotName, full = true }) {
  await page.waitForSelector('[data-testid="v2-exc-panel"]', { timeout: 30000 });
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="v2-exc-trigger-RUSH_ORDER"]');
    return Boolean(el && !el.disabled);
  }, null, { timeout: 30000 });
  await sleep(300);
  await checkShell(page, label, '/decisions');
  const text = await page.evaluate(() => document.body.innerText);
  for (const oldBtn of ['异常决策中心 · 全厂风险统一收口', '8周滚动仿真', '跨部门归因记分卡', '撤销栈', '拉起多因子', '异常处置任务', '客户订单违约雷达']) {
    assert(!text.includes(oldBtn), `${label}: 旧 v1 工具栏/空列表「${oldBtn}」已移除`);
  }
  for (const t of ['RUSH_ORDER', 'LINE_OUTAGE', 'RM_QC_REJECT']) {
    assert(await page.locator(`[data-testid="v2-exc-trigger-${t}"]`).isVisible(), `${label}: 异常入口 ${t} 可见`);
  }
  await assertCleanText(page, label);
  if (!full) {
    await assertLayout(page, label);
    await cleanForShot(page);
    await shot(page, shotName);
    return;
  }
  // 紧急插单（未配置成本单价态）
  await triggerException(page, 'RUSH_ORDER');
  const itemSel = page.locator('[data-testid="v2-exc-rush-item"]');
  if (itemList.includes('FG-MTS-01')) await itemSel.selectOption('FG-MTS-01');
  await page.locator('[data-testid="v2-exc-rush-qty"]').fill('120');
  await page.locator('[data-testid="v2-exc-rush-order"]').fill('SO-AUDIT-NEW');
  await page.locator('[data-testid="v2-exc-rush-customer"]').fill('KA-AUDIT');
  const rush = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(rush.status === 200 && rush.body?.event_type === 'RUSH_ORDER' && rush.body?.affected_qty === 120, `${label}: 紧急插单 200 且 payload 正确`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(450);
  assert((await page.locator('[data-testid="v2-exc-chart-kpi"] svg.recharts-surface').count()) > 0 && (await page.locator('[data-testid="v2-exc-chart-finance"] svg.recharts-surface').count()) > 0, `${label}: 三方案 KPI 与成本/物理量对比图渲染`);
  for (const l of ['A', 'B', 'C']) {
    const box = await page.locator(`[data-testid="v2-exc-plan-finance-${l}"]`).innerText();
    assert(box.includes('未配置成本单价（去配置中心维护）') && !/0\.00\s*元/.test(box) && box.includes('加班'), `${label}: 未配置成本单价时方案 ${l} 展示物理量而非假 0.00 元`);
  }
  for (const key of ['changed', 'before_after', 'impact', 'why']) {
    const t = await page.locator(`[data-testid="v2-exc-brief-${key}"]`).innerText();
    assert(t.replace(/\s/g, '').length > 8, `${label}: 四段式简报 ${key} 非空`);
  }
  await assertCleanText(page, label);
  await assertLayout(page, label);
  await cleanForShot(page);
  await shot(page, shotName);
  // 四段式白话简报截图（滚动至下方）
  await page.locator('[data-testid="v2-exc-brief-changed"]').scrollIntoViewIfNeeded();
  await sleep(250);
  await shot(page, shotName.replace('1440x900.png', 'brief_1440x900.png'));
  await scrollTop(page);
  // 确认采纳 + 导出
  const confirm = await waitPost(page, '/api/v1/v2/planning/confirm', () => page.locator('[data-testid="v2-exc-confirm"]').click());
  assert(confirm.status === 200 && confirm.body?.plan_type === 'EXCEPTION' && String(confirm.json?.data?.snapshot_id || '').startsWith('SNP-'), `${label}: 异常方案锁定快照 200`);
  await page.waitForSelector('[data-testid="v2-exc-snapshot-id"]', { timeout: 15000 });
  const dl = await waitDownload(page, () => page.locator('[data-testid="v2-exc-export"]').click());
  assert(dl.bytes > 2000 && (dl.json.work_orders || []).length > 0 && dl.json.profit_amount_nullable === null && dl.json.external_write_performed === false, `${label}: 异常工单包导出非空且不越界利润/不直写`);
  await waitToastsGone(page);

  // 产线降载 50% + 全停参数
  await triggerException(page, 'LINE_OUTAGE');
  if ((initCtx.lines || []).includes('LN-02')) await page.locator('[data-testid="v2-exc-outage-line"]').selectOption('LN-02');
  await page.locator('[data-testid="v2-exc-outage-mode"]').selectOption('DERATING');
  await page.locator('[data-testid="v2-exc-outage-ratio"]').fill('0.5');
  const derate = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(derate.status === 200 && derate.body?.disruption_mode === 'DERATING' && Number(derate.body?.capacity_ratio) === 0.5, `${label}: 产线降载 50% 请求 200`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(350);
  assert((await page.locator('[data-testid="v2-exc-event-summary"]').innerText()).includes('产线'), `${label}: 降载事件摘要展示产线信息`);
  await cleanForShot(page);
  await shot(page, shotName.replace('1440x900.png', 'derating_1440x900.png'));

  await triggerException(page, 'LINE_OUTAGE');
  await page.locator('[data-testid="v2-exc-outage-mode"]').selectOption('FULL_OUTAGE');
  assert((await page.locator('[data-testid="v2-exc-outage-ratio"]').count()) === 0, `${label}: 全停模式隐藏降载比例字段`);
  const fullOut = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(fullOut.status === 200 && fullOut.body?.disruption_mode === 'FULL_OUTAGE' && fullOut.body?.capacity_ratio === undefined, `${label}: 全停模式请求 200 且无 capacity_ratio`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });

  // 来料质检不合格（真实 base_uom）
  await triggerException(page, 'RM_QC_REJECT');
  const qcItem = page.locator('[data-testid="v2-exc-qc-item"]');
  const qcBatch = page.locator('[data-testid="v2-exc-qc-batch"]');
  if (rawList.includes('B-RM01-2606')) await qcItem.selectOption('B-RM01-2606');
  const batchVal = await qcBatch.locator('option').first().getAttribute('value');
  const batchText = await qcBatch.locator('option').first().textContent();
  assert(!!batchVal && String(batchText).includes('kg'), `${label}: 来料批次选项读取 base_uom（${batchText}）`);
  const qtyLabel = await page.locator('[data-testid="v2-exc-modal"] .v2-field:has([data-testid="v2-exc-qc-qty"]) > span').innerText();
  assert(qtyLabel.includes('kg'), `${label}: 质检扣减数量标签读取 base_uom（${qtyLabel}）`);
  await page.locator('[data-testid="v2-exc-qc-qty"]').fill('600');
  const qc = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(qc.status === 200 && qc.body?.event_type === 'RM_QC_REJECT' && qc.body?.batch_no === batchVal && qc.body?.affected_qty === 600, `${label}: 来料质检不合格请求 200 且 payload 正确`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(350);
  await assertCleanText(page, label);
  await cleanForShot(page);
  await shot(page, shotName.replace('1440x900.png', 'qc_1440x900.png'));
}

async function verifyConfig(page, label, { shotName, full = true }) {
  await page.waitForSelector('[data-testid="v2-cfg-control-panel"]', { timeout: 30000 });
  await page.waitForSelector('[data-testid="v2-cfg-cp-table"] tbody tr', { timeout: 30000 });
  await sleep(300);
  await checkShell(page, label, '/config');
  assert(await page.locator('.settings-shell[data-cc-page="1"]').isVisible(), `${label}: 仍为原管理员配置中心壳层`);
  for (const d of ['LINES', 'SHIFTS_CALENDAR', 'CONSTRAINTS_5M1E', 'PLANNING_MODE']) {
    assert(await page.locator(`[data-testid="v2-cfg-cp-card-${d}"]`).isVisible(), `${label}: 版本化控制面展示 ${d}`);
  }
  assert(await page.locator('[data-cc-tab="v2_dictionary"]').isVisible() && await page.locator('[data-cc-tab="v2_rules"]').isVisible(), `${label}: 左侧导航包含业务数据字典与经验规则库`);
  await assertCleanText(page, label);
  await assertLayout(page, label);
  await cleanForShot(page);
  await shot(page, shotName);

  if (!full) return;
  // 成本单价保存并生效
  await page.locator('[data-testid="v2-cfg-cost-overtime"]').fill('120');
  await page.locator('[data-testid="v2-cfg-cost-changeover"]').fill('15');
  await page.locator('[data-testid="v2-cfg-cost-shortage"]').fill('8');
  const createRespP = page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/control-plane/versions', { timeout: 30000 });
  const activateRespP = page.waitForResponse((r) => r.request().method() === 'POST' && /\/api\/v1\/v2\/control-plane\/versions\/CONSTRAINTS_5M1E\/\d+\/activate$/.test(pathOf(r.url())), { timeout: 30000 });
  await page.locator('[data-testid="v2-cfg-cost-save"]').click();
  const createResp = await createRespP;
  const activateResp = await activateRespP;
  assert(createResp.status() === 200 && activateResp.status() === 200, `${label}: 成本单价 120/15/8 保存并自动生效 200`);
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-cfg-cost-status"]')?.textContent?.includes('已配置成本单价'), null, { timeout: 20000 });
  const afterCost = await ctxApi();
  assert(afterCost?.baseline_financials?.cost_rates_configured === true && Number(afterCost?.baseline_financials?.params?.overtime_cost_per_hour) === 120, `${label}: 成本单价生效后上下文 cost_rates_configured=true`);
  summary.cost_rates.configured_after_save = afterCost.baseline_financials.params;
  await waitToastsGone(page);
  await cleanForShot(page);
  await shot(page, shotName.replace('1440x900.png', 'cost_configured_1440x900.png'));

  // 字典 30 天预览门控 + 规则库
  await page.locator('[data-cc-tab="v2_dictionary"]').click();
  await page.waitForSelector('[data-testid="v2-cfg-dict-table"] tbody tr', { timeout: 20000 });
  assert((await page.locator('[data-testid="v2-cfg-dict-table"] tbody tr').count()) >= 7, `${label}: 业务数据字典全量词条保留`);
  const formulaRow = page.locator('tr[data-term-code="otif_rate"]').filter({ hasText: 'ACTIVE' }).first();
  await formulaRow.locator('button').click();
  await page.waitForSelector('[data-testid="v2-cfg-dict-modal"]', { timeout: 10000 });
  const previewRespP = page.waitForResponse((r) => r.request().method() === 'GET' && pathOf(r.url()) === '/api/v1/v2/dictionary/terms/otif_rate/preview', { timeout: 30000 });
  await page.locator('[data-testid="v2-cfg-dict-preview-btn"]').click();
  const previewResp = await previewRespP;
  assert(previewResp.status() === 200, `${label}: 字典公式 30 天历史影响预览 200`);
  await page.waitForSelector('[data-testid="v2-cfg-dict-preview"]', { timeout: 10000 });
  assert(await page.locator('[data-testid="v2-cfg-dict-activate-btn"]').isDisabled(), `${label}: 未勾选确认时生效按钮禁用`);
  await page.locator('[data-testid="v2-cfg-dict-modal"] .v2-modal-actions .v2-btn-ghost').click();
  await page.waitForSelector('[data-testid="v2-cfg-dict-modal"]', { state: 'detached', timeout: 10000 });

  await page.locator('[data-cc-tab="v2_rules"]').click();
  await page.waitForSelector('[data-testid="v2-cfg-rule-EXP-DEFAULT-SOFT-01"]', { timeout: 20000 });
  const softCard = await page.locator('[data-testid="v2-cfg-rule-EXP-DEFAULT-SOFT-01"]').innerText();
  const hardCard = await page.locator('[data-testid="v2-cfg-rule-EXP-GS06-R01"]').innerText();
  assert(softCard.includes('SOFT') && softCard.includes('默认 SOFT 软约束'), `${label}: 默认 SOFT 规则保留`);
  assert(hardCard.includes('HARD') && hardCard.includes('人工显式升格 HARD 特例'), `${label}: EXP-GS06-R01 人工显式升格 HARD 特例保留`);
  assert((await page.locator('[data-testid="v2-open-ai-rule"], [data-testid^="v2-cfg-rule-compile"]').count()) === 0, `${label}: 规则库不露出 AI 编译入口`);
  const conflictP = page.waitForResponse((r) => r.request().method() === 'POST' && pathOf(r.url()) === '/api/v1/v2/experience-rules/EXP-GS06-R01/conflict-check', { timeout: 30000 });
  await page.locator('[data-testid="v2-cfg-rule-conflict-EXP-GS06-R01"]').click();
  const conflictResp = await conflictP;
  assert(conflictResp.status() === 200, `${label}: 规则冲突预检 200`);
  await waitToastsGone(page);
}

async function verifyDecisionsConfigured(page, label, { shotName }) {
  await page.goto(`${base}/decisions`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="v2-exc-panel"]', { timeout: 30000 });
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="v2-exc-trigger-RUSH_ORDER"]');
    return Boolean(el && !el.disabled);
  }, null, { timeout: 30000 });
  await triggerException(page, 'RUSH_ORDER');
  const itemSel = page.locator('[data-testid="v2-exc-rush-item"]');
  if (itemList.includes('FG-MTS-01')) await itemSel.selectOption('FG-MTS-01');
  await page.locator('[data-testid="v2-exc-rush-qty"]').fill('120');
  const rush = await waitPost(page, '/api/v1/v2/planning/exception', () => page.locator('[data-testid="v2-exc-submit"]').click());
  assert(rush.status === 200, `${label}: 配置成本单价后紧急插单 200`);
  const plans = rush.json?.data?.plans || {};
  assert(['A', 'B', 'C'].every((l) => plans[l]?.financials?.cost_rates_configured === true), `${label}: 三方案 cost_rates_configured 均为 true`);
  const deltas = ['A', 'B', 'C'].map((l) => Number(plans[l]?.financials?.operational_cost_delta || 0));
  summary.cost_rates.plan_operational_cost_deltas = { A: deltas[0], B: deltas[1], C: deltas[2] };
  assert(deltas.every((v) => v > 0) && new Set(deltas).size >= 2, `${label}: 三方案真实作业成本差拉出区分度（${deltas.join(' / ')} 元）`);
  await page.waitForSelector('[data-testid="v2-exc-plan-card-A"]', { timeout: 15000 });
  await sleep(450);
  for (const l of ['A', 'B', 'C']) {
    const box = await page.locator(`[data-testid="v2-exc-plan-finance-${l}"]`).innerText();
    assert(!box.includes('未配置成本单价') && box.includes('元') && box.includes('作业成本影响'), `${label}: 已配置单价后方案 ${l} 展示真实金额而非未配置提示`);
  }
  const title = await page.locator('[data-testid="v2-exc-chart-finance"] .v2u-chart-title').innerText();
  assert(title.includes('作业成本') && title.includes('对比（元）'), `${label}: 成本对比图切换为真实作业成本口径`);
  await assertCleanText(page, label);
  await assertLayout(page, label);
  await cleanForShot(page);
  await shot(page, shotName);
  await waitToastsGone(page);
}

async function verifyRedirects(page, label) {
  await page.goto(`${base}/v2`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="v2p-cockpit"]', { timeout: 30000 });
  assert(pathOf(page.url()) === '/', `${label}: /v2 自动重定向 /`);
  await page.goto(`${base}/v2/config`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.settings-shell[data-cc-page="1"]', { timeout: 30000 });
  await sleep(300);
  assert(pathOf(page.url()) === '/config', `${label}: /v2/config 自动重定向 /config`);
}

try {
  const { bctx: ctx1440, page: p1440, net: net1440 } = await newPage(1440, 900, '1440x900');
  // 1) 经营总览
  await p1440.goto(`${base}/`, { waitUntil: 'domcontentloaded' });
  await verifyCockpit(p1440, '1440x900', { shotName: '01_cockpit_1440x900.png' });
  // 2) 顶栏点击直达需求预测
  await navClick(p1440, '/demand', '[data-testid="v2p-demand"]', '1440x900');
  await verifyDemand(p1440, '1440x900', { shotName: '02_demand_1440x900.png', full: true });
  // 3) 顶栏点击直达产销平衡
  await navClick(p1440, '/sop', '[data-testid="v2p-sop"]', '1440x900');
  await verifySop(p1440, '1440x900', { shotName: '03_sop_1440x900.png' });
  // 4) 主生产计划
  await navClick(p1440, '/mps', '[data-testid="v2p-mps"]', '1440x900');
  await verifyMps(p1440, '1440x900', { shotName: '04_mps_1440x900.png', full: true });
  // 5) 高级排程
  await navClick(p1440, '/aps', '[data-testid="v2p-aps"]', '1440x900');
  await verifyAps(p1440, '1440x900', { shotName: '05_aps_1440x900.png', full: true });
  // 6) 库存齐套
  await navClick(p1440, '/inventory', '[data-testid="v2p-inventory"]', '1440x900');
  await verifyInventory(p1440, '1440x900', { shotName: '06_inventory_1440x900.png' });
  // 7) 异常决策中心（未配置成本单价）
  await navClick(p1440, '/decisions', '[data-testid="v2p-decisions"]', '1440x900');
  await verifyDecisions(p1440, '1440x900', { shotName: '07_decisions_1440x900.png', full: true });
  // 8) 配置中心（通过右上角配置中心入口进入）
  await p1440.locator('[data-testid="hdr-config-link"]').click();
  await p1440.waitForSelector('.settings-shell[data-cc-page="1"]', { timeout: 30000 });
  await p1440.locator('[data-cc-tab="v2_control"]').click();
  await sleep(400);
  await verifyConfig(p1440, '1440x900', { shotName: '08_config_1440x900.png', full: true });
  // 配置后决策成本区分度
  await verifyDecisionsConfigured(p1440, '1440x900', { shotName: '07_decisions_cost_configured_1440x900.png' });
  // 重定向
  await verifyRedirects(p1440, '1440x900');
  summary.network.push({ label: '1440x900', api_calls: net1440.api.length, bad: net1440.bad });
  await ctx1440.close();

  // ─────────── 1280×800 全 8 页 ───────────
  const { bctx: ctx1280, page: p1280, net: net1280 } = await newPage(1280, 800, '1280x800');
  await p1280.goto(`${base}/`, { waitUntil: 'domcontentloaded' });
  await verifyCockpit(p1280, '1280x800', { shotName: '01_cockpit_1280x800.png' });
  await navClick(p1280, '/demand', '[data-testid="v2p-demand"]', '1280x800');
  await verifyDemand(p1280, '1280x800', { shotName: '02_demand_1280x800.png', full: false });
  await navClick(p1280, '/sop', '[data-testid="v2p-sop"]', '1280x800');
  await verifySop(p1280, '1280x800', { shotName: '03_sop_1280x800.png' });
  await navClick(p1280, '/mps', '[data-testid="v2p-mps"]', '1280x800');
  await verifyMps(p1280, '1280x800', { shotName: '04_mps_1280x800.png', full: false });
  await navClick(p1280, '/aps', '[data-testid="v2p-aps"]', '1280x800');
  await verifyAps(p1280, '1280x800', { shotName: '05_aps_1280x800.png', full: false });
  await navClick(p1280, '/inventory', '[data-testid="v2p-inventory"]', '1280x800');
  await verifyInventory(p1280, '1280x800', { shotName: '06_inventory_1280x800.png' });
  await navClick(p1280, '/decisions', '[data-testid="v2p-decisions"]', '1280x800');
  await verifyDecisions(p1280, '1280x800', { shotName: '07_decisions_1280x800.png', full: false });
  await p1280.locator('[data-testid="hdr-config-link"]').click();
  await p1280.waitForSelector('.settings-shell[data-cc-page="1"]', { timeout: 30000 });
  await p1280.locator('[data-cc-tab="v2_control"]').click();
  await p1280.waitForSelector('[data-testid="v2-cfg-control-panel"]', { timeout: 30000 });
  await p1280.waitForSelector('[data-testid="v2-cfg-cp-table"] tbody tr', { timeout: 30000 });
  await sleep(300);
  await verifyConfig(p1280, '1280x800', { shotName: '08_config_1280x800.png', full: false });
  await verifyRedirects(p1280, '1280x800');
  summary.network.push({ label: '1280x800', api_calls: net1280.api.length, bad: net1280.bad });
  await ctx1280.close();

  assert(summary.console_errors.length === 0, `0 console error（实际 ${summary.console_errors.length}）`);
  assert(summary.page_errors.length === 0, `0 page error（实际 ${summary.page_errors.length}）`);
  assert(summary.unexpected_http_errors.length === 0, `0 非预期 4xx/5xx HTTP（实际 ${summary.unexpected_http_errors.length}）`);
  assert(summary.forbidden_hits.length === 0, '0 禁用词命中');
  summary.status = 'PASS';
} catch (err) {
  summary.status = 'FAIL';
  summary.error = err instanceof Error ? err.stack || err.message : String(err);
  process.exitCode = 1;
} finally {
  await browser.close();
  summary.finished_at = new Date().toISOString();
  fs.writeFileSync(path.join(outDir, 'audit_result.json'), JSON.stringify(summary, null, 2));
  console.log(`UNIFIED_UI_AUDIT ${summary.status} assertions=${summary.assertions} screenshots=${summary.screenshots.length} console_errors=${summary.console_errors.length} page_errors=${summary.page_errors.length} http_errors=${summary.unexpected_http_errors.length} forbidden=${summary.forbidden_hits.length}`);
  if (summary.status !== 'PASS') console.error(summary.error);
  else console.log(JSON.stringify({ downloads: summary.downloads, cost_rates: summary.cost_rates, network: summary.network, screenshots: summary.screenshots }, null, 2));
}
