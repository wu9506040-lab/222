import SopEnterprisePanels from '../components/SopEnterprisePanels';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { apiGet, apiPost } from '../api/client';
import { TermTip } from '../components/TermTip';
import TraceNumber from '../components/TraceNumber';
import { ModalShell } from '../components/Phase9Panels';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import { useAppContext, useUnitConfig } from '../store/AppContext';
import { downloadCsv } from '../utils/csv';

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
  main_channel?: string;
  primary_channel?: string;
  remaining_days: number;
  remaining_ratio_pct?: number;
  shelf_life_days?: number;
  near_expiry_qty?: number;
  at_risk_expiry_qty?: number;
  total_shelf_life_days?: number;
  status: string;
  clearance_channel?: string;
  clearance_recovery_yuan?: number;
}

interface QmsLot {
  id?: number;
  hold_id?: string;
  lot_no?: string;
  batch_no?: string;
  item_name?: string;
  material_name?: string;
  sku_name?: string;
  qty?: number;
  quarantined_qty?: number;
  quarantine_qty?: number;
  unit?: string;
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
  usable_onhand?: number;
  in_transit?: number;
  in_transit_covered?: boolean;
  qms_quarantined_qty?: number;
  safety_stock?: number;
  shortage_qty?: number;
  required_qty?: number;
  raw_gap?: number;
  effective_gap?: number;
  true_effective_gap?: number;
  eta_date?: string;
  supplier?: string;
  status: string;
  truth_status?: string;
  qms_blocked_mos?: string[];
}

interface FefoAllocation {
  lot_id?: string;
  batch_no?: string;
  expire_date?: string;
  expiry_date?: string;
  remaining_days?: number;
  allocated_qty?: number;
  qty?: number;
}

interface FefoData {
  material_id?: string;
  required_qty?: number;
  allocated_total?: number;
  total_available?: number;
  shortage_qty?: number;
  allocations?: FefoAllocation[];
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

function isJobQms(j: KittingJob): boolean {
  return Number(j.qms_quarantined_qty || 0) > 0;
}

const STOCK_PAGE_SIZE = 20;

export default function InventoryKittingPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { baseUom: _uom } = useUnitConfig();
  const { factory, refreshTick, refreshAll, pushToast, currentUser } = useAppContext();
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
  const [fefoMatId, setFefoMatId] = useState('M-021');
  const [fefoLoading, setFefoLoading] = useState(false);
  const [fefoData, setFefoData] = useState<FefoData | null>(null);
  const [nearExpiryBranch, setNearExpiryBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [scanBusy, setScanBusy] = useState(false);
  const [releasingHoldId, setReleasingHoldId] = useState('');
  const [loading, setLoading] = useState(true);
  const [skuSearch, setSkuSearch] = useState(() => searchParams.get('sku') || '');
  const [kitFilter, setKitFilter] = useState<'all' | 'shortage' | 'partial' | 'qms' | 'ok'>('all');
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
    const skuParam = searchParams.get('sku');
    if (skuParam !== null) {
      setSkuSearch(skuParam);
      setStockPage(1);
    }
  }, [searchParams]);

  const openFefoPreview = async (materialId?: string) => {
    const defaultMat =
      materialId
      || matRows.find((m) => m.truth_status === '质检隔离拦截' || m.truth_status === '真缺料')?.material_id
      || matRows[0]?.material_id
      || 'M-021';
    setFefoMatId(defaultMat);
    setFefoOpen(true);
    setFefoLoading(true);
    try {
      const res = await apiGet<FefoData>(
        `/inventory-truth/fefo/${encodeURIComponent(defaultMat)}`,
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
      const res = await apiPost<{ branches?: PlanBranchDiffRecord[]; created_count?: number }>('/inventory-truth/near-expiry/scan', { factory });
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

  const handleReleaseQmsHold = async (lot: QmsLot) => {
    if (!lot.hold_id) return;
    setReleasingHoldId(lot.hold_id);
    try {
      await apiPost('/aps/qms/holds', {
        action: 'release',
        hold_id: lot.hold_id,
        reason: '库存齐套工作台复检合格放行',
        actor: currentUser.display_name,
      });
      pushToast('ok', `✅ 隔离单 ${lot.hold_id}（${lot.batch_no || lot.lot_no || ''}）已质检放行，关联工单齐套状态已更新`);
      refreshAll();
      await loadAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '质检放行失败');
    } finally {
      setReleasingHoldId('');
    }
  };

  const kw = skuSearch.trim().toLowerCase();

  const shortageJobs = useMemo(
    () => jobs.filter((j) => String(j.kitting_status || '').includes('缺') || Boolean(j.shortage_material)),
    [jobs],
  );
  const partialJobs = useMemo(
    () => jobs.filter((j) => !String(j.kitting_status || '').includes('缺') && !Boolean(j.shortage_material) && String(j.kitting_status || '').includes('部分')),
    [jobs],
  );
  const qmsJobs = useMemo(() => jobs.filter(isJobQms), [jobs]);
  const fullKittedJobs = useMemo(
    () => jobs.filter((j) => !String(j.kitting_status || '').includes('缺') && !Boolean(j.shortage_material) && !String(j.kitting_status || '').includes('部分')),
    [jobs],
  );
  const kittingRate = useMemo(() => {
    if (!jobs.length) return 100;
    // 严格按完全齐套计齐套率，「部分齐套」单独统计，绝不计作 100% 齐套（与总览/产销页同源）
    return (fullKittedJobs.length / jobs.length) * 100;
  }, [jobs, fullKittedJobs]);

  const filteredJobs = useMemo(() => {
    const base = kitFilter === 'shortage'
      ? shortageJobs
      : kitFilter === 'partial'
        ? partialJobs
        : kitFilter === 'qms'
          ? qmsJobs
          : kitFilter === 'ok'
            ? fullKittedJobs
            : jobs;
    const searched = kw
      ? base.filter((j) => `${j.mo_id} ${j.sku_id} ${j.sku_name} ${j.line_code}`.toLowerCase().includes(kw))
      : base;
    return [...searched].sort((a, b) => {
      const la = lineNaturalOrder(a.line_code);
      const lb = lineNaturalOrder(b.line_code);
      if (la !== lb) return la - lb;
      return String(a.due_date || '').localeCompare(String(b.due_date || '')) || String(a.mo_id || '').localeCompare(String(b.mo_id || ''));
    });
  }, [jobs, shortageJobs, partialJobs, qmsJobs, fullKittedJobs, kitFilter, kw]);

  const activeQms = useMemo(
    () => qmsLots.filter((l) => String(l.status || '').toUpperCase().includes('QUARANTIN') || String(l.status || '').includes('隔离')),
    [qmsLots],
  );

  // WP-05 真相层原料分类（消除同屏上下打架）
  const trueShortageMaterials = useMemo(
    () => matRows.filter((m) => (m.truth_status === '真缺料' || m.truth_status === '质检隔离拦截') && Number(m.true_effective_gap ?? m.effective_gap ?? 0) > 0),
    [matRows],
  );
  const inTransitCoveredMaterials = useMemo(
    () => matRows.filter((m) => m.truth_status === '在途已覆盖' || Boolean(m.in_transit_covered)),
    [matRows],
  );
  const lowSafetyMaterials = useMemo(
    () => matRows.filter((m) => (m.truth_status || m.status) === '低于安全库存'),
    [matRows],
  );
  const riskMaterials = useMemo(() => {
    const base = matRows.filter((m) => (m.truth_status || m.status) !== '齐套充足');
    return kw ? base.filter((m) => `${m.material_id} ${m.material_name} ${m.supplier || ''}`.toLowerCase().includes(kw)) : base;
  }, [matRows, kw]);

  const filteredExpiryRows = useMemo(
    () => (kw ? expiryRows.filter((r) => `${r.sku_id} ${r.sku_name} ${r.main_channel || r.primary_channel || ''}`.toLowerCase().includes(kw)) : expiryRows),
    [expiryRows, kw],
  );

  const filteredInvRows = useMemo(
    () => (kw ? invRows.filter((r) => `${r.sku_id} ${r.sku_name} ${r.warehouse || ''}`.toLowerCase().includes(kw)) : invRows),
    [invRows, kw],
  );

  const totalStockPages = Math.max(1, Math.ceil(filteredInvRows.length / STOCK_PAGE_SIZE));
  const pagedInvRows = useMemo(() => {
    const safePage = Math.min(Math.max(1, stockPage), totalStockPages);
    const start = (safePage - 1) * STOCK_PAGE_SIZE;
    return filteredInvRows.slice(start, start + STOCK_PAGE_SIZE);
  }, [filteredInvRows, stockPage, totalStockPages]);

  const handleExportCsv = () => {
    const stamp = new Date().toISOString().slice(0, 10);
    if (rightTab === 'materials') {
      const rows: (string | number)[][] = [
        ['物料编码', '物料名称', '供应商', '在库', '可用现货', 'QMS隔离量', '在途PO', '安全库存', '真实缺口', '真相状态', 'ETA'],
        ...riskMaterials.map((m) => [
          m.material_id, m.material_name, m.supplier || '', m.on_hand ?? 0, m.usable_onhand ?? m.on_hand ?? 0,
          m.qms_quarantined_qty ?? 0, m.in_transit ?? 0, m.safety_stock ?? 0,
          m.true_effective_gap ?? m.effective_gap ?? 0, m.truth_status || m.status, m.eta_date || '',
        ]),
      ];
      downloadCsv(rows, `库存齐套-风险原料-${stamp}.csv`);
      pushToast('ok', `已导出 ${riskMaterials.length} 条原料齐套真相清单`);
      return;
    }
    const rows: (string | number)[][] = [
      ['工单号', 'SKU编码', '商品名称', '产线', `计划量(${_uom})`, '交期', '齐套状态', 'QMS隔离量', '在途解锁'],
      ...filteredJobs.map((j) => [
        j.mo_id, j.sku_id, j.sku_name, j.line_code, Math.round(j.plan_qty), j.due_date,
        isJobQms(j) && !String(j.kitting_status || '').includes('缺') ? '质检隔离拦截' : (j.kitting_status || '齐套'),
        Math.round(Number(j.qms_quarantined_qty || 0)), j.atp_unlock_date || '',
      ]),
    ];
    downloadCsv(rows, `库存齐套-工单监控-${stamp}.csv`);
    pushToast('ok', `已导出 ${filteredJobs.length} 条工单齐套监控记录`);
  };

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
          <input
            type="text"
            value={skuSearch}
            onChange={(e) => { setSkuSearch(e.target.value); setStockPage(1); }}
            placeholder="搜 SKU / 工单 / 原料…"
            style={{ height: 28, padding: '0 8px', fontSize: 12, borderRadius: 6, border: '1px solid #d1d5db', width: 168 }}
          />
          {skuSearch && (
            <button type="button" className="btn btn-xs btn-soft" onClick={() => { setSkuSearch(''); setStockPage(1); }}>
              清除
            </button>
          )}
          <button type="button" className="btn btn-sm" onClick={handleExportCsv}>
            导出 CSV
          </button>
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
            <TraceNumber traceRef="kitting_rate:all:main" title="点击查看 14 天完全齐套率白盒公式">
              {fmtNum(kittingRate, 1)}%
            </TraceNumber>
          </div>
          <div className="v136-kpi-sub">完全齐套 {fullKittedJobs.length} · 部分齐套 {partialJobs.length} · 缺料 {shortageJobs.length} / 共 {jobs.length} 笔</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">缺料工单 / 真实缺料原料</div>
          <div className="v136-kpi-val tnum" style={{ color: shortageJobs.length > 0 || trueShortageMaterials.length > 0 ? '#dc2626' : '#15803d' }}>
            <TraceNumber traceRef="kitting:all:main" title="点击查看 WP-05 真值齐套与在途抵扣链">
              {shortageJobs.length} 笔工单 · {trueShortageMaterials.length} 种真缺料
            </TraceNumber>
          </div>
          <div className="v136-kpi-sub">
            在途已覆盖 {inTransitCoveredMaterials.length} 种（消假缺料） · 低于安全线 {lowSafetyMaterials.length} 种 / 共 {matRows.length} 种
          </div>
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
          <div className="v136-kpi-sub">在控隔离 {activeQms.length} 批 · 关联工单 {qmsJobs.length} 笔（放行后即刻回补）</div>
        </div>
      </section>

      <section className="v136-split-grid" style={{ gridTemplateColumns: '52% 1fr' }}>
        <div className="v136-card">
          <div className="v136-card-head">
            <h3>工单物料齐套监控（{filteredJobs.length} 笔）</h3>
            <div className="seg-group">
              {(['all', 'shortage', 'partial', 'qms', 'ok'] as const).map((k) => (
                <button key={k} type="button" className={`seg-btn ${kitFilter === k ? 'active' : ''}`} onClick={() => setKitFilter(k)}>
                  {k === 'all'
                    ? '全部'
                    : k === 'shortage'
                      ? `缺料(${shortageJobs.length})`
                      : k === 'partial'
                        ? `部分(${partialJobs.length})`
                        : k === 'qms'
                          ? `QMS隔离(${qmsJobs.length})`
                          : `齐套(${fullKittedJobs.length})`}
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
                  const qmsHeld = isJobQms(j);
                  const isShort = String(j.kitting_status || '').includes('缺') || Boolean(j.shortage_material) || qmsHeld;
                  const isPartial = !isShort && String(j.kitting_status || '').includes('部分');
                  const statusLabel = qmsHeld && !String(j.kitting_status || '').includes('缺')
                    ? '质检隔离拦截'
                    : (j.kitting_status || '齐套');
                  return (
                    <tr key={j.mo_id}>
                      <td className="tnum" style={{ fontWeight: 600 }}>
                        <TraceNumber traceRef={`kitting:${j.mo_id}:main`} title="点击查看该工单齐套与 QMS 拦截明细">
                          <span>{j.mo_id}</span>
                        </TraceNumber>
                      </td>
                      <td>
                        <div style={{ fontWeight: 500 }}>{j.sku_name}</div>
                        <div style={{ fontSize: 11, color: '#64748b' }}>{j.line_code} · {j.sku_id}</div>
                      </td>
                      <td className="num tnum" style={{ whiteSpace: 'nowrap' }}>{fmtNum(j.plan_qty)}</td>
                      <td className="tnum" style={{ fontSize: 11.5, whiteSpace: 'nowrap' }}>{String(j.due_date || '').slice(5)}</td>
                      <td>
                        <span className={`v136-status ${isShort ? 'is-risk' : isPartial ? 'is-warn' : 'is-ok'}`}>{statusLabel}</span>
                      </td>
                      <td style={{ fontSize: 11.5, color: '#475569' }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                          <span>
                            {qmsHeld
                              ? `质检隔离 ${fmtNum(j.qms_quarantined_qty)} (${j.qms_quarantined_item || ''})`
                              : j.atp_unlock_date
                                ? `ATP ${j.atp_unlock_date}`
                                : '正常可用'}
                          </span>
                          <button
                            type="button"
                            className="btn btn-xs btn-ghost"
                            style={{ flexShrink: 0 }}
                            onClick={() => navigate(`/aps?mo=${encodeURIComponent(j.mo_id)}&line=${encodeURIComponent(j.line_code)}`)}
                          >
                            排程 →
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
                {filteredJobs.length === 0 && (
                  <tr><td colSpan={6} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>当前筛选条件下无匹配工单</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="v136-card">
          <div className="v136-card-head">
            <h3>原料缺料 / 效期红线 / 质检放行 / 成品水位</h3>
            <div className="seg-group">
              <button type="button" className={`seg-btn ${rightTab === 'materials' ? 'active' : ''}`} onClick={() => setRightTab('materials')}>
                风险原料 ({riskMaterials.length})
              </button>
              <button type="button" className={`seg-btn ${rightTab === 'expiry' ? 'active' : ''}`} onClick={() => setRightTab('expiry')}>
                临期效期 ({filteredExpiryRows.length})
              </button>
              <button type="button" className={`seg-btn ${rightTab === 'qms' ? 'active' : ''}`} onClick={() => setRightTab('qms')}>
                质检隔离 ({qmsLots.length})
              </button>
              <button type="button" className={`seg-btn ${rightTab === 'lots' ? 'active' : ''}`} data-inv-tab="lots" onClick={() => setRightTab('lots')}>
                批次放行门禁
              </button>
              <button type="button" className={`seg-btn ${rightTab === 'stock' ? 'active' : ''}`} onClick={() => setRightTab('stock')}>
                成品水位 ({filteredInvRows.length})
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
                    <th className="num">真实净缺口</th>
                    <th>真相状态</th>
                    <th>FEFO / 处置</th>
                  </tr>
                </thead>
                <tbody>
                  {riskMaterials.map((m) => {
                    const truthSt = m.truth_status || m.status;
                    const trueGap = Number(m.true_effective_gap ?? m.effective_gap ?? m.shortage_qty ?? 0);
                    const qmsQty = Number(m.qms_quarantined_qty || 0);
                    const badgeCls = truthSt === '质检隔离拦截' || truthSt === '真缺料' || truthSt === '缺料'
                      ? 'is-risk'
                      : truthSt === '低于安全库存'
                        ? 'is-warn'
                        : 'is-ok';
                    return (
                      <tr key={m.material_id}>
                        <td>
                          <div style={{ fontWeight: 500 }}>{m.material_name}</div>
                          <div style={{ fontSize: 11, color: '#64748b' }}>{m.material_id} · {m.supplier || m.material_type || '原料'}</div>
                        </td>
                        <td className="num tnum">
                          {fmtNum(m.on_hand ?? 0)} / {fmtNum(m.in_transit ?? 0)} {m.unit || ''}
                        </td>
                        <td className="num tnum">{fmtNum(m.safety_stock ?? 0)} {m.unit || ''}</td>
                        <td className="num tnum" style={{ color: trueGap > 0 ? '#dc2626' : m.in_transit_covered ? '#1d4ed8' : '#64748b', fontWeight: 600 }}>
                          {trueGap > 0 ? `-${fmtNum(trueGap)} ${m.unit || ''}` : m.in_transit_covered ? '0（在途覆盖）' : '—'}
                        </td>
                        <td>
                          {truthSt === '在途已覆盖' ? (
                            <span className="pill pill-info">{truthSt}</span>
                          ) : (
                            <span className={`v136-status ${badgeCls}`}>{truthSt}</span>
                          )}
                          {qmsQty > 0 && (
                            <div style={{ fontSize: 10.5, color: '#7c3aed', fontWeight: 600, marginTop: 2 }}>
                              QMS 隔离 {fmtNum(qmsQty)} {m.unit || ''}
                            </div>
                          )}
                        </td>
                        <td style={{ whiteSpace: 'nowrap' }}>
                          <div style={{ display: 'inline-flex', gap: 4 }}>
                            <button
                              type="button"
                              className="btn btn-xs btn-ghost"
                              onClick={() => void openFefoPreview(m.material_id)}
                            >
                              FEFO
                            </button>
                            <button
                              type="button"
                              className="btn btn-xs btn-soft"
                              onClick={() => navigate(`/sop?tab=material&material=${encodeURIComponent(m.material_id)}`)}
                            >
                              {m.eta_date ? `ETA ${m.eta_date.slice(5)} · ` : ''}替代/催料 →
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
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
                    <th>商品 / 主渠道</th>
                    <th className="num">剩余效期</th>
                    <th className="num">临期量({_uom})</th>
                    <th className="num">清仓回笼</th>
                    <th>状态 / 止损渠道</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredExpiryRows.map((r, i) => (
                    <tr key={`${r.sku_id}-${i}`}>
                      <td>
                        <div style={{ fontWeight: 500 }}>{r.sku_name}</div>
                        <div style={{ fontSize: 11, color: '#64748b' }}>{r.sku_id} · {r.main_channel || r.primary_channel || '全渠道'}</div>
                      </td>
                      <td className="num tnum">
                        {r.remaining_days}/{r.total_shelf_life_days ?? r.shelf_life_days ?? 180}天
                        {r.remaining_ratio_pct != null && (
                          <div style={{ fontSize: 10.5, color: '#64748b' }}>{fmtNum(r.remaining_ratio_pct, 1)}%</div>
                        )}
                      </td>
                      <td className="num tnum">{fmtNum(r.at_risk_expiry_qty ?? r.near_expiry_qty ?? 0)}</td>
                      <td className="num tnum">¥{fmtNum(r.clearance_recovery_yuan ?? 0)}</td>
                      <td>
                        <span className={`v136-status ${Number(r.at_risk_expiry_qty ?? r.near_expiry_qty ?? 0) > 0 ? 'is-warn' : 'is-ok'}`}>{r.status || '监控'}</span>
                        {r.clearance_channel && (
                          <div style={{ fontSize: 10.5, color: '#64748b', marginTop: 2 }}>{r.clearance_channel}</div>
                        )}
                      </td>
                    </tr>
                  ))}
                  {filteredExpiryRows.length === 0 && (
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
                    <th style={{ textAlign: 'right' }}>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {qmsLots.map((l, idx) => {
                    const isQuar = String(l.status || '').toUpperCase().includes('QUARANTIN') || String(l.status || '').includes('隔离');
                    return (
                      <tr key={String(l.hold_id || l.lot_no || l.batch_no || l.id || idx)}>
                        <td className="tnum" style={{ fontWeight: 600 }}>{l.lot_no || l.batch_no || l.hold_id || `LOT-${idx + 1}`}</td>
                        <td>{l.item_name || l.material_name || l.sku_name || l.item_code || '待检物料'}</td>
                        <td className="num tnum">{fmtNum(l.quarantine_qty ?? l.qty ?? l.quarantined_qty ?? 0)} {l.unit || ''}</td>
                        <td>
                          <span className={`v136-status ${isQuar ? 'is-risk' : 'is-ok'}`}>{l.status}</span>
                        </td>
                        <td style={{ fontSize: 11.5, color: '#475569' }}>{l.defect_reason || l.reason || '质检复检中'}</td>
                        <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                          {isQuar && l.hold_id ? (
                            <button
                              type="button"
                              className="btn btn-xs btn-primary"
                              disabled={releasingHoldId === l.hold_id}
                              onClick={() => void handleReleaseQmsHold(l)}
                            >
                              {releasingHoldId === l.hold_id ? '放行中…' : '✅ 质检放行'}
                            </button>
                          ) : (
                            <span style={{ fontSize: 11.5, color: '#64748b' }}>已处理</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                  {qmsLots.length === 0 && (
                    <tr><td colSpan={6} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>暂无 QMS 质量隔离记录</td></tr>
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
                      <th style={{ textAlign: 'right' }}>操作</th>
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
                        <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                          <button
                            type="button"
                            className="btn btn-xs btn-soft"
                            onClick={() => navigate(`/sop?tab=product&sku=${encodeURIComponent(r.sku_id)}`)}
                          >
                            去调拨/补产 →
                          </button>
                        </td>
                      </tr>
                    ))}
                    {filteredInvRows.length === 0 && (
                      <tr><td colSpan={6} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>暂无匹配成品库存水位数据</td></tr>
                    )}
                  </tbody>
                </table>
                {filteredInvRows.length > STOCK_PAGE_SIZE && (
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 10px', borderTop: '1px solid #e2e8f0', fontSize: 12, color: '#475569' }}>
                    <span className="tnum">第 {stockPage} / {totalStockPages} 页 · 全量共 {filteredInvRows.length} 款 SKU</span>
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

      <ModalShell
        open={fefoOpen}
        onClose={() => setFefoOpen(false)}
        width={560}
        title="原料 FEFO 先到期先领批次预览"
        subtitle={fefoData?.material_id
          ? `物料：${fefoData.material_id} · 本次分配 ${fmtNum(fefoData.allocated_total ?? fefoData.total_available ?? 0)} / 需求 ${fmtNum(fefoData.required_qty ?? 100)}`
          : '按到期日升序优先消耗近效期非隔离批次'}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
          <span style={{ fontSize: 12, color: '#475569' }}>切换原料：</span>
          <select
            className="v3-select"
            value={fefoMatId}
            onChange={(e) => void openFefoPreview(e.target.value)}
            style={{ maxWidth: 320 }}
          >
            {matRows.map((m) => (
              <option key={m.material_id} value={m.material_id}>
                {m.material_id} · {m.material_name}（{m.truth_status || m.status}）
              </option>
            ))}
            {matRows.length === 0 && <option value="M-021">M-021 · 礼盒内托</option>}
          </select>
        </div>
        {fefoLoading && <div className="empty-state">加载 FEFO 批次中…</div>}
        {!fefoLoading && (
          <table className="data-table" style={{ fontSize: 12 }}>
            <thead>
              <tr>
                <th>批次号</th>
                <th>到期日</th>
                <th style={{ textAlign: 'right' }}>剩余效期</th>
                <th style={{ textAlign: 'right' }}>分配数量</th>
              </tr>
            </thead>
            <tbody>
              {(fefoData?.allocations || []).map((lot, idx) => (
                <tr key={`${lot.lot_id || idx}`}>
                  <td><strong>{lot.batch_no || lot.lot_id}</strong></td>
                  <td className="tnum">{lot.expire_date || lot.expiry_date || '—'}</td>
                  <td className="tnum" style={{ textAlign: 'right' }}>
                    {lot.remaining_days != null ? `${lot.remaining_days} 天` : '—'}
                  </td>
                  <td className="tnum" style={{ textAlign: 'right' }}>{fmtNum(lot.allocated_qty ?? lot.qty ?? 0)}</td>
                </tr>
              ))}
              {(fefoData?.allocations || []).length === 0 && (
                <tr><td colSpan={4} style={{ textAlign: 'center', color: '#64748b', padding: 16 }}>暂无可分配非隔离批次</td></tr>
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
          refreshAll();
          void loadAll();
        }}
      />
    </div>
  );
}
