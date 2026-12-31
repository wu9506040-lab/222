import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import ActualsImportTab from '../components/review/ActualsImportTab';
import ExecutiveReportTab from '../components/review/ExecutiveReportTab';
import KpiDrilldownTab from '../components/review/KpiDrilldownTab';
import PeriodicReviewTab from '../components/review/PeriodicReviewTab';

type ReviewTab = 'periodic' | 'kpi' | 'actuals' | 'executive';

const TABS: Array<{ key: ReviewTab; label: string }> = [
  { key: 'periodic', label: '周期复盘' },
  { key: 'kpi', label: 'KPI 构成与历史' },
  { key: 'actuals', label: '实绩回流与导入' },
  { key: 'executive', label: '老板汇报与分享' },
];

export default function ReviewReportPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialTab = (searchParams.get('tab') as ReviewTab) || 'periodic';
  const [tab, setTab] = useState<ReviewTab>(TABS.some((t) => t.key === initialTab) ? initialTab : 'periodic');

  useEffect(() => {
    const t = searchParams.get('tab') as ReviewTab;
    if (t && TABS.some((x) => x.key === t) && t !== tab) setTab(t);
  }, [searchParams, tab]);

  const switchTab = (next: ReviewTab) => {
    setTab(next);
    setSearchParams({ tab: next });
  };

  return (
    <div style={{ padding: '16px 20px', maxWidth: 1380, margin: '0 auto', display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="card" style={{ padding: '14px 18px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, color: '#0f172a' }}>周期复盘、实绩回流与老板汇报中心</h2>
          <div className="sub-text" style={{ marginTop: 4, fontSize: 12.5 }}>
            统一收口计划 vs 实际复盘、KPI 明细构成溯源、模板校验导入与限期只读分享
          </div>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          {TABS.map((t) => (
            <button key={t.key} type="button" className={`btn btn-sm ${tab === t.key ? 'btn-primary' : ''}`} onClick={() => switchTab(t.key)}>
              {t.label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'periodic' && <PeriodicReviewTab />}
      {tab === 'kpi' && <KpiDrilldownTab />}
      {tab === 'actuals' && <ActualsImportTab />}
      {tab === 'executive' && <ExecutiveReportTab />}
    </div>
  );
}
