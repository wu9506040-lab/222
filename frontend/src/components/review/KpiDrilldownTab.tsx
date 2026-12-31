import { useCallback, useEffect, useState } from 'react';
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { apiGet, apiPost } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import type { KpiBreakdownPayload } from './reviewTypes';

const KPI_CHOICES = [
  { key: 'otd', label: '排程准时率 (OTD)' },
  { key: 'kitting_rate', label: '工单完全齐套率' },
  { key: 'plan_attainment', label: '产销计划达成率' },
  { key: 'forecast_accuracy', label: '预测准确度' },
] as const;

export default function KpiDrilldownTab() {
  const { factory, pushToast } = useAppContext();
  const [kpiKey, setKpiKey] = useState<string>('otd');
  const [data, setData] = useState<KpiBreakdownPayload | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await apiGet<KpiBreakdownPayload>(
        '/review/kpi-breakdown',
        { kpi_key: kpiKey, factory },
        { noCache: true },
      );
      setData(res);
    } catch (e) {
      pushToast('err', `加载 KPI 构成失败：${(e as Error).message}`);
    }
  }, [kpiKey, factory, pushToast]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleRecordSnapshot = async () => {
    try {
      await apiPost(`/review/kpi-snapshots/record?factory=${encodeURIComponent(factory)}&period_type=week`, {});
      pushToast('ok', '已记录本周 KPI 快照');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
        {KPI_CHOICES.map((c) => (
          <button
            key={c.key}
            type="button"
            className="card"
            onClick={() => setKpiKey(c.key)}
            style={{
              padding: '12px 14px',
              textAlign: 'left',
              cursor: 'pointer',
              border: kpiKey === c.key ? '2px solid #2563eb' : '1px solid var(--line-soft)',
              background: kpiKey === c.key ? '#eff6ff' : '#fff',
            }}
          >
            <div style={{ fontWeight: 700, fontSize: 13 }}>{c.label}</div>
            <div className="sub-text" style={{ fontSize: 11.5, marginTop: 4 }}>点击下钻构成与历史</div>
          </button>
        ))}
      </div>

      {data && (
        <>
          <div className="card" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
            <div>
              <div className="sub-text" style={{ fontSize: 12 }}>{data.label} · 目标线 {data.target_value}%</div>
              <div className="tnum" style={{ fontSize: 28, fontWeight: 700, color: '#0f172a' }}>
                {data.headline_value != null ? `${data.headline_value}%` : '暂无数据'}
              </div>
              <div style={{ fontSize: 12, color: '#15803d', marginTop: 2 }}>
                构成对账：{data.formula_note}（合计严格等于卡面值）
              </div>
            </div>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleRecordSnapshot()}>
              记录本期 KPI 快照
            </button>
          </div>

          <div className="card" style={{ padding: 14 }}>
            <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 8 }}>历史趋势与目标线</div>
            <div style={{ width: '100%', height: 220 }}>
              <ResponsiveContainer>
                <LineChart data={data.history}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="period" tick={{ fontSize: 11 }} />
                  <YAxis tick={{ fontSize: 11 }} domain={[0, 'auto']} />
                  <Tooltip />
                  <ReferenceLine y={data.target_value} stroke="#dc2626" strokeDasharray="4 4" label={`目标 ${data.target_value}%`} />
                  <Line type="monotone" dataKey="value" name={data.label} stroke="#2563eb" strokeWidth={2.4} dot={{ r: 3.5 }} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div className="card" style={{ padding: 14 }}>
            <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 8 }}>
              明细构成清单（共 {data.constituent_count} 项）
            </div>
            <div style={{ overflowX: 'auto' }}>
              <table className="table" style={{ width: '100%', fontSize: 12 }}>
                <thead>
                  <tr><th>编码</th><th>名称</th><th>分组</th><th>计划/交期</th><th>实际/状态</th><th>数量/误差</th><th>达标</th></tr>
                </thead>
                <tbody>
                  {data.constituents.slice(0, 60).map((c) => (
                    <tr key={`${c.id}-${c.name}`}>
                      <td><code>{c.id}</code></td>
                      <td>{c.name}</td>
                      <td>{c.group}</td>
                      <td className="tnum">{c.plan_or_due}</td>
                      <td className="tnum">{c.actual_or_end}</td>
                      <td className="tnum">{c.qty.toLocaleString()}</td>
                      <td>
                        <span style={{ color: c.passed ? '#16a34a' : '#dc2626', fontWeight: 600 }}>
                          {c.status}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
