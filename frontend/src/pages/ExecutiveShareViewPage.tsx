import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import type { ExecutiveReportPack } from '../components/review/reviewTypes';

export default function ExecutiveShareViewPage() {
  const { token } = useParams<{ token: string }>();
  const [state, setState] = useState<'loading' | 'ok' | 'expired' | 'not_found'>('loading');
  const [msg, setMsg] = useState('');
  const [report, setReport] = useState<ExecutiveReportPack | null>(null);
  const [expiresAt, setExpiresAt] = useState('');

  useEffect(() => {
    if (!token) return;
    fetch(`/api/v1/executive/share/${encodeURIComponent(token)}`)
      .then(async (resp) => {
        const json = await resp.json().catch(() => ({}));
        if (resp.status === 410) {
          setState('expired');
          setMsg(json.message || '分享链接已过期失效');
          return;
        }
        if (!resp.ok) {
          setState('not_found');
          setMsg(json.message || '分享链接不存在');
          return;
        }
        setReport(json.data?.report || null);
        setExpiresAt(String(json.data?.expires_at || ''));
        setState('ok');
      })
      .catch(() => {
        setState('not_found');
        setMsg('网络异常，无法加载分享报告');
      });
  }, [token]);

  if (state === 'loading') {
    return <div style={{ padding: 48, textAlign: 'center', color: '#64748b' }}>正在加载只读汇报快照…</div>;
  }
  if (state !== 'ok' || !report) {
    return (
      <div style={{ padding: 48, display: 'flex', justifyContent: 'center' }}>
        <div className="card" style={{ maxWidth: 460, padding: 24, textAlign: 'center' }}>
          <h3 style={{ margin: '0 0 8px', color: '#dc2626' }}>{state === 'expired' ? '分享链接已过期' : '无法访问分享报告'}</h3>
          <p className="sub-text">{msg}</p>
        </div>
      </div>
    );
  }

  return (
    <div style={{ padding: '24px 28px', maxWidth: 1120, margin: '0 auto', display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div className="card" style={{ padding: 18 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <div>
            <h2 style={{ margin: 0 }}>{report.enterprise_name} · 产销协同只读汇报</h2>
            <div className="sub-text" style={{ marginTop: 4, fontSize: 12 }}>
              基准日：{report.as_of_date} · 工厂范围：{report.factory} · 有效期至：{expiresAt}
            </div>
          </div>
          <span className="pill" style={{ background: '#eff6ff', color: '#1d4ed8' }}>只读分享快照</span>
        </div>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
        {report.kpis.map((k) => (
          <div key={k.key} className="card" style={{ padding: 14 }}>
            <div className="sub-text" style={{ fontSize: 12 }}>{k.label}</div>
            <div className="tnum" style={{ fontSize: 22, fontWeight: 700, marginTop: 4 }}>{k.value}</div>
            <div className="sub-text" style={{ fontSize: 11.5 }}>目标 {k.target}</div>
          </div>
        ))}
      </div>
      <div className="card" style={{ padding: 14 }}>
        <h3 style={{ margin: '0 0 10px', fontSize: 14 }}>瓶颈产线负荷排行</h3>
        <table className="table" style={{ width: '100%', fontSize: 12.5 }}>
          <thead><tr><th>产线</th><th>负荷%</th><th>已排工时</th><th>可用工时</th></tr></thead>
          <tbody>
            {report.bottleneck_lines.map((l) => (
              <tr key={l.line_code}>
                <td>{l.line_code} {l.line_name}</td>
                <td className="tnum">{Number(l.load_pct || 0).toFixed(1)}%</td>
                <td className="tnum">{l.scheduled_hours}h</td>
                <td className="tnum">{l.available_hours}h</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
