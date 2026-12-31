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
  category: 'AI 助手' | '页面导航' | '配置与建模' | '工单 (MO)' | '商品 (SKU)' | '产线' | '物料';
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


const CONFIG_AND_MODELING_ITEMS: Array<{ path: string; title: string; subtitle: string; keywords: string }> = [
  { path: '/config?tab=overview', title: '配置总览与一屏治理', subtitle: '系统配置中心 · 全局参数健康度', keywords: 'config overview 配置 总览' },
  { path: '/config?tab=lines', title: '产线与主数据配置', subtitle: '工厂、产线产能、商品 SKU 与物料', keywords: 'config lines master 产线 主数据 sku' },
  { path: '/config?tab=calendar', title: '工厂日历与班次配置', subtitle: '工作日历、法定假日、三班倒与检修', keywords: 'config calendar 日历 班次 检修' },
  { path: '/config?tab=changeover', title: '换型矩阵与 CIP 清洗规则', subtitle: '切换耗时、过敏原顺序与清洗成本', keywords: 'config changeover cip 换型 清洗' },
  { path: '/config?tab=rules', title: '排程策略与安全库存规则', subtitle: '冻结期、服务水平、加班与缺料权重', keywords: 'config rules policy 策略 规则 冻结 安全库存' },
  { path: '/config?tab=features', title: '功能特性与扩展注册表', subtitle: '行业能力开关与模块清单', keywords: 'config features 功能 开关' },
  { path: '/config?tab=data', title: '连接器与 ERP/MES 数据接入', subtitle: 'Outbox 同步、导入模板与数据源', keywords: 'config data erp mes 连接器 同步' },
  { path: '/config?tab=modeling&sub=m1', title: 'M1 产品族与同源翻包', subtitle: '建模中心 · 产品族归集与同源半成品转包装', keywords: 'm1 产品族 同源 翻包 modeling' },
  { path: '/config?tab=modeling&sub=m2', title: 'M2 半成品与前道工序', subtitle: '建模中心 · SFG 库存、前道工单与有效 V 组', keywords: 'm2 半成品 sfg 前道 modeling' },
  { path: '/config?tab=modeling&sub=m3', title: 'M3 经销商压货预警', subtitle: '建模中心 · 渠道库存、动销率与压货红灯', keywords: 'm3 经销商 渠道 压货 modeling' },
  { path: '/config?tab=modeling&sub=m4', title: 'M4 促销全生命周期', subtitle: '建模中心 · 促销增量预测与赠品配额', keywords: 'm4 促销 活动 赠品 modeling' },
  { path: '/config?tab=modeling&sub=m5', title: 'M5 换线 / 过敏原 / CIP', subtitle: '建模中心 · 过敏原排序与强制 CIP 规则', keywords: 'm5 换线 过敏原 cip modeling' },
  { path: '/config?tab=modeling&sub=m6', title: 'M6 OEE 三率产能', subtitle: '建模中心 · 时间开动率 × 性能开动率 × 良品率', keywords: 'm6 oee 产能 良品率 modeling' },
  { path: '/config?tab=modeling&sub=m7', title: 'M7 FEFO 与临期处置', subtitle: '建模中心 · KA 允收期拦截与临期处置工单', keywords: 'm7 fefo 临期 效期 处置 modeling' },
  { path: '/config?tab=modeling&sub=m8', title: 'M8 模具寿命与保养', subtitle: '建模中心 · 模次计数、保养预警与更换周期', keywords: 'm8 模具 寿命 保养 modeling' },
  { path: '/config?tab=modeling&sub=m9', title: 'M9 人力技能认证', subtitle: '建模中心 · 岗位技能矩阵与缺口预警', keywords: 'm9 人力 技能 认证 班组 modeling' },
  { path: '/config?tab=modeling&sub=m10', title: 'M10 能源峰谷 / 蒸汽约束', subtitle: '建模中心 · 峰谷电价、蒸汽负荷与节能排产', keywords: 'm10 能源 峰谷 蒸汽 电价 modeling' },
  { path: '/config?tab=modeling&sub=m11', title: 'M11 供应商阶梯价与交期', subtitle: '建模中心 · MOQ、阶梯报价与准交率', keywords: 'm11 供应商 阶梯价 moq modeling' },
  { path: '/config?tab=modeling&sub=m13', title: 'M13 客户多行 PO 与锁定', subtitle: '建模中心 · 客户主档、多行采购订单与交付追踪', keywords: 'm13 客户 po 订单 modeling' },
  { path: '/config?tab=modeling&sub=m14', title: 'M14 BOM 版本与批次谱系', subtitle: '建模中心 · BOM 锁定、正反向追溯与客户批号锁定', keywords: 'm14 bom 版本 谱系 追溯 modeling' },
  { path: '/config?tab=modeling&sub=m15', title: 'M15 联副产品与返工规则', subtitle: '建模中心 · 联产品产出比与返工折损', keywords: 'm15 联副产品 返工 modeling' },
  { path: '/config?tab=modeling&sub=m16', title: 'M16 多厂调拨在途', subtitle: '建模中心 · 跨厂调拨单、在途时长与运费', keywords: 'm16 调拨 在途 多厂 modeling' },
  { path: '/config?tab=modeling&sub=m17', title: 'M17 委外 OEM 代工', subtitle: '建模中心 · 委外产能、加工费与来料核销', keywords: 'm17 委外 oem 代工 modeling' },
  { path: '/config?tab=modeling&sub=m18', title: 'M18 质量 MRB 与 8D 闭环', subtitle: '建模中心 · 质检隔离、MRB 评审与 8D 整改', keywords: 'm18 质量 mrb 8d 隔离 modeling' },
  { path: '/config?tab=modeling&sub=m19', title: 'M19 成本差异与毛利分析', subtitle: '建模中心 · 标准成本 vs 实际成本偏差与低毛利预警', keywords: 'm19 成本 差异 毛利 modeling' },
  { path: '/config?tab=modeling&sub=m22', title: 'M22 NPI 爬坡与 EOL 退市', subtitle: '建模中心 · 新品爬坡良率与退市呆滞风险', keywords: 'm22 npi eol 新品 退市 modeling' },
  { path: '/config?tab=modeling&sub=m23', title: 'M23 物流配载与温区管理', subtitle: '建模中心 · 冷链温区、满载率与配载优化', keywords: 'm23 物流 配载 温区 冷链 modeling' },
  { path: '/config?tab=modeling&sub=m24', title: 'M24 设备 PM 与备件库存', subtitle: '建模中心 · 预防性维护计划与关键备件短缺', keywords: 'm24 设备 pm 备件 保养 modeling' },
  { path: '/config?tab=modeling&sub=m25', title: 'M25 ESG 碳排与合规证照', subtitle: '建模中心 · Scope1/2 碳排、绿电占比与证照效期', keywords: 'm25 esg 碳排 绿电 证照 modeling' },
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


    for (const c of CONFIG_AND_MODELING_ITEMS) {
      if (q && `${c.title} ${c.subtitle} ${c.keywords} ${c.path}`.toLowerCase().includes(q)) {
        list.push({
          id: `cfg:${c.path}`,
          category: '配置与建模',
          title: c.title,
          subtitle: c.subtitle,
          keywords: c.keywords,
          onSelect: () => {
            closeSafely();
            navigate(c.path);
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
