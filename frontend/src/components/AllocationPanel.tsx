import { useEffect, useMemo, useState } from 'react';
import { apiGet, apiPost, apiPut, fmtNum } from '../api/client';
import { useAppContext, useCapabilities, useUnitConfig } from '../store/AppContext';

export interface AllocationSkuOption {
  sku_id: string;
  sku_name: string;
  dos_days?: number;
  status?: string;
}

interface AllocationPanelProps {
  factory?: string;
  products?: AllocationSkuOption[];
  onOpenConfig?: () => void;
}

interface AllocationRule {
  sku_id: string;
  channel_name: string;
  priority_rank: number;
  share_pct: number;
  updated_at?: string;
}

interface SimItem {
  channel_name: string;
  priority_rank: number;
  share_pct: number;
  protected_cap_qty: number;
  demand_qty: number;
  allocated_qty: number;
  unmet_qty: number;
  fill_rate_pct: number;
  status: string;
}

export default function AllocationPanel({
  factory = 'all',
  products = [],
  onOpenConfig,
}: AllocationPanelProps = {}) {
  const { pushToast } = useAppContext();
  const { isEnabled } = useCapabilities();
  const { baseUom } = useUnitConfig();

  const [rules, setRules] = useState<AllocationRule[]>([]);
  const [simQty, setSimQty] = useState<number>(800);
  const [selectedSku, setSelectedSku] = useState<string>('');
  const [simResult, setSimResult] = useState<{ overall_fill_rate_pct: number; items: SimItem[] } | null>(null);
  const [saving, setSaving] = useState(false);
  const [simLoading, setSimLoading] = useState(false);

  const enabled = isEnabled('cap_allocation');

  const sortedSkus = useMemo(() => {
    const list = [...products];
    list.sort((a, b) => Number(a.dos_days ?? 999) - Number(b.dos_days ?? 999));
    return list;
  }, [products]);

  useEffect(() => {
    const nextDefault = sortedSkus[0]?.sku_id || '';
    setSelectedSku((cur) => (cur && sortedSkus.some((s) => s.sku_id === cur) ? cur : nextDefault));
    setSimResult(null);
  }, [factory, sortedSkus]);

  useEffect(() => {
    if (!enabled) return;
    apiGet<{ rules: AllocationRule[] }>('/allocation/rules?sku_id=*')
      .then((res) => setRules(res?.rules || []))
      .catch(() => setRules([]));
  }, [enabled]);

  if (!enabled) {
    return (
      <section className="card" style={{ padding: 20, marginTop: 12, textAlign: 'center' }} data-allocation-disabled="1">
        <h3 style={{ margin: '0 0 6px', fontSize: 15, color: '#0f172a' }}>缺货保供与渠道配额（Allocation）未开启</h3>
        <div className="muted" style={{ fontSize: 12.5, marginBottom: 12 }}>
          当前已在配置中心关闭 <code>cap_allocation</code> 能力开关；开启后可按渠道优先级与保供比例控制 ATP 承诺上限。
        </div>
        {onOpenConfig && (
          <button type="button" className="btn btn-sm btn-primary" onClick={onOpenConfig}>
            前往配置中心开启 →
          </button>
        )}
      </section>
    );
  }

  const totalPct = Math.round(rules.reduce((s, r) => s + Number(r.share_pct || 0), 0) * 10) / 10;

  const handleSave = async () => {
    if (Math.abs(totalPct - 100) > 0.5) {
      pushToast('err', `各渠道配额比例之和必须为 100%（当前 ${totalPct}%）`);
      return;
    }
    setSaving(true);
    try {
      const res = await apiPut<{ rules: AllocationRule[] }>('/allocation/rules', {
        sku_id: '*',
        rules,
      });
      setRules(res?.rules || rules);
      pushToast('ok', '已更新全局缺货保供配额策略，ATP 承诺上限实时生效');
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '保存配额规则失败');
    } finally {
      setSaving(false);
    }
  };

  const handleSimulate = async () => {
    setSimLoading(true);
    try {
      const targetSku = selectedSku || sortedSkus[0]?.sku_id || '';
      if (!targetSku) {
        setSimLoading(false);
        return;
      }
      const res = await apiPost<{ overall_fill_rate_pct: number; items: SimItem[] }>('/allocation/simulate', {
        sku_id: targetSku,
        total_available_qty: simQty,
      });
      setSimResult(res || null);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '缺货分货试算失败');
    } finally {
      setSimLoading(false);
    }
  };

  return (
    <section
      className="card"
      style={{
        padding: 16,
        marginTop: 14,
        border: '1px solid rgba(217, 119, 6, 0.25)',
        background: 'linear-gradient(180deg, rgba(255, 251, 235, 0.55) 0%, #ffffff 48%)',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 12 }}>
        <div>
          <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: '#0f172a' }}>
            缺货保供与渠道配额策略 (Allocation)
          </h3>
          <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
            当产能或现货紧张时，按渠道优先级与保供比例自动分配 ATP 上限，防止先到先得抢光核心客户货源。
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span className={`pill ${Math.abs(totalPct - 100) <= 0.5 ? 'ok' : 'warn'}`} style={{ fontSize: 11.5 }}>
            配额合计：{totalPct}%
          </span>
          <button type="button" className="btn primary" disabled={saving} onClick={() => void handleSave()}>
            {saving ? '保存中…' : '保存配额规则'}
          </button>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 10, marginBottom: 14 }}>
        {rules.map((r, idx) => (
          <div
            key={r.channel_name}
            style={{
              padding: '10px 12px',
              borderRadius: 8,
              border: '1px solid #e2e8f0',
              background: '#ffffff',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
              <span style={{ fontWeight: 700, fontSize: 13, color: '#0f172a' }}>{r.channel_name}</span>
              <span className="pill" style={{ fontSize: 10.5 }}>优先级 P{r.priority_rank}</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span className="muted" style={{ fontSize: 11.5 }}>保供比例</span>
              <input
                type="number"
                className="input"
                min={0}
                max={100}
                step={5}
                value={r.share_pct}
                onChange={(e) => {
                  const val = Math.max(0, Math.min(100, Number(e.target.value) || 0));
                  setRules((prev) => prev.map((it, i) => (i === idx ? { ...it, share_pct: val } : it)));
                }}
                style={{ width: 68, padding: '3px 6px', fontSize: 12.5 }}
              />
              <span className="muted" style={{ fontSize: 12 }}>%</span>
            </div>
          </div>
        ))}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', paddingTop: 10, borderTop: '1px dashed #cbd5e1' }}>
        <span style={{ fontSize: 12.5, fontWeight: 600, color: '#334155' }}>紧产能分货试算：</span>
        {sortedSkus.length > 0 && (
          <select
            className="v3-select"
            aria-label="选择试算 SKU"
            value={selectedSku}
            onChange={(e) => { setSelectedSku(e.target.value); setSimResult(null); }}
            style={{ maxWidth: 240 }}
          >
            {sortedSkus.slice(0, 60).map((s) => (
              <option key={s.sku_id} value={s.sku_id}>
                {s.sku_id} · {s.sku_name}{typeof s.dos_days === 'number' ? `（DOS ${s.dos_days}天）` : ''}
              </option>
            ))}
          </select>
        )}
        <span style={{ fontSize: 12.5, color: '#475569' }}>假设总可用量</span>
        <input
          type="number"
          className="input"
          value={simQty}
          min={50}
          step={100}
          onChange={(e) => setSimQty(Math.max(50, Number(e.target.value) || 500))}
          style={{ width: 100 }}
        />
        <span className="muted" style={{ fontSize: 12 }}>{baseUom}</span>
        <button type="button" className="btn" disabled={simLoading} onClick={() => void handleSimulate()}>
          {simLoading ? '试算中…' : '运行分货试算'}
        </button>
        {simResult && (
          <span className="pill ok" style={{ fontSize: 11.5 }}>
            综合满足率 {fmtNum(simResult.overall_fill_rate_pct, 1)}%
          </span>
        )}
      </div>

      {simResult && simResult.items?.length > 0 && (
        <div style={{ marginTop: 10, overflowX: 'auto' }}>
          <table className="tbl" style={{ fontSize: 12 }}>
            <thead>
              <tr>
                <th>渠道</th>
                <th>优先级</th>
                <th>保供配额 ({baseUom})</th>
                <th>渠道需求 ({baseUom})</th>
                <th>实际分货 ({baseUom})</th>
                <th>满足率</th>
                <th>判定</th>
              </tr>
            </thead>
            <tbody>
              {simResult.items.map((it) => (
                <tr key={it.channel_name}>
                  <td style={{ fontWeight: 600 }}>{it.channel_name}</td>
                  <td>P{it.priority_rank}</td>
                  <td>{fmtNum(it.protected_cap_qty, 0)}</td>
                  <td>{fmtNum(it.demand_qty, 0)}</td>
                  <td style={{ fontWeight: 700, color: '#0f766e' }}>{fmtNum(it.allocated_qty, 0)}</td>
                  <td>{fmtNum(it.fill_rate_pct, 1)}%</td>
                  <td>
                    <span className={`pill ${it.status === '足额保障' ? 'ok' : 'warn'}`} style={{ fontSize: 10.5 }}>
                      {it.status}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
