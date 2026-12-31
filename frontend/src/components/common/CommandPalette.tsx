import { createPortal } from 'react-dom';
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet } from '../../api/client';
import { isTopOverlay, lockBodyScroll, popOverlay, pushOverlay, unlockBodyScroll } from '../../utils/overlayStack';

export interface CommandPaletteEntity {
  type: 'mo' | 'sku' | 'line' | 'po';
  id: string;
  label: string;
}

interface CommandItem {
  id: string;
  category: 'AI 助手' | '页面导航' | '工单 (MO)' | '商品 (SKU)' | '产线' | '物料';
  title: string;
  subtitle: string;
  keywords: string;
  onSelect: () => void;
}

interface RawSku {
  sku_id?: string;
  sku_name?: string;
  category?: string;
}

interface RawLine {
  line_code?: string;
  line_name?: string;
  factory_code?: string;
}

interface RawMat {
  material_id?: string;
  material_name?: string;
}

interface RawJob {
  mo_id?: string;
  sku_id?: string;
  sku_name?: string;
  line_code?: string;
  plan_qty?: number;
}

interface Props {
  open: boolean;
  onClose: () => void;
  onOpenAi: (seedPrompt?: string) => void;
  onSelectEntity?: (entity: CommandPaletteEntity) => void;
}

const STATIC_PAGES: Array<{ path: string; title: string; subtitle: string; keywords: string }> = [
  { path: '/', title: '经营总览', subtitle: '全公司产销平衡大盘与风险总览', keywords: 'cockpit 首页 总览 经营' },
  { path: '/demand', title: '需求预测与共识', subtitle: '预测曲线、促销活动与共识矩阵', keywords: 'demand 预测 共识 销量' },
  { path: '/sop', title: 'S&OP 产销平衡', subtitle: '周度产销平衡、备库与多厂 DRP', keywords: 'sop 产销 平衡 drp' },
  { path: '/mps', title: 'MPS 主生产计划', subtitle: '周度主计划预排与冻结期管理', keywords: 'mps 主计划 工单' },
  { path: '/aps', title: 'APS 高级排程', subtitle: '14 天有限产能甘特图与换型优化', keywords: 'aps 排程 甘特图 产线' },
  { path: '/inventory', title: '库存与齐套中心', subtitle: '工单齐套、原料短缺、临期与质检', keywords: 'inventory 库存 齐套 mrp fefo' },
  { path: '/decisions', title: '异常决策中心', subtitle: '待处置异常任务、SLA 与自动分支', keywords: 'decisions 异常 决策 sla' },
  { path: '/workspace?tab=todos', title: '个人待办与 SLA', subtitle: '我的待办、逾期预警、认领与指派', keywords: 'workspace todo 待办 指派 逾期 sla' },
  { path: '/workspace?tab=approvals', title: '统一审批与变更通知', subtitle: '集中审批变更单、驳回理由与已读回执', keywords: 'approval 审批 变更单 回执 通知' },
  { path: '/workspace?tab=comments', title: '评论 @ 协同与拍板', subtitle: '对象讨论、@提及自动建待办与拍板置顶', keywords: 'comment 评论 拍板 讨论 @' },
  { path: '/workspace?tab=admin', title: '账号权限、审计与租户', subtitle: '9角色矩阵、建号解锁、审计CSV导出与租户隔离', keywords: 'user rbac audit 账号 用户 权限 审计 导出 租户' },
  { path: '/review?tab=periodic', title: '周期复盘报告', subtitle: '按周/月对比计划 vs 实际与 SKU 偏差排行', keywords: 'review 复盘 偏差 月报 周报' },
  { path: '/review?tab=kpi', title: 'KPI 构成与历史曲线', subtitle: 'OTD/齐套率/达成率工单级构成与快照趋势', keywords: 'kpi 构成 历史 溯源 达成率' },
  { path: '/review?tab=actuals', title: '实绩回流与模板导入', subtitle: '4通道回流状态、7表CSV模板校验与整批撤销', keywords: 'actuals import 实绩 回流 导入 模板 校验' },
  { path: '/review?tab=executive', title: '老板汇报包与大屏轮播', subtitle: '全屏轮播、打印PDF与限期只读分享链接', keywords: 'executive share 老板 汇报 分享 大屏' },
  { path: '/config', title: '系统配置中心', subtitle: '策略参数、主数据、行业包与连接器', keywords: 'config 配置 设置 主数据' },
  { path: '/onboarding', title: '开账向导', subtitle: '6 步初始化工厂、商品与产线约束', keywords: 'onboarding 开账 初始化' },
];

export function CommandPalette({ open, onClose, onOpenAi, onSelectEntity }: Props) {
  const overlayId = useId();
  const navigate = useNavigate();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [query, setQuery] = useState('');
  const [activeIdx, setActiveIdx] = useState(0);
  const [loading, setLoading] = useState(false);
  const [skus, setSkus] = useState<RawSku[]>([]);
  const [lines, setLines] = useState<RawLine[]>([]);
  const [mats, setMats] = useState<RawMat[]>([]);
  const [jobs, setJobs] = useState<RawJob[]>([]);
  const loadedRef = useRef(false);

  const closeSafely = useCallback(() => {
    setQuery('');
    setActiveIdx(0);
    onClose();
  }, [onClose]);

  useEffect(() => {
    if (!open) return;
    pushOverlay(overlayId);
    lockBodyScroll();
    setTimeout(() => inputRef.current?.focus(), 20);
    return () => {
      popOverlay(overlayId);
      unlockBodyScroll();
    };
  }, [open, overlayId]);

  useEffect(() => {
    if (!open || loadedRef.current) return;
    loadedRef.current = true;
    setLoading(true);
    Promise.allSettled([
      apiGet<{ items?: RawSku[]; skus?: RawSku[] } | RawSku[]>('/master-data/skus'),
      apiGet<{ items?: RawLine[]; lines?: RawLine[] } | RawLine[]>('/master-data/production-lines'),
      apiGet<{ items?: RawMat[]; materials?: RawMat[] } | RawMat[]>('/master-data/materials'),
      apiGet<{ jobs?: RawJob[]; work_orders?: RawJob[] }>('/aps/overview'),
    ])
      .then(([sRes, lRes, mRes, aRes]) => {
        if (sRes.status === 'fulfilled') {
          const d = sRes.value;
          setSkus(Array.isArray(d) ? d : (d.items ?? d.skus ?? []));
        }
        if (lRes.status === 'fulfilled') {
          const d = lRes.value;
          setLines(Array.isArray(d) ? d : (d.items ?? d.lines ?? []));
        }
        if (mRes.status === 'fulfilled') {
          const d = mRes.value;
          setMats(Array.isArray(d) ? d : (d.items ?? d.materials ?? []));
        }
        if (aRes.status === 'fulfilled') {
          const d = aRes.value;
          setJobs(d.jobs ?? d.work_orders ?? []);
        }
      })
      .finally(() => setLoading(false));
  }, [open]);

  const items = useMemo<CommandItem[]>(() => {
    const q = query.trim().toLowerCase();
    const list: CommandItem[] = [];

    list.push({
      id: 'ai-ask',
      category: 'AI 助手',
      title: q ? `向 AI 助手提问：「${query.trim()}」` : '打开 AI 排产助手（Cmd+J）',
      subtitle: '直接发起智能问答、急单评估或根因诊断',
      keywords: 'ai 助手 问答',
      onSelect: () => {
        const prompt = query.trim();
        closeSafely();
        onOpenAi(prompt || undefined);
      },
    });

    for (const p of STATIC_PAGES) {
      if (!q || `${p.title} ${p.subtitle} ${p.keywords} ${p.path}`.toLowerCase().includes(q)) {
        list.push({
          id: `page:${p.path}`,
          category: '页面导航',
          title: p.title,
          subtitle: `${p.path} · ${p.subtitle}`,
          keywords: p.keywords,
          onSelect: () => {
            closeSafely();
            navigate(p.path);
          },
        });
      }
    }

    for (const j of jobs.slice(0, 200)) {
      const moId = j.mo_id || '';
      if (!moId) continue;
      const hay = `${moId} ${j.sku_id || ''} ${j.sku_name || ''} ${j.line_code || ''}`.toLowerCase();
      if (!q || hay.includes(q)) {
        list.push({
          id: `mo:${moId}`,
          category: '工单 (MO)',
          title: `${moId} · ${j.sku_name || j.sku_id || ''}`,
          subtitle: `产线 ${j.line_code || '-'} · 计划量 ${Math.round(j.plan_qty || 0).toLocaleString()} 箱`,
          keywords: hay,
          onSelect: () => {
            onSelectEntity?.({ type: 'mo', id: moId, label: `${moId} (${j.sku_name || j.sku_id || ''})` });
            closeSafely();
            navigate(`/aps?mo=${encodeURIComponent(moId)}&line=${encodeURIComponent(j.line_code || '')}`);
          },
        });
      }
      if (list.length >= 24) break;
    }

    for (const l of lines) {
      const code = l.line_code || '';
      if (!code) continue;
      const hay = `${code} ${l.line_name || ''} ${l.factory_code || ''}`.toLowerCase();
      if (!q || hay.includes(q)) {
        list.push({
          id: `line:${code}`,
          category: '产线',
          title: `${code} · ${l.line_name || code}`,
          subtitle: `工厂 ${l.factory_code || '-'} · 跳转到 APS 对应泳道`,
          keywords: hay,
          onSelect: () => {
            onSelectEntity?.({ type: 'line', id: code, label: `${code} ${l.line_name || ''}`.trim() });
            closeSafely();
            navigate(`/aps?line=${encodeURIComponent(code)}`);
          },
        });
      }
    }

    for (const s of skus.slice(0, 120)) {
      const sid = s.sku_id || '';
      if (!sid) continue;
      const hay = `${sid} ${s.sku_name || ''} ${s.category || ''}`.toLowerCase();
      if (!q || hay.includes(q)) {
        list.push({
          id: `sku:${sid}`,
          category: '商品 (SKU)',
          title: `${sid} · ${s.sku_name || sid}`,
          subtitle: `${s.category || '标准商品'} · 跳转到需求预测`,
          keywords: hay,
          onSelect: () => {
            onSelectEntity?.({ type: 'sku', id: sid, label: `${sid} ${s.sku_name || ''}`.trim() });
            closeSafely();
            navigate(`/demand?sku=${encodeURIComponent(sid)}`);
          },
        });
      }
      if (list.length >= 36) break;
    }

    for (const m of mats.slice(0, 80)) {
      const mid = m.material_id || '';
      if (!mid) continue;
      const hay = `${mid} ${m.material_name || ''}`.toLowerCase();
      if (q && hay.includes(q)) {
        list.push({
          id: `mat:${mid}`,
          category: '物料',
          title: `${mid} · ${m.material_name || mid}`,
          subtitle: '跳转到库存与齐套中心',
          keywords: hay,
          onSelect: () => {
            closeSafely();
            navigate(`/inventory?q=${encodeURIComponent(mid)}`);
          },
        });
      }
      if (list.length >= 42) break;
    }

    return list.slice(0, 30);
  }, [query, jobs, lines, skus, mats, closeSafely, navigate, onOpenAi, onSelectEntity]);

  useEffect(() => {
    setActiveIdx(0);
  }, [query]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (!isTopOverlay(overlayId)) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        closeSafely();
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        setActiveIdx((i) => (items.length ? (i + 1) % items.length : 0));
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setActiveIdx((i) => (items.length ? (i - 1 + items.length) % items.length : 0));
      } else if (e.key === 'Enter' && items[activeIdx]) {
        e.preventDefault();
        items[activeIdx].onSelect();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, overlayId, items, activeIdx, closeSafely]);

  if (!open) return null;

  return createPortal(
    <div
      className="modal-backdrop cmdk-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="全局命令与业务对象速查面板"
      onClick={closeSafely}
    >
      <div className="cmdk-panel" onClick={(e) => e.stopPropagation()}>
        <div className="cmdk-input-row">
          <span className="cmdk-icon" aria-hidden="true">⌘</span>
          <input
            ref={inputRef}
            className="cmdk-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索工单 MO、商品 SKU、产线、物料或页面跳转…"
            aria-label="搜索业务对象或页面"
          />
          <kbd className="cmdk-kbd">ESC</kbd>
        </div>
        <div className="cmdk-list" role="listbox">
          {loading && items.length <= 10 && (
            <div className="cmdk-hint">正在索引工单、商品与产线…</div>
          )}
          {items.map((item, idx) => (
            <button
              key={item.id}
              type="button"
              role="option"
              aria-selected={idx === activeIdx}
              className={`cmdk-item ${idx === activeIdx ? 'is-active' : ''}`}
              onMouseEnter={() => setActiveIdx(idx)}
              onClick={item.onSelect}
            >
              <span className="cmdk-cat">{item.category}</span>
              <span className="cmdk-main">
                <span className="cmdk-title">{item.title}</span>
                <span className="cmdk-sub">{item.subtitle}</span>
              </span>
            </button>
          ))}
          {items.length === 0 && <div className="cmdk-hint">未找到匹配对象</div>}
        </div>
        <div className="cmdk-footer">
          <span>↑↓ 选择 · Enter 跳转 · Esc 关闭</span>
          <span>AI 助手快捷键：Cmd/Ctrl + J</span>
        </div>
      </div>
    </div>,
    document.body,
  );
}
