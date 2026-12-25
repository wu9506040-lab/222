import { useCallback, useEffect, useState } from 'react';
import { apiDelete, apiGet, apiPost, apiPut } from '../api/client';
import { useAppContext } from '../store/AppContext';
import { SlideDrawer } from './SlideDrawer';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from './PlanBranchDiffModal';

interface OneScreenFieldOption {
  value: string;
  label: string;
}

interface OneScreenField {
  key: string;
  label: string;
  value: string | number | boolean;
  type: 'bool' | 'int' | 'number' | 'text' | 'select';
  unit?: string;
  visibility: 'common' | 'advanced';
  help?: string;
  target: string;
  options?: OneScreenFieldOption[];
  min?: number;
  max?: number;
}

interface EventCalendarItem {
  event_id: string;
  event_name: string;
  event_type: string;
  start_date: string;
  end_date: string;
  uplift_pct: number;
  dip_pct: number;
  lead_weeks: number;
  tail_weeks: number;
  is_enabled: boolean;
}

interface OneScreenCard {
  card_id: string;
  title: string;
  summary: string;
  scope: string;
  badge: string;
  quick_toggle?: { key: string; target: string; value: boolean };
  applies_to_nodes: string[];
  special_editor?: 'event_calendar' | 'factor_wizard';
  events?: EventCalendarItem[];
  fields: OneScreenField[];
}

interface OneScreenDomain {
  domain_id: string;
  title: string;
  subtitle: string;
  icon: string;
  cards: OneScreenCard[];
}

interface OneScreenConfigPayload {
  active_pack_id: string;
  pack_label: string;
  pack_short_label: string;
  policy_updated_at: string;
  domains: OneScreenDomain[];
}

interface FactorBacktestResult {
  factor_name: string;
  target_nodes: string[];
  window_weeks: number;
  baseline_wape_pct: number;
  shadow_wape_pct: number;
  wape_gain_pct: number;
  min_required_gain_pct: number;
  recommended_publish: boolean;
  evaluated_skus: number;
}

const NODE_CN: Record<string, string> = {
  demand_week: '周度需求',
  forecast_factor: '预测因子',
  safety_stock: '安全库存',
  net_requirement: '净需求',
  kitting: '真实齐套',
  net_gap: '产销净缺口',
  capacity_bottleneck: '瓶颈负荷',
  wo_schedule: '工单排程',
};

const SCOPE_CN: Record<string, string> = {
  L1_platform: '平台红线',
  L2_industry: '行业规则',
  L3_tenant: '企业可调',
};

export default function OneScreenConfigHub({ onOpenDeepTab }: { onOpenDeepTab?: (tab: string) => void }) {
  const { currentUser, pushToast, refreshAll } = useAppContext();
  const [data, setData] = useState<OneScreenConfigPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [activeDomainId, setActiveDomainId] = useState('autonomy_schedule');
  const [viewMode, setViewMode] = useState<'common' | 'all'>('common');
  const [selectedCard, setSelectedCard] = useState<OneScreenCard | null>(null);
  const [draftValues, setDraftValues] = useState<Record<string, string | number | boolean>>({});
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [saving, setSaving] = useState(false);
  const [ssRecomputing, setSsRecomputing] = useState(false);
  const [previewBranch, setPreviewBranch] = useState<PlanBranchDiffRecord | null>(null);

  // 事件日历编辑态
  const [events, setEvents] = useState<EventCalendarItem[]>([]);
  const [newEvName, setNewEvName] = useState('');
  const [newEvStart, setNewEvStart] = useState('2027-03-15');
  const [newEvUplift, setNewEvUplift] = useState('20');

  // 4 步因子向导态
  const [wizardStep, setWizardStep] = useState<1 | 2 | 3 | 4>(1);
  const [wFactorName, setWFactorName] = useState('');
  const [wCat, setWCat] = useState('all');
  const [wNodes, setWNodes] = useState<string[]>(['demand_week', 'forecast_factor']);
  const [wBacktest, setWBacktest] = useState<FactorBacktestResult | null>(null);
  const [wBusy, setWBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiGet<OneScreenConfigPayload>('/config/one-screen');
      setData(res);
      const evCard = res.domains
        .flatMap((d) => d.cards)
        .find((c) => c.special_editor === 'event_calendar');
      if (evCard?.events) setEvents(evCard.events);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '加载一屏配置失败');
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    void load();
  }, [load]);

  const openCardDrawer = (card: OneScreenCard) => {
    const init: Record<string, string | number | boolean> = {};
    card.fields.forEach((f) => {
      init[f.key] = f.value;
    });
    setDraftValues(init);
    setShowAdvanced(false);
    setWizardStep(1);
    setWBacktest(null);
    setSelectedCard(card);
  };

  const handleSaveCard = async (preview: boolean) => {
    if (!selectedCard) return;
    setSaving(true);
    try {
      const res = await apiPost<{ saved: boolean; preview_branch?: boolean; branch?: PlanBranchDiffRecord; config: OneScreenConfigPayload }>(
        '/config/one-screen/save',
        {
          card_id: selectedCard.card_id,
          updates: draftValues,
          preview_branch: preview,
          actor: currentUser.display_name,
        },
      );
      setData(res.config);
      if (preview && res.branch) {
        setPreviewBranch(res.branch);
      } else {
        pushToast('ok', `「${selectedCard.title}」已保存并即时联动生效`);
        setSelectedCard(null);
        refreshAll();
      }
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '保存配置失败');
    } finally {
      setSaving(false);
    }
  };

  const handleQuickToggle = async (card: OneScreenCard) => {
    if (!card.quick_toggle) return;
    try {
      const nextVal = !card.quick_toggle.value;
      const res = await apiPost<{ config: OneScreenConfigPayload }>('/config/one-screen/save', {
        card_id: card.card_id,
        updates: { [card.quick_toggle.key]: nextVal },
        preview_branch: false,
        actor: currentUser.display_name,
      });
      setData(res.config);
      pushToast('ok', `「${card.title}」已${nextVal ? '开启' : '关闭'}`);
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '切换失败');
    }
  };

  const handleRecomputeDdmrp = async () => {
    setSsRecomputing(true);
    try {
      const res = await apiPost<{ summary?: { model_rows_computed?: number; shelf_capped_count?: number } }>(
        '/safety-stock/recompute',
        { factory: 'all', horizon_weeks: 8, via_branch: false, actor: currentUser.display_name },
      );
      const s = res.summary || {};
      pushToast('ok', `已重算 DDMRP 红/黄/绿三色安全带：生成 ${s.model_rows_computed ?? 0} 条周计划（效期封顶 ${s.shelf_capped_count ?? 0} 条）`);
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '重算 DDMRP 安全带失败');
    } finally {
      setSsRecomputing(false);
    }
  };

  const handleRestoreDefaults = async () => {
    try {
      const res = await apiPost<{ config: OneScreenConfigPayload }>('/config/one-screen/restore-defaults', {
        actor: currentUser.display_name,
      });
      setData(res.config);
      pushToast('ok', '已一键恢复当前行业包默认配置');
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '恢复默认失败');
    }
  };

  const handleAddEvent = async () => {
    if (!newEvName.trim()) return;
    try {
      await apiPost('/event-calendar', {
        event_name: newEvName.trim(),
        event_type: 'custom',
        start_date: newEvStart,
        end_date: newEvStart,
        uplift_pct: Number(newEvUplift) || 0,
        lead_weeks: 3,
        tail_weeks: 1,
        actor: currentUser.display_name,
      });
      setNewEvName('');
      pushToast('ok', '已新增企业事件节点，重算安全库存后自动生效');
      void load();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '新增事件失败');
    }
  };

  const handleUpdateEventUplift = async (ev: EventCalendarItem, upliftPct: number) => {
    try {
      await apiPut(`/event-calendar/${encodeURIComponent(ev.event_id)}`, {
        ...ev,
        uplift_pct: upliftPct,
        actor: currentUser.display_name,
      });
      pushToast('ok', `已更新「${ev.event_name}」抬升比例为 ${upliftPct}%`);
      void load();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '更新事件失败');
    }
  };

  const handleDeleteEvent = async (eventId: string) => {
    try {
      await apiDelete(`/event-calendar/${encodeURIComponent(eventId)}`);
      pushToast('ok', '已删除事件节点');
      void load();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '删除事件失败');
    }
  };

  const handleWizardStep3Backtest = async () => {
    if (!wFactorName.trim()) {
      pushToast('warn', '请先输入因子名称');
      return;
    }
    setWBusy(true);
    try {
      await apiPost('/factors/studio/definitions', {
        factor_name: wFactorName.trim(),
        factor_type: '企业自建',
        source_mode: 'auto_derived',
        future_availability: 'known_future',
        applicable_categories: [wCat],
        formula_spec: { kind: 'promo_calendar' },
        is_enabled: true,
        owner: currentUser.display_name,
      });
      const bt = await apiPost<FactorBacktestResult>('/factors/studio/shadow-backtest', {
        factor_name: wFactorName.trim(),
        target_nodes: wNodes,
      });
      setWBacktest(bt);
      setWizardStep(3);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '影子回测失败');
    } finally {
      setWBusy(false);
    }
  };

  const handleWizardStep4Publish = async () => {
    if (!wFactorName.trim()) return;
    setWBusy(true);
    try {
      const res = await apiPost<{ branch?: PlanBranchDiffRecord }>('/factors/studio/publish', {
        factor_name: wFactorName.trim(),
        target_nodes: wNodes,
        via_branch: true,
        actor: currentUser.display_name,
      });
      setWizardStep(4);
      pushToast('ok', `因子「${wFactorName.trim()}」已发布并写入 factor_contributions`);
      if (res.branch) setPreviewBranch(res.branch);
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '发布因子失败');
    } finally {
      setWBusy(false);
    }
  };

  if (loading && !data) {
    return <div className="empty-state">正在加载一屏 1-2-3 级配置中心…</div>;
  }
  if (!data) {
    return <div className="empty-state">暂无配置数据</div>;
  }

  const activeDomain = data.domains.find((d) => d.domain_id === activeDomainId) || data.domains[0];
  const visibleCards = activeDomain.cards.filter((c) => viewMode === 'all' || c.badge !== '高级');
  const commonFields = (selectedCard?.fields || []).filter((f) => f.visibility === 'common');
  const advancedFields = (selectedCard?.fields || []).filter((f) => f.visibility === 'advanced');

  const renderFieldControl = (f: OneScreenField) => {
    const val = draftValues[f.key];
    if (f.type === 'bool') {
      return (
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 12.5 }}>
          <input
            type="checkbox"
            checked={Boolean(val)}
            onChange={(e) => setDraftValues((prev) => ({ ...prev, [f.key]: e.target.checked }))}
          />
          <span>{val ? '已开启' : '已关闭'}</span>
        </label>
      );
    }
    if (f.type === 'select') {
      return (
        <select
          className="text-input"
          value={String(val ?? '')}
          onChange={(e) => setDraftValues((prev) => ({ ...prev, [f.key]: e.target.value }))}
        >
          {(f.options || []).map((o) => (
            <option key={o.value} value={o.value}>{o.label}</option>
          ))}
        </select>
      );
    }
    return (
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <input
          className="text-input"
          type={f.type === 'text' ? 'text' : 'number'}
          min={f.min}
          max={f.max}
          value={String(val ?? '')}
          onChange={(e) =>
            setDraftValues((prev) => ({
              ...prev,
              [f.key]: f.type === 'text' ? e.target.value : Number(e.target.value),
            }))
          }
          style={{ width: f.type === 'text' ? '100%' : 140 }}
        />
        {f.unit && <span style={{ fontSize: 12, color: 'var(--muted)' }}>{f.unit}</span>}
      </div>
    );
  };

  return (
    <div
      data-testid="v15-one-screen-config"
      style={{
        display: 'grid',
        gridTemplateColumns: '216px minmax(0, 1fr)',
        gap: 16,
        minHeight: 540,
        alignItems: 'stretch',
      }}
    >
      {/* 第 1 级：左侧 5 域极简导航 */}
      <aside className="card" style={{ padding: 12, display: 'flex', flexDirection: 'column', gap: 6 }}>
        <div style={{ fontSize: 12, fontWeight: 700, color: '#475569', padding: '4px 8px 6px' }}>
          第 1 级 · 选择配置域
        </div>
        {data.domains.map((dom) => {
          const active = dom.domain_id === activeDomain.domain_id;
          return (
            <button
              key={dom.domain_id}
              type="button"
              onClick={() => setActiveDomainId(dom.domain_id)}
              style={{
                textAlign: 'left',
                padding: '10px 12px',
                borderRadius: 8,
                border: active ? '1px solid #bfdbfe' : '1px solid transparent',
                background: active ? '#eff6ff' : 'transparent',
                color: active ? '#1d4ed8' : '#1e293b',
                cursor: 'pointer',
                display: 'flex',
                flexDirection: 'column',
                gap: 2,
              }}
            >
              <span style={{ fontSize: 13, fontWeight: 700 }}>{dom.title}</span>
              <span style={{ fontSize: 11, color: active ? '#3b82f6' : '#64748b' }}>
                {dom.cards.length} 项策略卡片
              </span>
            </button>
          );
        })}
        {onOpenDeepTab && (
          <div style={{ marginTop: 'auto', paddingTop: 10, borderTop: '1px solid var(--line-soft)', display: 'flex', flexDirection: 'column', gap: 6 }}>
            <button
              type="button"
              className="btn btn-sm"
              style={{ width: '100%' }}
              onClick={() => onOpenDeepTab('lines')}
            >
              工艺与三层节拍管理 →
            </button>
            <button
              type="button"
              className="btn btn-sm"
              style={{ width: '100%' }}
              onClick={() => onOpenDeepTab('features')}
            >
              进入特征全表 →
            </button>
          </div>
        )}
      </aside>

      {/* 第 2 级：右侧 2×3 摘要卡片网格 */}
      <section style={{ display: 'flex', flexDirection: 'column', gap: 12, minWidth: 0 }}>
        <div
          className="card"
          style={{
            padding: '12px 16px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 12,
            flexWrap: 'wrap',
          }}
        >
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <h3 style={{ margin: 0, fontSize: 15, color: '#0f172a' }}>{activeDomain.title}</h3>
              <span className="pill pill-info">{data.pack_short_label}默认</span>
            </div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 2 }}>{activeDomain.subtitle}</div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <div className="segmented" style={{ display: 'inline-flex', border: '1px solid #cbd5e1', borderRadius: 7, overflow: 'hidden' }}>
              <button
                type="button"
                className="btn btn-sm"
                style={{ border: 'none', borderRadius: 0, background: viewMode === 'common' ? '#1d4ed8' : '#fff', color: viewMode === 'common' ? '#fff' : '#334155' }}
                onClick={() => setViewMode('common')}
              >
                常用
              </button>
              <button
                type="button"
                className="btn btn-sm"
                style={{ border: 'none', borderRadius: 0, background: viewMode === 'all' ? '#1d4ed8' : '#fff', color: viewMode === 'all' ? '#fff' : '#334155' }}
                onClick={() => setViewMode('all')}
              >
                全部 ({activeDomain.cards.length})
              </button>
            </div>
            <button type="button" className="btn btn-sm" onClick={() => void handleRestoreDefaults()}>
              恢复行业默认
            </button>
          </div>
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
            gap: 12,
          }}
        >
          {visibleCards.map((card) => (
            <div
              key={card.card_id}
              className="card"
              style={{
                padding: '16px',
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'space-between',
                gap: 14,
                minHeight: 158,
              }}
            >
              <div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                  <div style={{ fontSize: 13.5, fontWeight: 700, color: '#0f172a' }}>{card.title}</div>
                  <span className={`pill ${card.badge === '安全红线' ? 'pill-err' : card.badge === '高级' ? 'pill-neutral' : 'pill-ok'}`}>
                    {card.badge}
                  </span>
                </div>
                <div style={{ fontSize: 12.5, color: '#475569', marginTop: 8, lineHeight: 1.55 }}>
                  {card.summary}
                </div>
                {card.applies_to_nodes.length > 0 && (
                  <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginTop: 8 }}>
                    {card.applies_to_nodes.slice(0, 3).map((nid) => (
                      <span key={nid} className="pill pill-neutral" style={{ fontSize: 10.5 }}>
                        影响：{NODE_CN[nid] || nid}
                      </span>
                    ))}
                  </div>
                )}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                {card.quick_toggle ? (
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={card.quick_toggle.value}
                      onChange={() => void handleQuickToggle(card)}
                    />
                    <span>{card.quick_toggle.value ? '已启用' : '已关闭'}</span>
                  </label>
                ) : (
                  <span style={{ fontSize: 11, color: 'var(--muted)' }}>{SCOPE_CN[card.scope] || card.scope}</span>
                )}
                <button type="button" className="btn btn-sm btn-primary" onClick={() => openCardDrawer(card)}>
                  精调 →
                </button>
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* 第 3 级：右侧 520px 精调抽屉 */}
      <SlideDrawer
        open={Boolean(selectedCard)}
        onClose={() => setSelectedCard(null)}
        title={selectedCard?.title || ''}
        subtitle={selectedCard?.summary || ''}
        width={520}
      >
        {selectedCard && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            {/* 特殊编辑器：事件日历 CRUD */}
            {selectedCard.special_editor === 'event_calendar' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <div style={{ fontSize: 12.5, fontWeight: 700 }}>预置 7 大节日与企业自有事件</div>
                <table className="data-table" style={{ fontSize: 12 }}>
                  <thead>
                    <tr>
                      <th>事件名</th>
                      <th>日期</th>
                      <th>抬升 %</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {events.map((ev) => (
                      <tr key={ev.event_id}>
                        <td><strong>{ev.event_name}</strong></td>
                        <td className="tnum">{ev.start_date}</td>
                        <td>
                          <input
                            type="number"
                            className="text-input"
                            style={{ width: 68, padding: '2px 6px' }}
                            defaultValue={ev.uplift_pct}
                            onBlur={(e) => {
                              const next = Number(e.target.value);
                              if (Number.isFinite(next) && next !== ev.uplift_pct) {
                                void handleUpdateEventUplift(ev, next);
                              }
                            }}
                          />
                        </td>
                        <td>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => void handleDeleteEvent(ev.event_id)}
                          >
                            删除
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', paddingTop: 6, borderTop: '1px solid var(--line-soft)' }}>
                  <input className="text-input" style={{ width: 130 }} placeholder="新增活动名" value={newEvName} onChange={(e) => setNewEvName(e.target.value)} />
                  <input className="text-input" type="date" value={newEvStart} onChange={(e) => setNewEvStart(e.target.value)} />
                  <input className="text-input" type="number" style={{ width: 70 }} value={newEvUplift} onChange={(e) => setNewEvUplift(e.target.value)} />
                  <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleAddEvent()}>+ 新增</button>
                </div>
              </div>
            )}

            {/* 特殊编辑器：4 步因子工坊向导 */}
            {selectedCard.special_editor === 'factor_wizard' && (
              <div className="card" style={{ padding: 12, background: '#f8fafc', display: 'flex', flexDirection: 'column', gap: 10 }}>
                <div style={{ display: 'flex', gap: 6, fontSize: 11.5 }}>
                  {[1, 2, 3, 4].map((st) => (
                    <span
                      key={st}
                      className={`pill ${wizardStep === st ? 'pill-info' : wizardStep > st ? 'pill-ok' : 'pill-neutral'}`}
                    >
                      {st}. {st === 1 ? '定义' : st === 2 ? '绑节点' : st === 3 ? '影子回测' : '发布'}
                    </span>
                  ))}
                </div>
                {wizardStep === 1 && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <input className="text-input" placeholder="输入新因子名称（如：开学季脉冲）" value={wFactorName} onChange={(e) => setWFactorName(e.target.value)} />
                    <select className="text-input" value={wCat} onChange={(e) => setWCat(e.target.value)}>
                      <option value="all">适用品类：全品类</option>
                      <option value="礼盒">礼盒</option>
                      <option value="饮料">饮料</option>
                      <option value="坚果">坚果</option>
                    </select>
                    <button type="button" className="btn btn-sm btn-primary" onClick={() => setWizardStep(2)}>
                      下一步：绑定作用节点 →
                    </button>
                  </div>
                )}
                {wizardStep === 2 && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <div style={{ fontSize: 12, color: '#334155' }}>勾选该因子影响的确定性计算节点：</div>
                    <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', fontSize: 12 }}>
                      {['demand_week', 'forecast_factor', 'safety_stock'].map((nid) => (
                        <label key={nid} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          <input
                            type="checkbox"
                            checked={wNodes.includes(nid)}
                            onChange={(e) =>
                              setWNodes((prev) =>
                                e.target.checked ? [...prev, nid] : prev.filter((x) => x !== nid),
                              )
                            }
                          />
                          <span>{NODE_CN[nid] || nid}</span>
                        </label>
                      ))}
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <button type="button" className="btn btn-sm" onClick={() => setWizardStep(1)}>← 上一步</button>
                      <button type="button" className="btn btn-sm btn-primary" disabled={wBusy} onClick={() => void handleWizardStep3Backtest()}>
                        {wBusy ? '回测计算中…' : '下一步：执行影子回测 →'}
                      </button>
                    </div>
                  </div>
                )}
                {wizardStep >= 3 && wBacktest && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12 }}>
                    <div style={{ padding: 10, background: '#fff', borderRadius: 6, border: '1px solid #e2e8f0' }}>
                      <div>基准 WAPE：<strong>{wBacktest.baseline_wape_pct}%</strong> → 影子 WAPE：<strong>{wBacktest.shadow_wape_pct}%</strong></div>
                      <div>改善幅度：<strong>{wBacktest.wape_gain_pct >= 0 ? '+' : ''}{wBacktest.wape_gain_pct} pp</strong>（最低门槛 {wBacktest.min_required_gain_pct} pp）</div>
                      <div style={{ marginTop: 4 }}>
                        <span className={`pill ${wBacktest.recommended_publish ? 'pill-ok' : 'pill-warn'}`}>
                          {wBacktest.recommended_publish ? '推荐发布' : '未达改善门槛'}
                        </span>
                      </div>
                    </div>
                    {wizardStep === 3 && (
                      <button type="button" className="btn btn-sm btn-primary" disabled={wBusy} onClick={() => void handleWizardStep4Publish()}>
                        {wBusy ? '发布中…' : '第 4 步：发布进下一版预测分支'}
                      </button>
                    )}
                    {wizardStep === 4 && (
                      <div className="pill pill-ok">已发布！factor_contributions 与 TraceDrawer 已同步可见。</div>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* 常用参数（默认展开） */}
            {commonFields.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <div style={{ fontSize: 12.5, fontWeight: 700, color: '#0f172a' }}>常用参数</div>
                {commonFields.map((f) => (
                  <div key={f.key} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <div style={{ fontSize: 12, fontWeight: 600, color: '#334155' }}>{f.label}</div>
                    {renderFieldControl(f)}
                    {f.help && <div style={{ fontSize: 11, color: 'var(--muted)' }}>{f.help}</div>}
                  </div>
                ))}
              </div>
            )}

            {/* 高级策略（默认折叠） */}
            {advancedFields.length > 0 && (
              <div style={{ borderTop: '1px solid var(--line-soft)', paddingTop: 10 }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setShowAdvanced((v) => !v)}
                >
                  {showAdvanced ? '收起高级策略 ▲' : `展开高级策略（${advancedFields.length} 项）▼`}
                </button>
                {showAdvanced && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginTop: 10 }}>
                    {advancedFields.map((f) => (
                      <div key={f.key} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                        <div style={{ fontSize: 12, fontWeight: 600, color: '#334155' }}>{f.label}</div>
                        {renderFieldControl(f)}
                        {f.help && <div style={{ fontSize: 11, color: 'var(--muted)' }}>{f.help}</div>}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {selectedCard.applies_to_nodes.length > 0 && (
              <div style={{ fontSize: 11.5, color: 'var(--muted)', paddingTop: 8, borderTop: '1px solid var(--line-soft)' }}>
                影响计算节点：{selectedCard.applies_to_nodes.map((n) => NODE_CN[n] || n).join('、')}
              </div>
            )}

            {selectedCard.fields.length > 0 && (
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, paddingTop: 8, flexWrap: 'wrap' }}>
                <div>
                  {selectedCard.card_id === 'safety_stock_sl' && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={ssRecomputing}
                      onClick={() => void handleRecomputeDdmrp()}
                    >
                      {ssRecomputing ? '重算中…' : '⚡ 立即重算 DDMRP 三色安全带'}
                    </button>
                  )}
                </div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <button type="button" className="btn" disabled={saving} onClick={() => void handleSaveCard(true)}>
                    试算分支影响
                  </button>
                  <button type="button" className="btn btn-primary" disabled={saving} onClick={() => void handleSaveCard(false)}>
                    {saving ? '保存中…' : '保存生效'}
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
      </SlideDrawer>

      <PlanBranchDiffModal
        open={Boolean(previewBranch)}
        branch={previewBranch}
        onClose={() => setPreviewBranch(null)}
        onBranchChange={(next) => setPreviewBranch(next)}
        onMerged={() => {
          setPreviewBranch(null);
          pushToast('ok', '配置分支已合并生效');
          void load();
        }}
      />
    </div>
  );
}
