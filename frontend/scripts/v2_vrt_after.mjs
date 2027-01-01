/**
 * SCM v2 P2 视觉回归（After）自动脚本：
 * - 桌面 1440x900 / 笔记本 1280x800 各抓取 v2 执行台与配置中心；
 * - 执行台触发 GS-03 紧急插单（FG-MTS-01 / 120 / 2027-01-06 / SO-2611 / CUST-KA-01）验证三方案 + 四段式简报；
 * - 悬停 otif_rate 验证业务数据字典提示；导出标准可执行工单包并校验 JSON 内容；
 * - 配置中心验证业务字典 30 天历史影响试算、AI 规则冲突预检与一键确认生效。
 * 用法：V2_VRT_BASE=http://127.0.0.1:8010 node scripts/v2_vrt_after.mjs
 */
import { chromium } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const base = process.env.V2_VRT_BASE || 'http://127.0.0.1:8010';
const outDir = path.resolve('../docs/v2_p2/vrt');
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

async function newPage(width, height, label) {
  const ctx = await browser.newContext({ viewport: { width, height }, acceptDownloads: true });
  await ctx.addInitScript((tok) => {
    localStorage.setItem('platform_auth_token', tok);
    localStorage.setItem('platform_session_token', tok);
    localStorage.setItem('smart_mfg_token', tok);
  }, token);
  const page = await ctx.newPage();
  page.on('console', (msg) => {
    if (msg.type() === 'error') summary.console_errors.push(`[${label}] ${msg.text()}`);
  });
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

async function checkNoHorizontalOverflow(page, selector, label) {
  const result = await page.evaluate((sel) => {
    const root = document.querySelector(sel);
    if (!root) return { ok: false, reason: 'root not found' };
    const vw = window.innerWidth;
    const bad = [];
    root.querySelectorAll('*').forEach((el) => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && (r.left < -2 || r.right > vw + 2)) {
        bad.push(`${el.tagName}.${String(el.className).slice(0, 30)} left=${Math.round(r.left)} right=${Math.round(r.right)}`);
      }
    });
    return { ok: bad.length === 0, bad: bad.slice(0, 8) };
  }, selector);
  assert(result.ok, `${label}: 无横向溢出/截断 (${JSON.stringify(result.bad || [])})`);
}

async function captureMain(width, height, vpName) {
  const label = `main-${vpName}`;
  const { ctx, page } = await newPage(width, height, label);
  await page.goto(`${base}/v2`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-workbench"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="v2-trigger-RUSH_ORDER"]', { timeout: 15000 });
  await page.waitForTimeout(800);

  // 主屏禁词与极简结构检查
  const bodyText = await page.locator('[data-testid="v2-workbench"]').innerText();
  assert(!/白盒|沙盘|利润计算/.test(bodyText), `${label}: 主屏不含受限词`);
  const oldHeaderVisible = await page.locator('.v136-hdr-wrap').isVisible().catch(() => false);
  assert(!oldHeaderVisible, `${label}: 旧全局导航壳已隐藏`);
  assert((await page.locator('.v2-dict-popover').count()) === 0, `${label}: 主屏无堆叠灰色公式小字`);

  // GS-03 紧急插单：经 UI 触发
  await page.click('[data-testid="v2-trigger-RUSH_ORDER"]');
  await page.waitForSelector('[data-testid="v2-exception-modal"]');
  await page.selectOption('[data-testid="v2-rush-item"]', 'FG-MTS-01');
  await page.fill('[data-testid="v2-rush-qty"]', '120');
  await page.fill('[data-testid="v2-rush-due"]', '2027-01-06');
  await page.fill('[data-testid="v2-rush-order"]', 'SO-2611');
  await page.fill('[data-testid="v2-exception-modal"] input[placeholder="例如 CUST-KA-01"]', 'CUST-KA-01');
  await page.click('[data-testid="v2-exception-submit"]');
  await page.waitForSelector('[data-testid="v2-plan-card-A"]', { timeout: 40000 });
  await page.waitForSelector('[data-testid="v2-plan-card-B"]', { timeout: 10000 });
  await page.waitForSelector('[data-testid="v2-plan-card-C"]', { timeout: 10000 });
  await page.waitForSelector('[data-testid="v2-brief-why"]', { timeout: 10000 });
  await waitToastsGone(page);
  await page.waitForTimeout(300);

  assert((await page.locator('[data-testid="v2-plan-card-A"]').count()) === 1, `${label}: 方案 A 卡片展示`);
  assert((await page.locator('[data-testid="v2-plan-card-B"]').count()) === 1, `${label}: 方案 B 卡片展示`);
  assert((await page.locator('[data-testid="v2-plan-card-C"]').count()) === 1, `${label}: 方案 C 卡片展示`);
  const briefText = await page.locator('.v2-brief-panel').innerText();
  assert(['改动了什么', '前后变化', '造成什么影响', '为什么这么改动'].every((s) => briefText.includes(s)), `${label}: 四段式白话决策简报齐全`);
  const recCount = await page.locator('.v2-rec-pill').count();
  assert(recCount === 1, `${label}: 推荐方案唯一标识`);
  assert((await page.locator('[data-testid="v2-export-package"]').isVisible()), `${label}: 底部一键导出工单包入口可见`);

  // 卡片不重叠且不溢出
  const layout = await page.evaluate(() => {
    const cards = ['A', 'B', 'C'].map((l) => document.querySelector(`[data-testid="v2-plan-card-${l}"]`).getBoundingClientRect());
    const overlap = cards.some((a, i) => cards.some((b, j) => j > i && !(a.right <= b.left + 0.5 || b.right <= a.left + 0.5 || a.bottom <= b.top + 0.5 || b.bottom <= a.top + 0.5)));
    const outOfViewport = cards.some((r) => r.left < -1 || r.right > window.innerWidth + 1);
    return { overlap, outOfViewport, tops: cards.map((r) => Math.round(r.top)), lefts: cards.map((r) => Math.round(r.left)) };
  });
  assert(!layout.overlap, `${label}: 三方案卡片无重叠`);
  assert(!layout.outOfViewport, `${label}: 三方案卡片在视口内`);
  await checkNoHorizontalOverflow(page, '[data-testid="v2-workbench"]', label);

  await scrollMainTop(page);
  await page.waitForTimeout(200);
  await shot(page, `after_main_${vpName}.png`, label);

  // 四段式简报 + 底部导出栏完整视图（滚动主内容区）
  await page.evaluate(() => {
    const m = document.querySelector('#main-content');
    const b = document.querySelector('.v2-brief-panel');
    if (m && b) {
      const top = b.getBoundingClientRect().top - m.getBoundingClientRect().top + m.scrollTop - 14;
      m.scrollTop = top;
    }
  });
  await page.waitForTimeout(350);
  const briefVisible = await page.evaluate(() => {
    const panel = document.querySelector('.v2-brief-panel');
    const exp = document.querySelector('.v2-export-bar');
    if (!panel || !exp) return false;
    const pr = panel.getBoundingClientRect();
    const er = exp.getBoundingClientRect();
    return pr.top >= 0 && er.bottom <= window.innerHeight + 1;
  });
  assert(briefVisible, `${label}: 四段式简报与底部导出栏在滚动后完整可见`);
  await shot(page, `after_main_brief_${vpName}.png`, `${label}-brief`);
  await scrollMainTop(page);
  await page.waitForTimeout(200);

  // 悬停业务数据字典（otif_rate）
  const tipTrigger = page.locator('[data-testid="v2-dict-tip-trigger-otif_rate"]').first();
  await tipTrigger.scrollIntoViewIfNeeded();
  await tipTrigger.hover();
  await page.waitForSelector('[data-testid="v2-dict-tip"]', { timeout: 5000 });
  const tipText = await page.locator('[data-testid="v2-dict-tip"]').innerText();
  assert(tipText.includes('订单满足率') && tipText.length > 20, `${label}: otif_rate 悬停字典提示内容正常`);
  if (vpName === '1440x900') {
    await shot(page, 'after_main_hover_1440x900.png', `${label}-hover`);
    await page.mouse.move(5, 5);
  }

  // 一键导出标准可执行工单包（仅 1440 做深度内容校验）
  if (vpName === '1440x900') {
    await page.mouse.move(5, 5);
    const downloadPromise = page.waitForEvent('download', { timeout: 30000 });
    await page.click('[data-testid="v2-export-package"]');
    const download = await downloadPromise;
    const fname = download.suggestedFilename();
    const tmp = path.join(outDir, '_last_export.json');
    await download.saveAs(tmp);
    const pkg = JSON.parse(fs.readFileSync(tmp, 'utf-8'));
    fs.rmSync(tmp, { force: true });
    assert(fname.endsWith('.json') && fname.includes('方案'), `${label}: 导出工单包文件名正常 (${fname})`);
    assert(Array.isArray(pkg.work_orders) && pkg.work_orders.length > 0, `${label}: 标准可执行工单包含非空 work_orders (${pkg.work_order_count ?? pkg.work_orders?.length})`);
    assert(Object.prototype.hasOwnProperty.call(pkg, 'profit_amount_nullable') && pkg.profit_amount_nullable === null, `${label}: 工单包保留 profit_amount_nullable 空槽位且一期不计算利润`);
    summary.checks.export_package_keys = Object.keys(pkg).sort();
  }
  await ctx.close();
}

async function captureConfig(width, height, vpName) {
  const label = `config-${vpName}`;
  const { ctx, page } = await newPage(width, height, label);
  await page.goto(`${base}/v2/config`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-config-center"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="v2-section-control-plane"]', { timeout: 20000 });
  await page.waitForSelector('[data-testid="v2-section-dictionary"]', { timeout: 20000 });
  await page.waitForSelector('[data-testid="v2-section-rules"]', { timeout: 20000 });
  await page.waitForTimeout(700);

  const bodyText = await page.locator('[data-testid="v2-config-center"]').innerText();
  assert(!/白盒|沙盘|利润计算/.test(bodyText), `${label}: 配置中心不含受限词`);
  assert(['产线配置', '班次日历', '5M1E 约束', '计划模式'].every((s) => bodyText.includes(s)), `${label}: 控制面四类摘要齐全`);
  assert(bodyText.includes('30 天历史影响预览') && bodyText.includes('可配公式'), `${label}: 业务数据字典与 30 天历史影响入口存在`);
  assert(bodyText.includes('EXP-GS06-R01') && bodyText.includes('EXP-DEFAULT-SOFT-01') && bodyText.includes('SOFT') && bodyText.includes('HARD'), `${label}: 经验规则 SOFT/HARD 默认与特例均展示`);
  assert((await page.locator('.v2-cp-card').count()) === 4, `${label}: 控制面摘要卡 4 张`);
  assert((await page.locator('[data-testid^="v2-rule-EXP-"]').count()) === 2, `${label}: 经验规则卡 2 张`);

  await scrollMainTop(page);
  await page.waitForTimeout(200);
  await shot(page, `after_config_${vpName}.png`, label);

  // 字典区与规则区各自截图（保证小屏也能验收完整内容）
  await page.locator('[data-testid="v2-section-dictionary"]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  await shot(page, `after_config_dictionary_${vpName}.png`, `${label}-dict`);
  await page.locator('[data-testid="v2-section-rules"]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  await shot(page, `after_config_rules_${vpName}.png`, `${label}-rules`);

  if (vpName === '1440x900') {
    // 业务字典：打开 ACTIVE 版本 otif_rate，试算 30 天历史影响
    await page.locator('[data-testid="v2-section-dictionary"]').scrollIntoViewIfNeeded();
    await page.waitForTimeout(200);
    await page.locator('tr.is-active-row:has-text("otif_rate") button').click();
    await page.waitForSelector('[data-testid="v2-dict-modal"]');
    await page.fill('[data-testid="v2-dict-formula"]', 'AVG_over_item(SUM(on_time_qty) / SUM(shipped_qty))');
    const dateInputs = page.locator('[data-testid="v2-dict-modal"] input[type="date"]');
    await dateInputs.nth(1).fill('2027-01-03');
    await page.click('[data-testid="v2-dict-preview-btn"]');
    await page.waitForSelector('[data-testid="v2-dict-preview"]', { timeout: 20000 });
    await page.waitForTimeout(500);
    const previewText = await page.locator('[data-testid="v2-dict-preview"]').innerText();
    assert(previewText.includes('0.9000') && previewText.includes('0.8750') && previewText.includes('-0.0250') && previewText.includes('-2.50'), `${label}: 30 天历史影响试算显示 0.9000→0.8750 / -0.0250 / -2.50pp`);
    const modalBox = await page.evaluate(() => {
      const el = document.querySelector('[data-testid="v2-dict-modal"]');
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, vh: window.innerHeight, vw: window.innerWidth };
    });
    assert(!!modalBox && modalBox.top >= 0 && modalBox.left >= 0 && modalBox.right <= modalBox.vw + 1 && modalBox.bottom <= modalBox.vh + 1, `${label}: 字典预览弹窗完整在视口内无截断`);
    await page.click('[data-testid="v2-dict-confirm-check"]');
    assert(await page.locator('[data-testid="v2-dict-activate-btn"]').isEnabled(), `${label}: 勾选确认后“确认生效”按钮启用`);
    await shot(page, 'after_config_dict_preview_1440x900.png', `${label}-dict-preview`);
    await page.locator('[data-testid="v2-dict-modal"] button:has-text("取消")').click();
    await page.waitForSelector('[data-testid="v2-dict-modal"]', { state: 'detached' });
  }
  await ctx.close();
}

async function runFunctionalChecks() {
  const label = 'functional-1440x900';
  const { ctx, page } = await newPage(1440, 900, label);

  // MTS → MTO → MTS 一键快切（写控制面新版本）
  await page.goto(`${base}/v2`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-trigger-RUSH_ORDER"]', { timeout: 15000 });
  await page.click('[data-testid="v2-mode-MTO"]');
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-mode-state"]')?.textContent?.includes('当前 MTO'), null, { timeout: 20000 });
  assert(true, `${label}: MTS→MTO 一键快切生效`);
  await waitToastsGone(page);
  await page.click('[data-testid="v2-mode-MTS"]');
  await page.waitForFunction(() => document.querySelector('[data-testid="v2-mode-state"]')?.textContent?.includes('当前 MTS'), null, { timeout: 20000 });
  assert(true, `${label}: MTO→MTS 一键快切生效`);
  await waitToastsGone(page);

  // 配置中心：冲突预检 + 经验规则一键确认生效
  await page.goto(`${base}/v2/config`, { waitUntil: 'networkidle', timeout: 45000 });
  await page.waitForSelector('[data-testid="v2-section-rules"]', { timeout: 20000 });
  await page.waitForTimeout(600);
  await page.locator('[data-testid="v2-section-rules"]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(250);
  await page.click('[data-testid="v2-rule-conflict-EXP-DEFAULT-SOFT-01"]');
  await page.waitForTimeout(1000);
  await waitToastsGone(page);
  const ruleSoftText = await page.locator('[data-testid="v2-rule-EXP-DEFAULT-SOFT-01"]').innerText();
  assert(ruleSoftText.includes('SOFT') && /PASSED|NO_CONFLICT/.test(ruleSoftText), `${label}: 默认 SOFT 规则冲突预检通过`);
  await page.click('[data-testid="v2-rule-activate-EXP-GS06-R01"]');
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="v2-rule-EXP-GS06-R01"]');
    return !!el && el.textContent?.includes('ACTIVE');
  }, null, { timeout: 20000 });
  assert(true, `${label}: 经验规则一键确认生效 (EXP-GS06-R01 → ACTIVE)`);
  await waitToastsGone(page);
  await page.locator('[data-testid="v2-section-rules"]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  await shot(page, 'after_config_rules_activated_1440x900.png', `${label}-rules-activated`);
  await ctx.close();
}

for (const [vpName, width, height] of [['1440x900', 1440, 900], ['1280x800', 1280, 800]]) {
  console.log(`\n=== viewport ${vpName} ===`);
  await captureMain(width, height, vpName);
  await captureConfig(width, height, vpName);
}
console.log('\n=== functional checks ===');
await runFunctionalChecks();

await browser.close();
assert(summary.console_errors.length === 0, `全流程 console error 数为 0 (实际 ${summary.console_errors.length}: ${summary.console_errors.slice(0, 3).join(' | ')})`);
assert(summary.page_errors.length === 0, `全流程 pageerror 数为 0 (实际 ${summary.page_errors.length}: ${summary.page_errors.slice(0, 3).join(' | ')})`);
fs.writeFileSync(path.join(outDir, 'after_vrt_result.json'), JSON.stringify(summary, null, 2));
console.log('\nVRT_AFTER_RESULT=' + JSON.stringify({ checks: Object.keys(summary.checks).length, screenshots: summary.screenshots.length, console_errors: summary.console_errors.length, page_errors: summary.page_errors.length }));
console.log('VRT_EXIT=0');
