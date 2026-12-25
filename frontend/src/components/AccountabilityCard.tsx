import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet } from '../api/client';
import { useAppContext } from '../store/AppContext';

interface AccountabilityMetric {
  label: string;
  value: string;
}

interface AccountabilityPillar {
  key: string;
  dept: string;
  score: number;
  status: string;
  headline: string;
  metrics: AccountabilityMetric[];
  action_route: string;
  action_label: string;
  root_cause: string;
}

interface AccountabilityPayload {
  overall_score: number;
  grade: string;
  factory: string;
  pillars: AccountabilityPillar[];
  summary_note?: string;
}

export default function AccountabilityCard() {
  const { factory, refreshTick } = useAppContext();
  const navigate = useNavigate();
  const [data, setData] = useState<AccountabilityPayload | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    apiGet<AccountabilityPayload>(`/cockpit/accountability?factory=${encodeURIComponent(factory || 'all')}`)
      .then((res) => {
        if (alive) setData(res);
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [factory, refreshTick]);

  if (loading && !data) {
    return (
      <section className="card" style={{ padding: 18, marginTop: 14 }} data-testid="v15-accountability-skeleton" aria-busy="true">
        <div style={{ height: 18, width: 260, borderRadius: 6, background: '#e2e8f0', marginBottom: 14 }} />
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 12 }}>
          {[0, 1, 2, 3].map((idx) => (
            <div
              key={idx}
              style={{
                border: '1px solid #e2e8f0',
                borderRadius: 10,
                padding: 13,
                background: '#f8fafc',
                display: 'flex',
                flexDirection: 'column',
                gap: 10,
              }}
            >
              <div style={{ height: 14, width: '60%', borderRadius: 4, background: '#e2e8f0' }} />
              <div style={{ height: 12, width: '85%', borderRadius: 4, background: '#e2e8f0' }} />
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
                <div style={{ height: 42, borderRadius: 6, background: '#e2e8f0' }} />
                <div style={{ height: 42, borderRadius: 6, background: '#e2e8f0' }} />
              </div>
              <div style={{ height: 30, borderRadius: 6, background: '#e2e8f0' }} />
            </div>
          ))}
        </div>
      </section>
    );
  }
  if (!data || !data.pillars?.length) return null;

  const toneClass = (score: number) => (score >= 85 ? 'ok' : score >= 70 ? 'warn' : 'risk');

  return (
    <section className="card" style={{ padding: 18, marginTop: 14 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
        <div>
          <h3 style={{ margin: 0, fontSize: 15.5, fontWeight: 700, color: '#0f172a' }}>
            跨部门产销偏差归因记分卡 (S&amp;OP Accountability)
          </h3>
          <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
            用真实台账数据量化销售、计划、采购、制造四方责任边界，避免月度产销会互相甩锅
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span style={{ fontSize: 12, color: '#64748b' }}>产销协同综合分</span>
          <span
            className={`pill ${toneClass(data.overall_score)}`}
            style={{ fontSize: 14, fontWeight: 700, padding: '4px 10px' }}
          >
            {data.overall_score.toFixed(1)} / 100
          </span>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 12 }}>
        {data.pillars.map((p) => (
          <div
            key={p.key}
            style={{
              border: '1px solid #e2e8f0',
              borderRadius: 10,
              padding: 13,
              background: '#f8fafc',
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'space-between',
              gap: 10,
            }}
          >
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                <span style={{ fontWeight: 700, fontSize: 13.5, color: '#0f172a' }}>{p.dept}</span>
                <span className={`pill ${toneClass(p.score)}`} style={{ fontSize: 12, fontWeight: 700 }}>
                  {p.score.toFixed(0)} 分
                </span>
              </div>
              <div style={{ fontSize: 12, color: '#334155', marginTop: 4, fontWeight: 500 }}>
                {p.headline}
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6, marginTop: 8 }}>
                {(p.metrics || []).map((m, idx) => (
                  <div
                    key={idx}
                    style={{
                      background: '#ffffff',
                      border: '1px solid #e2e8f0',
                      borderRadius: 6,
                      padding: '5px 7px',
                    }}
                  >
                    <div className="muted" style={{ fontSize: 10.5 }}>{m.label}</div>
                    <div style={{ fontSize: 12.5, fontWeight: 700, color: '#0f172a', marginTop: 1 }}>{m.value}</div>
                  </div>
                ))}
              </div>
              {p.root_cause && (
                <div className="muted" style={{ fontSize: 11.5, marginTop: 8, lineHeight: 1.45 }}>
                  归因：{p.root_cause}
                </div>
              )}
            </div>
            <button
              type="button"
              className="btn ghost"
              style={{ width: '100%', justifyContent: 'center', fontSize: 12 }}
              onClick={() => navigate(p.action_route || '/')}
            >
              {p.action_label || '前往核查'} →
            </button>
          </div>
        ))}
      </div>
    </section>
  );
}
