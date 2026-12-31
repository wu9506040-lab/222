import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet } from '../../api/client';

interface ReadinessCheckItem {
  key: string;
  label: string;
  ok: boolean;
  count: number;
  fix_route: string;
  fix_label: string;
}

interface ReadinessPayload {
  ready: boolean;
  blocking_count: number;
  total_checks: number;
  passed_count: number;
  checks: ReadinessCheckItem[];
  blockers: ReadinessCheckItem[];
}

export function ScheduleReadinessBanner({ factory = 'all' }: { factory?: string }) {
  const navigate = useNavigate();
  const [gate, setGate] = useState<ReadinessPayload | null>(null);

  useEffect(() => {
    let alive = true;
    apiGet<ReadinessPayload>('/planning/readiness-gate', { factory }, { noCache: true })
      .then((res) => {
        if (alive) setGate(res);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [factory]);

  if (!gate) return null;

  if (gate.ready) {
    return (
      <div
        data-testid="schedule-readiness-ok"
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 6,
          padding: '4px 10px',
          borderRadius: 999,
          background: '#f0fdf4',
          border: '1px solid #bbf7d0',
          color: '#15803d',
          fontSize: 12,
          fontWeight: 600,
          marginBottom: 8,
        }}
      >
        <span>✓ 排产前就绪检查通过（{gate.passed_count}/{gate.total_checks}）</span>
      </div>
    );
  }

  return (
    <div
      data-testid="schedule-readiness-blocked"
      style={{
        padding: '10px 14px',
        borderRadius: 10,
        background: '#fef2f2',
        border: '1px solid #fca5a5',
        color: '#991b1b',
        marginBottom: 10,
        display: 'flex',
        flexDirection: 'column',
        gap: 6,
      }}
    >
      <div style={{ fontWeight: 700, fontSize: 13 }}>
        排产前就绪检查未通过：缺 {gate.blocking_count} 项关键配置（重算/优化已被阻断）
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        {gate.blockers.map((b) => (
          <button
            key={b.key}
            type="button"
            className="btn btn-sm"
            style={{ background: '#fff', borderColor: '#fca5a5', color: '#b91c1c' }}
            onClick={() => navigate(b.fix_route)}
          >
            补齐「{b.label}」→
          </button>
        ))}
      </div>
    </div>
  );
}
