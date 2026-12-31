import { useCallback, useEffect, useState } from 'react';
import { apiGet } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import type { PeriodicReviewPayload } from './reviewTypes';

async function downloadAuthed(url: string, fallbackName: string) {
  const token = window.localStorage.getItem('platform_auth_token') || '';
  const resp = await fetch(url, { headers: token ? { 'X-Platform-Token': token } : {} });
  if (!resp.ok) throw new Error(`导出失败 (${resp.status})`);
  const blob = await resp.blob();
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = objUrl;
  a.download = fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(objUrl);
}

export default function PeriodicReviewTab() {
  const { factory, pushToast } = useAppContext();
  const [periodType, setPeriodType] = useState<'month' | 'week'>('month');
  const [periodKey, setPeriodKey] = useState('');
  const [data, setData] = useState<PeriodicReviewPayload | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiGet<PeriodicReviewPayload>(
        '/review/periodic',
        { period_type: periodType, period_key: periodKey, factory },
        { noCache: true },
      );
      setData(res);
      if (!periodKey && res.period_key) setPeriodKey(res.period_key);
    } catch (e) {
      pushToast('err', `加载周期复盘失败：${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  }, [periodType, periodKey, factory, pushToast]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleExport = async (fmt: 'csv' | 'html') => {
    try {
      const pk = data?.period_key || 'latest';
      await downloadAuthed(
        `/api/v1/review/periodic/export?period_type=${periodType}&period_key=${encodeURIComponent(pk)}&factory=${encodeURIComponent(factory)}&fmt=${fmt}`,
        `periodic_review_${pk}.${fmt}`,
      );
      pushToast('ok', `已导出 ${fmt.toUpperCase()} 复盘报告`);
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const s = data?.summary;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="card" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <button type="button" className={`btn btn-sm ${periodType === 'month' ? 'btn-primary' : ''}`} onClick={() => { setPeriodType('month'); setPeriodKey(''); }}>
            按月复盘
          </button>
          <button type="button" className={`btn btn-sm ${periodType === 'week' ? 'btn-primary' : ''}`} onClick={() => { setPeriodType('week'); setPeriodKey(''); }}>
            按周复盘
          </button>
          <select className="input" style={{ width: 150, height: 30 }} value={periodKey || data?.period_key || ''} onChange={(e) => setPeriodKey(e.target.value)}>
            {(data?.periods || []).map((p) => <option key={p} value={p}>{p}</option>)}
          </select>
          {loading && <span className="sub-text" style={{ fontSize: 12 }}>加载中…</span>}
        </div>
        <div style={{ display: 'flex', gap: 6 }}>
          <button type="button" className="btn btn-sm" onClick={() => void handleExport('csv')}>导出 CSV</button>
          <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleExport('html')}>导出可打印报告 (HTML/PDF)</button>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 10 }}>
        {[
          { label: '计划总量', val: s ? s.plan_total.toLocaleString() : '—' },
          { label: '实际总量', val: s ? s.actual_total.toLocaleString() : '—' },
          { label: '计划达成率', val: s?.attainment_pct != null ? `${s.attainment_pct}%` : '暂无' },
          { label: '预测误差 (WAPE)', val: s?.wape_pct != null ? `${s.wape_pct}%` : '暂无' },
          { label: '偏差方向 (Bias)', val: s?.bias_pct != null ? `${s.bias_pct > 0 ? '+' : ''}${s.bias_pct}%` : '暂无' },
        ].map((k) => (
          <div key={k.label} className="card" style={{ padding: '12px 14px' }}>
            <div className="sub-text" style={{ fontSize: 12 }}>{k.label}</div>
            <div className="tnum" style={{ fontSize: 21, fontWeight: 700, marginTop: 2 }}>{k.val}</div>
          </div>
        ))}
      </div>

      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>SKU 偏差排行（{data?.period_key || '当前'} · 前 50 名）</div>
        <div style={{ overflowX: 'auto' }}>
          <table className="table" style={{ width: '100%', fontSize: 12 }}>
            <thead>
              <tr><th>SKU</th><th>品名</th><th>品类</th><th>计划量</th><th>实际量</th><th>偏差量</th><th>偏差%</th></tr>
            </thead>
            <tbody>
              {(data?.deviations || []).map((d) => (
                <tr key={d.sku_id}>
                  <td><code>{d.sku_id}</code></td>
                  <td>{d.sku_name}</td>
                  <td>{d.category}</td>
                  <td className="tnum">{d.plan_qty.toLocaleString()}</td>
                  <td className="tnum">{d.actual_qty.toLocaleString()}</td>
                  <td className="tnum" style={{ color: d.variance_qty < 0 ? '#dc2626' : '#15803d', fontWeight: 600 }}>
                    {d.variance_qty > 0 ? '+' : ''}{d.variance_qty.toLocaleString()}
                  </td>
                  <td className="tnum">{d.variance_pct != null ? `${d.variance_pct > 0 ? '+' : ''}${d.variance_pct}%` : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
