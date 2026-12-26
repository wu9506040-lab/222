import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost, apiPut, fmtNum } from '../api/client';
import { RichHoverCard } from './RichHoverCard';
import { SlideDrawer } from './SlideDrawer';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from './PlanBranchDiffModal';
import { useAppContext, useAsOfDate, useUnitConfig } from '../store/AppContext';

interface MacroHealth {
  key: string;
  label: string;
  count: number;
}

interface WorkbenchMacro {
  sku_count: number;
  on_hand_qty: number;
  in_transit_qty: number;
  safety_stock_qty: number;
  stock_value_wan: number;
  health: MacroHealth[];
  formula: string;
}

interface CategoryMacro {
  category: string;
  sku_count: number;
  on_hand: number;
  in_transit: number;
  value_wan: number;
  risk_count: number;
}

interface WorkbenchItem {
  sku_id: string;
  sku_name: string;
  category: string;
  main_line: string;
  unit: string;
  demand_class: string;
  on_hand: number;
  in_transit: number;
  safety_stock: number;
  avg_wk_demand: number;
  dos_days: number;
  min_wh_dos?: number;
  min_shelf_life_days: number;
  life_ratio_pct: number;
  wh_count: number;
  health_key: string;
  health_label: string;
  sku_status?: string;
  is_discontinued?: boolean;
  unit_price: number;
  unit_cost: number;
  stock_value_yuan: number;
  pallet_qty: number;
  reorder_mode: string;
  moq_qty: number;
  max_stock_days: number;
  transfer_floor_days: number;
  updated_by: string;
  updated_at: string;
  whitebox: Record<string, string>;
}

interface WorkbenchResponse {
  macro: WorkbenchMacro;
  categories: CategoryMacro[];
  items: WorkbenchItem[];
  pagination: { page: number; page_size: number; total: number; total_pages: number; has_more: boolean };
}

interface SkuBatch {
  batch_id: string;
  batch_no?: string;
  production_date?: string;
  expiry_date?: string;
  qty: number;
  remaining_days: number;
  shelf_life_pct: number;
  status: string;
  near_expiry?: boolean;
  is_real_batch?: boolean;
}

interface SkuLevel {
  warehouse_code: string;
  warehouse_name: string;
  role: string;
  on_hand: number;
  in_transit: number;
  safety_stock_base: number;
  safety_stock: number;
  avg_wk_demand: number;
  dos_days: number;
  min_shelf_life_days: number;
  total_shelf_life_days: number;
  safety_schedule: { effective_from: string; effective_to: string; safety_stock_qty: number; reason: string } | null;
  batches: SkuBatch[];
}

interface SkuDetail {
  sku: { sku_id: string; sku_name: string; category: string; unit: string; pallet_qty: number; unit_price: number; unit_cost: number };
  levels: SkuLevel[];
  params: { reorder_mode: string; moq_qty: number; max_stock_days: number; transfer_floor_days: number; updated_by: string; updated_at: string };
}

const HEALTH_TONE: Record<string, string> = {
  shortage: 'pill-risk',
  expiry: 'pill-info',
  low: 'pill-warn',
  overstock: 'pill-info',
  healthy: 'pill-ok',
  discontinued: 'pill-neutral',
};

export default function InventoryWorkbench({ factory, refreshKey }: { factory: string; refreshKey?: number }) {
  const { baseUom: _uom, rateUom: _rateUom } = useUnitConfig();
  const { pushToast, currentUser, refreshAll } = useAppContext();
  const asOfDate = useAsOfDate();
  const [data, setData] = useState<WorkbenchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [category, setCategory] = useState('all');
  const [health, setHealth] = useState('all');
  const [searchInput, setSearchInput] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [detailOpen, setDetailOpen] = useState(false);
  const [detail, setDetail] = useState<SkuDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [busy, setBusy] = useState('');

  // 行内参数编辑
  const [paramSku, setParamSku] = useState('');
  const [pMode, setPMode] = useState('min_max');
  const [pMoq, setPMoq] = useState(100);
  const [pMaxDays, setPMaxDays] = useState(35);
  const [pFloor, setPFloor] = useState(14);

  // 详情抽屉内：分仓安全库存调参（含分时段与一键补产）
  const [ssWh, setSsWh] = useState('');
  const [ssVal, setSsVal] = useState('');
  const [ssFrom, setSsFrom] = useState('');
  const [ssTo, setSsTo] = useState('');
  const [ssAutoWo, setSsAutoWo] = useState(true);
  const [ssViaBranch, setSsViaBranch] = useState(true);
  const [wbBranch, setWbBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [ssReason, setSsReason] = useState('春节旺季安全备货');

  const load = useCallback(async (targetPage = page) => {
    setLoading(true);
    try {
      const res = await apiGet<WorkbenchResponse>('/sop/workbench', {
        category,
        search,
        health,
        factory,
        page: targetPage,
        page_size: 20,
      });
      setData(res);
      setPage(res.pagination.page);
    } catch (e) {
      pushToast('err', `库存工作台加载失败：${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  }, [category, search, health, factory, page, pushToast]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    apiGet<WorkbenchResponse>('/sop/workbench', { category, search, health, factory, page: 1, page_size: 20 })
      .then((res) => {
        if (!alive) return;
        setData(res);
        setPage(res.pagination.page);
      })
      .catch((e) => {
        if (alive) pushToast('err', `库存工作台加载失败：${(e as Error).message}`);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => { alive = false; };
  }, [category, search, health, factory, refreshKey, pushToast]);
  async function openDetail(skuId: string) {
    setDetailOpen(true);
    setDetailLoading(true);
    setDetail(null);
    try {
      const res = await apiGet<SkuDetail>(`/sop/workbench/sku/${skuId}`);
      setDetail(res);
      setSsWh(res.levels[0]?.warehouse_code || '');
      setSsVal(String(Math.round(res.levels[0]?.safety_stock || 0)));
      setParamSku(res.sku.sku_id);
      setPMode(res.params.reorder_mode);
      setPMoq(res.params.moq_qty);
      setPMaxDays(res.params.max_stock_days);
      setPFloor(res.params.transfer_floor_days);
    } catch (e) {
      pushToast('err', `SKU 明细加载失败：${(e as Error).message}`);
    } finally {
      setDetailLoading(false);
    }
  }

  async function reloadDetail(skuId: string) {
    try {
      const res = await apiGet<SkuDetail>(`/sop/workbench/sku/${skuId}`);
      setDetail(res);
    } catch {
      /* ignore */
    }
  }

  async function saveParams() {
    if (!paramSku) return;
    setBusy('params');
    try {
      await apiPut(`/sop/workbench/params/${paramSku}`, {
        reorder_mode: pMode,
        moq_qty: pMoq,
        max_stock_days: pMaxDays,
        transfer_floor_days: pFloor,
        actor: currentUser.display_name,
      });
      pushToast('ok', `${paramSku} 行内参数已保存：${pMode} · MOQ ${pMoq} · 最大库容 ${pMaxDays} 天 · 调出保底 ${pFloor} 天`);
      await load(page);
      if (detail) await reloadDetail(detail.sku.sku_id);
    } catch (e) {
      pushToast('err', `参数保存失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  async function applySafetyStock() {
    if (!detail) return;
    const qty = Number(ssVal);
    if (!Number.isFinite(qty) || qty < 0) {
      pushToast('warn', `请输入有效的安全库存${_uom}数`);
      return;
    }
    setBusy('ss');
    try {
      const res = await apiPut<{
        via_branch?: boolean;
        branch?: PlanBranchDiffRecord;
        old_safety_stock: number;
        new_safety_stock: number;
        net_requirement_delta: number;
        generated_work_order: Record<string, unknown> | null;
        schedule: { effective_from: string; effective_to: string } | null;
      }>('/sop/safety-stock', {
        sku_id: detail.sku.sku_id,
        warehouse_code: ssWh,
        safety_stock_qty: qty,
        effective_from: ssFrom,
        effective_to: ssTo,
        auto_generate_wo: ssAutoWo,
        via_branch: ssViaBranch,
        reason: ssReason || '工作台安全库存调参',
        factory,
        actor: currentUser.display_name,
      });
      if (res.branch) {
        setWbBranch(res.branch);
        pushToast('ok', `已生成安全库存调整分支 ${res.branch.branch_id}（主分支未改动，请查看影响账单后合并）`);
        return;
      }
      const wo = res.generated_work_order as { mo_id?: string; error?: string } | null;
      pushToast(
        'ok',
        `${detail.sku.sku_id}@${ssWh} 安全库存 ${fmtNum(res.old_safety_stock, 0)} → ${fmtNum(res.new_safety_stock, 0)} ${detail.sku.unit}` +
        (res.schedule ? `（${res.schedule.effective_from}~${res.schedule.effective_to} 旺季生效，到期自动回落）` : '') +
        (wo?.mo_id ? ` · 已联动生成补产工单 ${wo.mo_id}` : wo?.error ? ` · 工单生成提示：${wo.error}` : ''),
      );
      await reloadDetail(detail.sku.sku_id);
      await load(page);
      refreshAll();
    } catch (e) {
      pushToast('err', `安全库存保存失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  async function bulkCategorySafety() {
    if (category === 'all') {
      pushToast('warn', '请先点击上方品类卡片选择一个品类，再进行整品类安全库存调参');
      return;
    }
    setBusy('bulk');
    try {
      const res = await apiPost<{ matched: number; changed: number; schedule: { effective_from: string; effective_to: string } | null }>('/sop/safety-stock/bulk', {
        scope_type: 'category',
        scope_value: category,
        target_days: 32,
        effective_from: ssFrom || asOfDate,
        effective_to: ssTo || '2027-02-28',
        reason: `整品类 ${category} 春节旺季安全库存调高至 32 天覆盖`,
        factory,
        actor: currentUser.display_name,
      });
      pushToast('ok', `整品类「${category}」安全库存批量调参完成：匹配 ${res.matched} 条，变更 ${res.changed} 条${res.schedule ? `（${res.schedule.effective_from}~${res.schedule.effective_to} 到期自动回落）` : ''}`);
      await load(page);
      refreshAll();
    } catch (e) {
      pushToast('err', `整品类调参失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  const metrics = (it: WorkbenchItem): { label: string; value: string }[] => [
    { label: '在库', value: it.whitebox.on_hand || '' },
    { label: '在途', value: it.whitebox.in_transit || '' },
    { label: '安全库存', value: it.whitebox.safety_stock || '' },
    { label: '全网 DOS', value: it.whitebox.dos_days || '' },
    ...(it.whitebox.min_wh_dos ? [{ label: '最紧缺分仓 DOS', value: it.whitebox.min_wh_dos }] : []),
    { label: '库存金额', value: it.whitebox.stock_value_yuan || '' },
  ];

  return (
    <div className="card v3-sop-table-card" data-inventory-workbench="1">
      <div className="v3-panel-head">
        <div>
          <h3>全网成品库存台账与分仓下钻</h3>
          <small>按品类汇总库存与健康分布，支持按 SKU 快速查找并下钻至分仓与效期批次；点击库存数字可查看构成，行内可维护补货参数与旺季安全库存。</small>
        </div>
        <button type="button" className="btn btn-sm btn-soft" onClick={() => void bulkCategorySafety()} disabled={busy === 'bulk'} data-bulk-category-safety="1">
          {busy === 'bulk' ? '调参中…' : `整品类旺季调参${category !== 'all' ? `（${category}→32天）` : ''}`}
        </button>
      </div>

      {data && (
        <div className="v3-wb-macro">
          <div className="v3-wb-macro-cards">
            <div className="v3-wb-macro-card">
              <span>库存 SKU</span><strong className="tnum">{fmtNum(data.macro.sku_count, 0)}</strong><small>含停产清库余量</small>
            </div>
            <div className="v3-wb-macro-card">
              <span>全网在库 / 在途</span><strong className="tnum">{fmtNum(data.macro.on_hand_qty, 0)} / {fmtNum(data.macro.in_transit_qty, 0)}</strong><small>单位：{_uom}</small>
            </div>
            <div className="v3-wb-macro-card">
              <span>安全库存合计</span><strong className="tnum">{fmtNum(data.macro.safety_stock_qty, 0)}</strong><small>支持旺季分时段</small>
            </div>
            <div className="v3-wb-macro-card">
              <span>库存资金占用</span><strong className="tnum">¥{fmtNum(data.macro.stock_value_wan, 1)} 万</strong><small>按单位成本核算</small>
            </div>
          </div>
          <div className="v3-wb-health-row">
            <span className="v3-filter-label">健康分布</span>
            <button type="button" className={`v3-wb-health-chip ${health === 'all' ? 'active' : ''}`} onClick={() => { setHealth('all'); setPage(1); }}>
              全部 <b>{data.macro.sku_count}</b>
            </button>
            {data.macro.health.map((h) => (
              <button key={h.key} type="button" className={`v3-wb-health-chip is-${h.key} ${health === h.key ? 'active' : ''}`} onClick={() => { setHealth(health === h.key ? 'all' : h.key); setPage(1); }}>
                {h.label} <b>{h.count}</b>
              </button>
            ))}
            <span className="sub-text" title={data.macro.formula}>口径：{data.macro.formula}</span>
          </div>
          <div className="v3-wb-cat-row">
            <button type="button" className={`v3-wb-cat-card ${category === 'all' ? 'active' : ''}`} onClick={() => { setCategory('all'); setPage(1); }}>
              <strong>全部品类</strong><small>{data.macro.sku_count} SKU · ¥{fmtNum(data.macro.stock_value_wan, 1)} 万</small>
            </button>
            {data.categories.map((c) => (
              <button key={c.category} type="button" className={`v3-wb-cat-card ${category === c.category ? 'active' : ''}`} onClick={() => { setCategory(category === c.category ? 'all' : c.category); setPage(1); }} data-wb-category={c.category}>
                <strong>{c.category}</strong>
                <small>{c.sku_count} SKU · 在库 {fmtNum(c.on_hand, 0)} {_uom} · 风险 {c.risk_count} 项</small>
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="v3-wb-toolbar">
        <input
          className="text-input v3-queue-search"
          placeholder="输入 SKU 编码或商品名称快速查找"
          value={searchInput}
          onChange={(e) => setSearchInput(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') { setSearch(searchInput.trim()); setPage(1); } }}
          data-workbench-search="1"
        />
        <button type="button" className="btn btn-sm btn-primary" onClick={() => { setSearch(searchInput.trim()); setPage(1); }} data-workbench-search-btn="1">搜索</button>
        {(search || category !== 'all' || health !== 'all') && (
          <button type="button" className="btn btn-sm btn-soft" onClick={() => { setSearchInput(''); setSearch(''); setCategory('all'); setHealth('all'); setPage(1); }}>清空筛选</button>
        )}
        <span className="sub-text">当前筛选 {data?.pagination.total ?? 0} 条 · 第 {data?.pagination.page ?? 1} / {data?.pagination.total_pages ?? 1} 页</span>
      </div>

      <div className="tbl-wrap">
        <table className="tbl v3-compact-tbl v3-wb-table">
          <thead>
            <tr>
              <th>商品名称 / SKU</th>
              <th>品类</th>
              <th>健康状态</th>
              <th className="num">在库 / 安全线</th>
              <th className="num">在途</th>
              <th className="num">可售天数</th>
              <th className="num">库存金额</th>
              <th>补货参数</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {loading && !data && <tr><td colSpan={9}><div className="empty-state">正在加载库存工作台…</div></td></tr>}
            {data && data.items.length === 0 && <tr><td colSpan={9}><div className="empty-state">当前筛选条件下无 SKU</div></td></tr>}
            {data && data.items.map((it) => (
              <tr key={it.sku_id} data-wb-sku={it.sku_id}>
                <td>
                  <button type="button" className="v3-link-btn" style={{ fontWeight: 700 }} onClick={() => void openDetail(it.sku_id)}>{it.sku_name}</button>
                  <div className="v3-cell-sub tnum">{it.sku_id} · {it.demand_class} · {it.wh_count} 仓{it.is_discontinued ? ' · 停产清库余量' : ''}</div>
                </td>
                <td>{it.category}</td>
                <td>
                  <button type="button" className={`pill ${HEALTH_TONE[it.health_key] || 'pill-ok'}`} onClick={() => { setHealth(it.health_key); setPage(1); }} title="点击按该健康状态筛选">
                    {it.health_label}
                  </button>
                </td>
                <td className="num tnum">
                  <RichHoverCard
                    as="span"
                    content={{
                      title: `${it.sku_name} · 在库与安全线`,
                      badge: `${fmtNum(it.on_hand, 0)} / ${fmtNum(it.safety_stock, 0)} ${it.unit}`,
                      rows: metrics(it).map((m) => ({ label: m.label, value: m.value })),
                      footer: it.whitebox.safety_stock_formula,
                    }}
                  >
                    <strong className={it.on_hand < it.safety_stock ? 'is-risk-txt' : ''}>{fmtNum(it.on_hand, 0)}</strong>
                    <span className="v3-cell-sub"> / {fmtNum(it.safety_stock, 0)}</span>
                  </RichHoverCard>
                </td>
                <td className="num tnum" title={it.whitebox.in_transit}>{fmtNum(it.in_transit, 0)}</td>
                <td className="num tnum">
                  <RichHoverCard as="span" content={{ title: `${it.sku_name} · DOS 白盒`, badge: `${it.dos_days} 天`, rows: metrics(it).map((m) => ({ label: m.label, value: m.value })) }}>
                    <span className={it.dos_days < 7 ? 'is-risk-txt' : it.dos_days > 42 ? 'is-warn-txt' : ''}>{fmtNum(it.dos_days, 1)} 天</span>
                  </RichHoverCard>
                  {it.min_wh_dos !== undefined && Math.abs(it.min_wh_dos - it.dos_days) >= 0.5 && (
                    <div className="v3-cell-sub tnum" title="最紧缺分仓周转天数">最紧仓 {fmtNum(it.min_wh_dos, 1)}天</div>
                  )}
                </td>
                <td className="num tnum" title={it.whitebox.stock_value_yuan}>¥{fmtNum(it.stock_value_yuan / 10000, 1)} 万</td>
                <td>
                  <span className="v3-tag-mini">{it.reorder_mode}</span> <small className="tnum">MOQ {fmtNum(it.moq_qty, 0)} · 库容 {it.max_stock_days}天</small>
                </td>
                <td>
                  <button type="button" className="btn btn-xs btn-soft" onClick={() => void openDetail(it.sku_id)} data-wb-open-detail={it.sku_id}>下钻 / 调参</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="v3-wb-pager">
        <button type="button" className="btn btn-sm btn-soft" disabled={(data?.pagination.page ?? 1) <= 1 || loading} onClick={() => void load(page - 1)}>上一页</button>
        <span className="tnum">第 {data?.pagination.page ?? 1} / {data?.pagination.total_pages ?? 1} 页 · 每页 20 条</span>
        <button type="button" className="btn btn-sm btn-soft" disabled={!data?.pagination.has_more || loading} onClick={() => void load(page + 1)} data-wb-next-page="1">下一页</button>
      </div>

      {/* L3 下钻抽屉：分仓 × 效期批次 + 行内参数 + 旺季安全库存 */}
      <SlideDrawer
        open={detailOpen}
        onClose={() => setDetailOpen(false)}
        title={detail ? `${detail.sku.sku_name} · 分仓×效期批次` : 'SKU 下钻'}
        subtitle={detail ? `${detail.sku.sku_id} · ${detail.sku.category} · 整托 ${detail.sku.pallet_qty} ${_uom}` : ''}
        width={620}
      >
        {detailLoading && <div className="empty-state">正在穿透下钻…</div>}
        {detail && (
          <div className="v3-wb-detail">
            <div className="v3-gov-form">
              <label className="v3-gov-field">
                <span>补货模式</span>
                <select className="ctx-select" value={pMode} onChange={(e) => setPMode(e.target.value)} data-wb-param-mode="1">
                  <option value="min_max">min_max 最小最大法</option>
                  <option value="rop_qty">rop_qty 再订货点</option>
                  <option value="dos_cover">dos_cover 覆盖天数</option>
                  <option value="lot_for_lot">lot_for_lot 逐批补货</option>
                </select>
              </label>
              <label className="v3-gov-field">
                <span>MOQ（{_uom}）</span>
                <input type="number" className="text-input tnum" value={pMoq} onChange={(e) => setPMoq(Number(e.target.value) || 0)} data-wb-param-moq="1" />
              </label>
              <label className="v3-gov-field">
                <span>最大库容天数</span>
                <input type="number" className="text-input tnum" value={pMaxDays} onChange={(e) => setPMaxDays(Number(e.target.value) || 0)} />
              </label>
              <label className="v3-gov-field">
                <span>调出保底天数</span>
                <input type="number" className="text-input tnum" value={pFloor} onChange={(e) => setPFloor(Number(e.target.value) || 0)} />
              </label>
              <div className="v3-gov-actions">
                <button type="button" className="btn btn-sm btn-soft" disabled={busy === 'params'} onClick={() => void saveParams()} data-wb-save-params="1">{busy === 'params' ? '保存中…' : '保存行内参数'}</button>
              </div>
            </div>

            {detail.levels.map((lv) => (
              <div className="v3-wb-level" key={lv.warehouse_code}>
                <div className="v3-wb-level-head">
                  <strong>{lv.warehouse_name}</strong>
                  <span className="tnum">在库 {fmtNum(lv.on_hand, 0)} · 在途 {fmtNum(lv.in_transit, 0)} · 安全线 {fmtNum(lv.safety_stock, 0)} · DOS {lv.dos_days} 天</span>
                  {lv.safety_schedule && <span className="pill pill-warn">旺季分时段 {lv.safety_schedule.effective_from}~{lv.safety_schedule.effective_to} 生效，到期回落至 {fmtNum(lv.safety_stock_base, 0)}</span>}
                </div>
                <table className="tbl v3-compact-tbl">
                  <thead><tr><th>真实批号</th><th className="num">在库数量</th><th>到期日</th><th className="num">剩余效期</th><th>效期占比</th><th>QA / 效期状态</th></tr></thead>
                  <tbody>
                    {lv.batches.length === 0 && (
                      <tr><td colSpan={6}><span className="sub-text">当前仓库暂无在库成品批次</span></td></tr>
                    )}
                    {lv.batches.map((b) => {
                      const statusCls = b.status === '已放行' ? 'pill-ok' : b.status === '待检' ? 'pill-warn' : (b.status === '已冻结' || b.status === '已拒收') ? 'pill-risk' : 'pill-warn';
                      return (
                        <tr key={b.batch_id} data-real-batch={b.batch_no || b.batch_id}>
                          <td className="tnum">{b.batch_no || b.batch_id}</td>
                          <td className="num tnum">{fmtNum(b.qty, 0)} {detail.sku.unit}</td>
                          <td className="tnum">{b.expiry_date || '—'}</td>
                          <td className="num tnum">{b.remaining_days} 天</td>
                          <td className="tnum">{b.shelf_life_pct}%</td>
                          <td>
                            <span className={`pill ${statusCls}`}>{b.status}</span>
                            {b.near_expiry && <span className="pill pill-warn" style={{ marginLeft: 4 }}>临期</span>}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ))}

            <div className="v3-wb-safety-form" data-wb-safety-form="1">
              <h4>安全库存全量调参（支持旺季分时段生效 + 自动回落 + 联动补产工单）</h4>
              <div className="v3-gov-form">
                <label className="v3-gov-field">
                  <span>仓库</span>
                  <select className="ctx-select" value={ssWh} onChange={(e) => {
                    setSsWh(e.target.value);
                    const lv = detail.levels.find((x) => x.warehouse_code === e.target.value);
                    if (lv) setSsVal(String(Math.round(lv.safety_stock)));
                  }} data-wb-ss-wh="1">
                    {detail.levels.map((lv) => <option key={lv.warehouse_code} value={lv.warehouse_code}>{lv.warehouse_name}</option>)}
                  </select>
                </label>
                <label className="v3-gov-field">
                  <span>安全库存（{_uom}）</span>
                  <input type="number" className="text-input tnum" value={ssVal} onChange={(e) => setSsVal(e.target.value)} data-wb-ss-val="1" />
                </label>
                <label className="v3-gov-field">
                  <span>分时段生效起（可选）</span>
                  <input type="date" className="text-input" value={ssFrom} onChange={(e) => setSsFrom(e.target.value)} data-wb-ss-from="1" />
                </label>
                <label className="v3-gov-field">
                  <span>分时段结束（到期自动回落）</span>
                  <input type="date" className="text-input" value={ssTo} onChange={(e) => setSsTo(e.target.value)} data-wb-ss-to="1" />
                </label>
                <label className="v3-gov-field is-grow">
                  <span>调整原因</span>
                  <input type="text" className="text-input" value={ssReason} onChange={(e) => setSsReason(e.target.value)} data-wb-ss-reason="1" />
                </label>
                <label className="v3-gov-check">
                  <input type="checkbox" checked={ssViaBranch} onChange={(e) => setSsViaBranch(e.target.checked)} data-wb-ss-via-branch="1" />
                  <span>先生成分支试算影响再决定合并（推荐，不直接改动主计划）</span>
                </label>
                <label className="v3-gov-check">
                  <input type="checkbox" checked={ssAutoWo} onChange={(e) => setSsAutoWo(e.target.checked)} data-wb-ss-auto-wo="1" />
                  <span>同步重算净需求并一键生成补产工单（进入 APS 甘特图与齐套校验）</span>
                </label>
                <div className="v3-gov-actions">
                  <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'ss'} onClick={() => void applySafetyStock()} data-wb-ss-save="1">
                    {busy === 'ss' ? '保存联动中…' : ssViaBranch ? '生成调整分支并预览影响' : '保存安全库存并联动产线工单'}
                  </button>
                </div>
              </div>
              <div className="sub-text">旺季可设置生效起止日期（例如节前备货窗口）：期间按调高后安全线计算净需求，到期自动回落到基础安全线。</div>
            </div>
          </div>
        )}
      </SlideDrawer>
      <PlanBranchDiffModal
        open={Boolean(wbBranch)}
        branch={wbBranch}
        onClose={() => setWbBranch(null)}
        onBranchChange={(next) => setWbBranch(next)}
        onMerged={() => {
          setWbBranch(null);
          if (detail) void reloadDetail(detail.sku.sku_id);
          void load(page);
          refreshAll();
        }}
      />
    </div>
  );
}
