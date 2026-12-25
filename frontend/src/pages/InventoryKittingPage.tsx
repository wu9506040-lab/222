import SopEnterprisePanels from '../components/SopEnterprisePanels';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { apiGet, apiPost } from '../api/client';
import { TermTip } from '../components/TermTip';
import TraceNumber from '../components/TraceNumber';
import { ModalShell } from '../components/Phase9Panels';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import { useAppContext, useUnitConfig } from '../store/AppContext';

interface KittingJob {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  plan_qty: number;
  due_date: string;
  kitting_status: string;
  shortage_material?: string;
  atp_unlock_date?: string;
  qms_quarantined_qty?: number;
  quarantine_qty?: number;
  item_code?: string;
  qms_quarantined_item?: string;
}

interface ExpiryRow {
  sku_id: string;
  sku_name: string;
  primary_channel?: string;
  remaining_days: number;
  shelf_life_days?: number;
  near_expiry_qty?: number;
  at_risk_expiry_qty?: number;
  total_shelf_life_days?: number;
  status: string;
  clearance_recovery_yuan?: number;
}

interface QmsLot {
  id?: number;
  lot_no?: string;
  batch_no?: string;
  item_name?: string;
  material_name?: string;
  sku_name?: string;
  qty?: number;
  quarantined_qty?: number;
  quarantine_qty?: number;
  item_code?: string;
  status: string;
  defect_reason?: string;
  reason?: string;
}

interface InventoryRow {
  sku_id: string;
  sku_name: string;
  warehouse?: string;
  on_hand: number;
  safety_stock: number;
  dos_days: number;
  status: string;
}

interface MaterialRiskRow {
  material_id: string;
  material_name: string;
  material_type?: string;
  unit?: string;
  on_hand?: number;
  in_transit?: number;
  safety_stock?: number;
  shortage_qty?: number;
  required_qty?: number;
  raw_gap?: number;
  effective_gap?: number;
  eta_date?: string;
  supplier?: string;
  status: string;
}

function fmtNum(v: number | null | undefined, digits = 0): string {
  const n = Number(v ?? 0);
  if (!Number.isFinite(n)) return '0';
  return n.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function lineNaturalOrder(code: string | null | undefined): number {
  const m = String(code || '').match(/\d+/);
  return m ? Number(m[0]) : 999;
}

const STOCK_PAGE_SIZE = 20;

export default function InventoryKittingPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { baseUom: _uom } = useUnitConfig();
  const { factory, refreshTick } = useAppContext();
  const [jobs, setJobs] = useState<KittingJob[]>([]);
  const [expiryRows, setExpiryRows] = useState<ExpiryRow[]>([]);
  const [expirySummary, setExpirySummary] = useState<{ at_risk_qty?: number; clearance_recovery_wan?: number }>({});
  const [qmsLots, setQmsLots] = useState<QmsLot[]>([]);
  const [invRows, setInvRows] = useState<InventoryRow[]>([]);
  const [matRows, setMatRows] = useState<MaterialRiskRow[]>([]);
  const [truthSummary, setTruthSummary] = useState<{
    in_transit_covered_count: number;
    true_shortage_count: number;
    qms_blocked_mo_count: number;
    scheduled_kitted_eta_conflict_count: number;
    fefo_enabled: boolean;
  } | null>(null);
  const [stockPage, setStockPage] = useState(1);
  const [fefoOpen, setFefoOpen] = useState(false);
  const [fefoLoading, setFefoLoading] = useState(false);
  const [fefoData, setFefoData] = useState<{ material_id?: string; total_available?: number; allocations?: { lot_id?: string; batch_no?: string; qty?: number; expiry_date?: string }[] } | null>(null);
  const [nearExpiryBranch, setNearExpiryBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [scanBusy, setScanBusy] = useState(false);
  const { pushToast } = useAppContext();

  const openFefoPreview = async () => {
    const targetMat = matRows[0]?.material_id || 'M-021';
    setFefoOpen(true);
    setFefoLoading(true);
    try {
      const res = await apiGet<{ material_id?: string; total_available?: number; allocations?: { lot_id?: string; batch_no?: string; qty?: number; expiry_date?: string }[] }>(
        `/inventory-truth/fefo/${encodeURIComponent(targetMat)}`,
        { required_qty: 100 },
      );
      setFefoData(res);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '加载 FEFO 批次失败');
    } finally {
      setFefoLoading(false);
    }
  };

  const handleScanNearExpiry = async () => {
    setScanBusy(true);
    try {
      const res = await apiPost<{ branches?: PlanBranchDiffRecord[]; created_count?: number }>('/inventory-truth/near-expiry/scan', {});
      const firstBr = res?.branches?.[0];
      if (firstBr) {
        setNearExpiryBranch(firstBr);
      } else {
        pushToast('ok', '临期扫描完成：暂无触发处置门槛的临期批次');
      }
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '扫描临期批次失败');
    } finally {
      setScanBusy(false);
    }
  };
  const [loading, setLoading] = useState(true);
  const [kitFilter, setKitFilter] = useState<'all' | 'shortage' | 'partial' | 'ok'>('all');
  const [rightTab, setRightTab] = useState<'materials' | 'expiry' | 'qms' | 'lots' | 'stock'>(() => {
    const t = searchParams.get('tab');
    if (t === 'materials' || t === 'expiry' || t === 'qms' || t === 'lots' || t === 'stock') return t;
    return 'materials';
  });

  useEffect(() => {
    const t = searchParams.get('tab');
    if (t === 'materials' || t === 'expiry' || t === 'qms' || t === 'lots' || t === 'stock') {
      setRightTab(t);
    }
  }, [searchParams]);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [apsRes, expRes, healthRes, matRes, truthRes] = await Promise.all([
        apiGet<{
          active_plan?: {
            items?: KittingJob[];
            enterprise_constraints?: {
              qms_quarantine?: { items?: QmsLot[]; lots?: QmsLot[] };
              qms_and_scrap?: { holds?: QmsLot[] };
            };
          };
        }>('/aps/overview', { factory, horizon_days: 14 }),
        apiGet<{
          summary?: { near_expiry_total_qty?: number; at_risk_expiry_qty?: number; clearance_recovery_wan?: number };
          items?: ExpiryRow[];
          rows?: ExpiryRow[];
        }>('/sop/expiry-clearance', { factory }).catch(() => ({})),
        apiGet<{
          products?: Array<{
            sku_id: string;
            sku_name: string;
            category?: string;
            on_hand?: number;
            stock_qty?: number;
            in_transit?: number;
            safety_stock?: number;
            avg_wk_demand?: number;
            forecast_qty?: number;
            dos_days?: number;
            status?: string;
          }>;
        }>('/sop/health', { factory }).catch(() =>
          apiGet<{
            products?: Array<{
              sku_id: string;
              sku_name: string;
              category?: string;
              stock_qty?: number;
              in_transit?: number;
              safety_stock?: number;
              forecast_qty?: number;
            }>;
          }>('/sop/overview', { factory }).catch(() => ({})),
        ),
        apiGet<{ materials?: MaterialRiskRow[] }>('/sop/materials-v3', { factory }).catch(() => ({ materials: [] })),
        apiGet<{
          summary?: {
            in_transit_covered_count: number;
            true_shortage_count: number;
            qms_blocked_mo_count: number;
            scheduled_kitted_eta_conflict_count: number;
            fefo_enabled: boolean;
          };
        }>('/inventory-truth/kitting', { factory }).catch(() => ({ summary: undefined })),
      ]);
      setMatRows(matRes?.materials || []);
      setTruthSummary(truthRes?.summary || null);
      setJobs(apsRes?.active_plan?.items || []);
      const exp = expRes as { summary?: { near_expiry_total_qty?: number; at_risk_expiry_qty?: number; clearance_recovery_wan?: number }; items?: ExpiryRow[]; rows?: ExpiryRow[] };
      const eItems = exp?.items || exp?.rows || [];
      setExpiryRows(eItems);
      setExpirySummary({
        at_risk_qty: exp?.summary?.at_risk_expiry_qty ?? exp?.summary?.near_expiry_total_qty ?? eItems.reduce((s, r) => s + Number(r.at_risk_expiry_qty ?? r.near_expiry_qty ?? 0), 0),
        clearance_recovery_wan: exp?.summary?.clearance_recovery_wan ?? eItems.reduce((s, r) => s + Number(r.clearance_recovery_yuan || 0), 0) / 10000,
      });
      const ec = apsRes?.active_plan?.enterprise_constraints;
      setQmsLots(ec?.qms_and_scrap?.holds || ec?.qms_quarantine?.items || ec?.qms_quarantine?.lots || []);
      const h = healthRes as {
        products?: Array<{
          sku_id: string;
          sku_name: string;
          category?: string;
          on_hand?: number;
          stock_qty?: number;
          in_transit?: number;
          safety_stock?: number;
          avg_wk_demand?: number;
          forecast_qty?: number;
          dos_days?: number;
          status?: string;
        }>;
      };
      const mappedStock: InventoryRow[] = (h?.products || []).map((pr) => {
        const stock = Number(pr.on_hand ?? pr.stock_qty ?? 0);
        const safety = Number(pr.safety_stock ?? 0);
        const fc4w = Number(pr.forecast_qty ?? (pr.avg_wk_demand ? pr.avg_wk_demand * 4 : 0));
        // 严格读取后端 SSOT dos_days（与 /sop 0.0 天对齐），兜底按 4 周 / 28 天计算
        const dos = typeof pr.dos_days === 'number' && Number.isFinite(pr.dos_days)
          ? Number(pr.dos_days.toFixed(1))
          : (fc4w > 0 ? Number((stock / (fc4w / 28)).toFixed(1)) : 0);
        return {
          sku_id: pr.sku_id,
          sku_name: pr.sku_name,
          warehouse: '全网合计',
          on_hand: stock,
          safety_stock: safety,
          dos_days: dos,
          status: pr.status || (stock < safety ? '低于安全线' : '健康'),
        };
      });
      setInvRows(mappedStock);
      setStockPage(1);
    } finally {
      setLoading(false);
    }
  }, [factory]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshTick]);

  const shortageJobs = useMemo(
    () => jobs.filter((j) => String(j.kitting_status || '').includes('缺') || Boolean(j.shortage_material)),
    [jobs],
  );
  const partialJobs = useMemo(
    () => jobs.filter((j) => !String(j.kitting_status || '').includes('缺') && !Boolean(j.shortage_material) && String(j.kitting_status || '').includes('部分')),
    [jobs],
  );
  const fullKittedJobs = useMemo(
    () => jobs.filter((j) => !String(j.kitting_status || '').includes('缺') && !Boolean(j.shortage_material) && !String(j.kitting_status || '').includes('部分')),
    [jobs],
  );
  const kittingRate = useMemo(() => {
    if (!jobs.length) return 100;
    // 严格按完全齐套计齐套率，「部分齐套」单独统计，绝不计作 100% 齐套
    return (fullKittedJobs.length / jobs.length) * 100;
  }, [jobs, fullKittedJobs]);

  const filteredJobs = useMemo(() => {
    const base = kitFilter === 'shortage'
      ? shortageJobs
      : kitFilter === 'partial'
        ? partialJobs
        : kitFilter === 'ok'
          ? fullKittedJobs
          : jobs;
    return [...base].sort((a, b) => {
      const la = lineNaturalOrder(a.line_code);
      const lb = lineNaturalOrder(b.line_code);
      if (la !== lb) return la - lb;
      return String(a.due_date || '').localeCompare(String(b.due_date || '')) || String(a.mo_id || '').localeCompare(String(b.mo_id || ''));
    });
  }, [jobs, shortageJobs, partialJobs, fullKittedJobs, kitFilter]);

  const totalStockPages = Math.max(1, Math.ceil(invRows.length / STOCK_PAGE_SIZE));
  const pagedInvRows = useMemo(() => {
    const safePage = Math.min(Math.max(1, stockPage), totalStockPages);
    const start = (safePage - 1) * STOCK_PAGE_SIZE;
    return invRows.slice(start, start + STOCK_PAGE_SIZE);
  }, [invRows, stockPage, totalStockPages]);

  const activeQms = useMemo(
    () => qmsLots.filter((l) => String(l.status || '').toUpperCase().includes('QUARANTIN') || String(l.status || '').includes('隔离')),
    [qmsLots],
  );
  const shortageMaterials = useMemo(
    () => matRows.filter((m) => m.status === '缺料'),
    [matRows],
  );
  const lowSafetyMaterials = useMemo(
    () => matRows.filter((m) => m.status === '低于安全库存'),
    [matRows],
  );
  const riskMaterials = useMemo(
    () => [...shortageMaterials, ...lowSafetyMaterials],
    [shortageMaterials, lowSafetyMaterials],
  );

  if (loading && jobs.length === 0) {
    return <div className="banner banner-info">正在汇总工单齐套、成品库存与 QMS 质检隔离数据...</div>;
  }

  return (
    <div className="v136-page" data-page-id="inventory">
      <div className="v136-toolbar">
        <div className="v136-toolbar-left">
          <span className="v136-page-badge">库存齐套 · 物料<TermTip term="ATP" label="可承诺库存" /> + 效期红线 + <TermTip term="QMS" label="质检放行" /></span>
          <span className="v136-toolbar-sub">一屏核查工单齐套率、临期涉险销售金额与质检放行状态</span>
        </div>
        <div className="v136-toolbar-right">
          <button type="button" className="btn btn-sm" onClick={() => navigate('/sop')}>
            查看产销平衡
          </button>
          <button type="button" className="btn btn-sm btn-primary" onClick={() => navigate('/aps')}>
            去排程处理缺料/QMS →
          </button>
        </div>
      </div>

      {truthSummary && (
        <div
          data-testid="v15-kitting-truth-strip"
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            flexWrap: 'wrap',
            padding: '6px 12px',
            marginBottom: 8,
            borderRadius: 8,
            background: '#f8fafc',
            border: '1px solid #e2e8f0',
            fontSize: 12,
            color: '#334155',
          }}
        >
          <strong>运行时真值齐套核验：</strong>
          <TraceNumber traceRef="kitting:all:main">
            <span className="pill pill-ok">在途覆盖 {truthSummary.in_transit_covered_count} 项</span>
          </TraceNumber>
          <TraceNumber traceRef="kitting:all:main">
            <span className={`pill ${truthSummary.true_shortage_count > 0 ? 'pill-warn' : 'pill-ok'}`}>真缺料 {truthSummary.true_shortage_count} 项</span>
          </TraceNumber>
          <span className={`pill ${truthSummary.qms_blocked_mo_count > 0 ? 'pill-err' : 'pill-ok'}`}>QMS 隔离拦截 {truthSummary.qms_blocked_mo_count} 单</span>
          <span className={`pill ${truthSummary.scheduled_kitted_eta_conflict_count === 0 ? 'pill-ok' : 'pill-err'}`}>
            ETA 冲突 {truthSummary.scheduled_kitted_eta_conflict_count} 单
          </span>
          {truthSummary.fefo_enabled && <span className="pill pill-info">原料 FEFO 先到期先领已启用</span>}
          <button type="button" className="btn btn-sm" style={{ marginLeft: 'auto', fontSize: 11.5 }} onClick={() => void openFefoPreview()}>
            查看 FEFO 批次
          </button>
          <button type="button" className="btn btn-sm btn-primary" style={{ fontSize: 11.5 }} disabled={scanBusy} onClick={() => void handleScanNearExpiry()}>
            {scanBusy ? '扫描中…' : '扫描临期处置分支'}
          </button>
        </div>
      )}

      <section className="v136-kpi-grid-4">
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">14 天工单物料齐套率</div>
          <div className="v136-kpi-val tnum" style={{ color: kittingRate >= 95 ? '#15803d' : '#b45309' }}>
            {fmtNum(kittingRate, 1)}%
          </div>
          <div className="v136-kpi-sub">完全齐套 {fullKittedJobs.length} · 部分齐套 {partialJobs.length} · 缺料 {shortageJobs.length} / 共 {jobs.length} 笔</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">缺料工单 / 风险原料（与产销页同源）</div>
          <div className="v136-kpi-val tnum" style={{ color: shortageJobs.length > 0 || shortageMaterials.length > 0 ? '#dc2626' : '#15803d' }}>
            {shortageJobs.length} 笔工单 · {shortageMaterials.length} 种缺料
          </div>
          <div className="v136-kpi-sub">原料缺料 {shortageMaterials.length} 种 · 低于安全库存 {lowSafetyMaterials.length} 种（共 {matRows.length} 种原料）</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">临期效期预警 / 清仓回笼</div>
          <div className="v136-kpi-val tnum" style={{ color: Number(expirySummary.at_risk_qty || 0) > 0 ? '#b45309' : '#15803d' }}>
            {fmtNum(expirySummary.at_risk_qty ?? 0)} {_uom} · ¥{fmtNum(expirySummary.clearance_recovery_wan ?? 0, 1)} 万
          </div>
          <div className="v136-kpi-sub">按 KA 2/3 拒收线核算（与总览/产销页 1/3 物理临期互补）</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label"><TermTip term="QMS" label="QMS" /> 质量隔离批次</div>
          <div className="v136-kpi-val tnum" style={{ color: activeQms.length > 0 ? '#b91c1c' : '#15803d' }}>
            {activeQms.length} 批
          </div>
          <div className="v136-kpi-sub">在控隔离 {activeQms.length} 批 · 累计台账 {qmsLots.length} 批（放行后即刻回补）</div>
        </div>
      </section>

      <section className="v136-split-grid" style={{ gridTemplateColumns: '52% 1fr' }}>
        <div className="v136-card">
          <div className="v136-card-head">
            <h3>工单物料齐套监控（{filteredJobs.length} 笔）</h3>
            <div className="seg-group">
              {(['all', 'shortage', 'partial', 'ok'] as const).map((k) => (
                <button key={k} type="button" className={`seg-btn ${kitFilter === k ? 'active' : ''}`} onClick={() => setKitFilter(k)}>
                  {k === 'all' ? '全部' : k === 'shortage' ? `缺料(${shortageJobs.length})` : k === 'partial' ? `部分齐套(${partialJobs.length})` : `完全齐套(${fullKittedJobs.length})`}
                </button>
              ))}
            </div>
          </div>
          <div className="v136-card-scroll">
            <table className="v136-table">
              <thead>
                <tr>
                  <th>工单号</th>
                  <th>商品 / 产线</th>
                  <th className="num" style={{ whiteSpace: 'nowrap' }}>计划量</th>
                  <th style={{ whiteSpace: 'nowrap' }}>交期</th>
                  <th>齐套状态</th>
                  <th>在途解锁 (<TermTip term="ATP" label="ATP" />) / <TermTip term="QMS" label="QMS" /></th>
                </tr>
              </thead>
              <tbody>
                {filteredJobs.map((j) => {
                  const isShort = String(j.kitting_status || '').includes('缺') || Boolean(j.shortage_material) || Number(j.qms_quarantined_qty || 0) > 0;
                  const isPartial = !isShort && String(j.kitting_status || '').includes('部分');
                  return (
                    <tr key={j.mo_id}>
                      <td className="tnum" style={{ fontWeight: 600 }}>{j.mo_id}</td>
                      <td>
                        <div style={{ fontWeight: 500 }}>{j.sku_name}</div>
                        <div style={{ fontSize: 11, color: '#64748b' }}>{j.line_code} · {j.sku_id}</div>
                      </td>
                      <td className="num tnum" style={{ whiteSpace: 'nowrap' }}>{fmtNum(j.plan_qty)}</td>
                      <td className="tnum" style={{ fontSize: 11.5, whiteSpace: 'nowrap' }}>{String(j.due_date || '').slice(5)}</td>
                      <td>
                        <span className={`v136-status ${isShort ? 'is-risk' : isPartial ? 'is-warn' : 'is-ok'}`}>{j.kitting_status || '齐套'}</span>
                      </td>
                      <td style={{ fontSize: 11.5, color: '#475569' }}>
                        {j.qms_quarantined_qty ? `质检隔离 ${fmtNum(j.qms_quarantined_qty)} (${j.qms_quarantined_item || ''})` : j.atp_unlock_date ? `ATP ${j.atp_unlock_date}` : '正常可用'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>

        <div className="v136-card">
          <div className="v136-card-head">
            <h3>原料缺料 / 效期红线 / 质检放行 / 成品水位</h3>
            <div className="seg-group">
              <button type="button" className={`seg-btn ${rightTab === 'materials' ? 'active' : ''}`} onClick={() => setRightTab('materials')}>
                原料缺料 ({riskMaterials.length})
              </button>
              <button type="button" className={`seg-btn ${rightTab === 'expiry' ? 'active' : ''}`} onClick={() => setRightTab('expiry')}>
                临期效期 ({expiryRows.length})
              </button>
              <button type="button" className={`seg-btn ${rightTab === 'qms' ? 'active' : ''}`} onClick={() => setRightTab('qms')}>
                质检隔离 ({qmsLots.length})
              </button>
              <button type="button" className={`seg-btn ${rightTab === 'lots' ? 'active' : ''}`} data-inv-tab="lots" onClick={() => setRightTab('lots')}>
                批次放行门禁
              </button>
              <button type="button" className={`seg-btn ${rightTab === 'stock' ? 'active' : ''}`} onClick={() => setRightTab('stock')}>
                成品水位 ({invRows.length})
              </button>
            </div>
          </div>
          <div className="v136-card-scroll">
            {rightTab === 'materials' && (
              <table className="v136-table">
                <thead>
                  <tr>
                    <th>原料 / 供应商</th>
                    <th className="num">在库 / 在途</th>
                    <th className="num">安全库存</th>
                    <th className="num">14天净缺口</th>
                    <th>状态</th>
                    <th>到货 ETA / 处置</th>
                  </tr>
                </thead>
                <tbody>
                  {riskMaterials.map((m) => (
                    <tr key={m.material_id}>
                      <td>
                        <div style={{ fontWeight: 500 }}>{m.material_name}</div>
                        <div style={{ fontSize: 11, color: '#64748b' }}>{m.material_id} · {m.supplier || m.material_type || '原料'}</div>
                      </td>
                      <td className="num tnum">
                        {fmtNum(m.on_hand ?? 0)} / {fmtNum(m.in_transit ?? 0)} {m.unit || ''}
                      </td>
                      <td className="num tnum">{fmtNum(m.safety_stock ?? 0)} {m.unit || ''}</td>
                      <td className="num tnum" style={{ color: Number(m.effective_gap ?? m.raw_gap ?? m.shortage_qty ?? 0) > 0 ? '#dc2626' : '#64748b', fontWeight: 600 }}>
                        {Number(m.effective_gap ?? m.raw_gap ?? m.shortage_qty ?? 0) > 0 ? `-${fmtNum(m.effective_gap ?? m.raw_gap ?? m.shortage_qty ?? 0)} ${m.unit || ''}` : '—'}
                      </td>
                      <td>
                        <span className={`v136-status ${m.status === '缺料' ? 'is-risk' : 'is-warn'}`}>{m.status}</span>
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-xs btn-soft"
                          onClick={() => navigate(`/sop?tab=material&material=${encodeURIComponent(m.material_id)}`)}
                        >
                          {m.eta_date ? `ETA ${m.eta_date.slice(5)} · ` : ''}替代/催料 →
                        </button>
                      </td>
                    </tr>
                  ))}
                  {riskMaterials.length === 0 && (
                    <tr><td colSpan={6} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>当前全部 {matRows.length} 种原料齐套充足</td></tr>
                  )}
                </tbody>
              </table>
            )}
            {rightTab === 'expiry' && (
              <table className="v136-table">
                <thead>
                  <tr>
                    <th>商品 / 渠道</th>
                    <th className="num">剩余效期</th>
                    <th className="num">临期量({_uom})</th>
                    <th className="num">清仓回笼</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  {expiryRows.map((r, i) => (
                    <tr key={`${r.sku_id}-${i}`}>
                      <td>
                        <div style={{ fontWeight: 500 }}>{r.sku_name}</div>
                        <div style={{ fontSize: 11, color: '#64748b' }}>{r.sku_id} · {r.primary_channel || '全渠道'}</div>
                      </td>
                      <td className="num tnum">{r.remaining_days}/{r.total_shelf_life_days ?? r.shelf_life_days ?? 180}天</td>
                      <td className="num tnum">{fmtNum(r.at_risk_expiry_qty ?? r.near_expiry_qty ?? 0)}</td>
                      <td className="num tnum">¥{fmtNum(r.clearance_recovery_yuan ?? 0)}</td>
                      <td><span className={`v136-status ${Number(r.at_risk_expiry_qty ?? r.near_expiry_qty ?? 0) > 0 ? 'is-warn' : 'is-ok'}`}>{r.status || '监控'}</span></td>
                    </tr>
                  ))}
                  {expiryRows.length === 0 && (
                    <tr><td colSpan={5} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>当前无临期超红线 SKU</td></tr>
                  )}
                </tbody>
              </table>
            )}

            {rightTab === 'qms' && (
              <table className="v136-table">
                <thead>
                  <tr>
                    <th>隔离批次</th>
                    <th>物料 / 成品</th>
                    <th className="num">数量</th>
                    <th>状态</th>
                    <th>原因</th>
                  </tr>
                </thead>
                <tbody>
                  {qmsLots.map((l, idx) => (
                    <tr key={String(l.lot_no || l.batch_no || l.id || idx)}>
                      <td className="tnum" style={{ fontWeight: 600 }}>{l.lot_no || l.batch_no || `LOT-${idx + 1}`}</td>
                      <td>{l.item_name || l.material_name || l.sku_name || '待检物料'}</td>
                      <td className="num tnum">{fmtNum(l.quarantine_qty ?? l.qty ?? l.quarantined_qty ?? 0)}</td>
                      <td>
                        <span className={`v136-status ${String(l.status || '').toUpperCase().includes('QUARANTIN') ? 'is-risk' : 'is-ok'}`}>{l.status}</span>
                      </td>
                      <td style={{ fontSize: 11.5, color: '#475569' }}>{l.defect_reason || l.reason || '质检复检中'}</td>
                    </tr>
                  ))}
                  {qmsLots.length === 0 && (
                    <tr><td colSpan={5} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>暂无 QMS 质量隔离记录</td></tr>
                  )}
                </tbody>
              </table>
            )}

            {rightTab === 'lots' && (
              <div style={{ padding: 6 }} data-inv-lots-panel="1">
                <SopEnterprisePanels mode="lots" />
              </div>
            )}

            {rightTab === 'stock' && (
              <>
                <table className="v136-table">
                  <thead>
                    <tr>
                      <th>商品 / 仓库</th>
                      <th className="num">现有库存</th>
                      <th className="num">安全库存</th>
                      <th className="num">可售天数 (<TermTip term="DOS" label="DOS" />)</th>
                      <th>健康状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pagedInvRows.map((r, idx) => (
                      <tr key={`${r.sku_id}-${r.warehouse || idx}`}>
                        <td>
                          <div style={{ fontWeight: 500 }}>{r.sku_name}</div>
                          <div style={{ fontSize: 11, color: '#64748b' }}>{r.sku_id} · {r.warehouse || '全网'}</div>
                        </td>
                        <td className="num tnum">{fmtNum(r.on_hand)}</td>
                        <td className="num tnum">{fmtNum(r.safety_stock)}</td>
                        <td className="num tnum">{fmtNum(r.dos_days, 1)} 天</td>
                        <td><span className={`v136-status ${String(r.status || '').includes('缺') || String(r.status || '').includes('低') ? 'is-risk' : String(r.status || '').includes('临期') || String(r.status || '').includes('积压') ? 'is-warn' : 'is-ok'}`}>{r.status || '健康'}</span></td>
                      </tr>
                    ))}
                    {invRows.length === 0 && (
                      <tr><td colSpan={5} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>暂无成品库存水位数据</td></tr>
                    )}
                  </tbody>
                </table>
                {invRows.length > STOCK_PAGE_SIZE && (
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 10px', borderTop: '1px solid #e2e8f0', fontSize: 12, color: '#475569' }}>
                    <span className="tnum">第 {stockPage} / {totalStockPages} 页 · 全量共 {invRows.length} 款 SKU</span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button type="button" className="btn btn-xs" disabled={stockPage <= 1} onClick={() => setStockPage((p) => Math.max(1, p - 1))}>
                        上一页
                      </button>
                      <button type="button" className="btn btn-xs" disabled={stockPage >= totalStockPages} onClick={() => setStockPage((p) => Math.min(totalStockPages, p + 1))}>
                        下一页
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </section>

      <ModalShell open={fefoOpen} onClose={() => setFefoOpen(false)} width={520} title="原料 FEFO 先到期先领批次预览" subtitle={fefoData?.material_id ? `物料：${fefoData.material_id} · 可用总量 ${fmtNum(fefoData.total_available || 0)}` : '按到期日升序优先消耗近效期非隔离批次'}>
        {fefoLoading && <div className="empty-state">加载 FEFO 批次中…</div>}
        {!fefoLoading && (
          <table className="data-table" style={{ fontSize: 12 }}>
            <thead>
              <tr>
                <th>批次号</th>
                <th>到期日</th>
                <th style={{ textAlign: 'right' }}>可分配量</th>
              </tr>
            </thead>
            <tbody>
              {(fefoData?.allocations || []).map((lot, idx) => (
                <tr key={`${lot.lot_id || idx}`}>
                  <td><strong>{lot.batch_no || lot.lot_id}</strong></td>
                  <td className="tnum">{lot.expiry_date || '—'}</td>
                  <td className="tnum" style={{ textAlign: 'right' }}>{fmtNum(lot.qty || 0)}</td>
                </tr>
              ))}
              {(fefoData?.allocations || []).length === 0 && (
                <tr><td colSpan={3} style={{ textAlign: 'center', color: '#64748b', padding: 16 }}>暂无可分配批次</td></tr>
              )}
            </tbody>
          </table>
        )}
      </ModalShell>

      <PlanBranchDiffModal
        open={Boolean(nearExpiryBranch)}
        branch={nearExpiryBranch}
        onClose={() => setNearExpiryBranch(null)}
        onBranchChange={(next) => setNearExpiryBranch(next)}
        onMerged={() => {
          setNearExpiryBranch(null);
          pushToast('ok', '临期处置分支已合并生效');
        }}
      />
    </div>
  );
}
