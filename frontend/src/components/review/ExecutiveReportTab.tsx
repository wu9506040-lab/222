import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import type { ExecutiveReportPack } from './reviewTypes';

export default function ExecutiveReportTab() {
  const { factory, pushToast } = useAppContext();
  const [pack, setPack] = useState<ExecutiveReportPack | null>(null);
  const [ttl, setTtl] = useState(60);
  const [shareLink, setShareLink] = useState<{ share_path: string; expires_at: string } | null>(null);
  const [carouselOpen, setCarouselOpen] = useState(false);
  const [slideIdx, setSlideIdx] = useState(0);

  const load = useCallback(async () => {
    try {
      const res = await apiGet<ExecutiveReportPack>('/executive/report-pack', { factory }, { noCache: true });
      setPack(res);
    } catch (e) {
      pushToast('err', `加载汇报包失败：${(e as Error).message}`);
    }
  }, [factory, pushToast]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!carouselOpen || !pack?.slides?.length) return;
    const timer = window.setInterval(() => setSlideIdx((i) => (i + 1) % pack.slides.length), 6000);
    const onKey = (ev: KeyboardEvent) => { if (ev.key === 'Escape') setCarouselOpen(false); };
    window.addEventListener('keydown', onKey);
    return () => { window.clearInterval(timer); window.removeEventListener('keydown', onKey); };
  }, [carouselOpen, pack]);

  const handleExport = async (fmt: 'html' | 'csv') => {
    try {
      const token = window.localStorage.getItem('platform_auth_token') || '';
      const resp = await fetch(`/api/v1/executive/report-pack/export?factory=${encodeURIComponent(factory)}&fmt=${fmt}`, {
        headers: token ? { 'X-Platform-Token': token } : {},
      });
      if (!resp.ok) throw new Error(`导出失败 (${resp.status})`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `executive_report_pack.${fmt}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      pushToast('ok', `已导出老板汇报包 (${fmt.toUpperCase()})`);
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleCreateShare = async () => {
    try {
      const res = await apiPost<{ share_path: string; expires_at: string }>('/executive/share-links', {
        factory,
        ttl_minutes: ttl,
      });
      setShareLink(res);
      pushToast('ok', '已生成限期只读分享链接');
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const activeSlide = pack?.slides?.[slideIdx];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="card" style={{ padding: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <div>
          <div style={{ fontWeight: 700, fontSize: 14 }}>{pack?.enterprise_name || '企业工作空间'} · 产销会老板汇报包</div>
          <div className="sub-text" style={{ fontSize: 12 }}>基准日：{pack?.as_of_date || '—'} · 口径与总览/APS/库存/复盘实时对账</div>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-sm" onClick={() => void handleExport('csv')}>导出 CSV</button>
          <button type="button" className="btn btn-sm" onClick={() => void handleExport('html')}>导出打印稿 (HTML/PDF)</button>
          <button type="button" className="btn btn-sm btn-primary" onClick={() => { setSlideIdx(0); setCarouselOpen(true); }}>
            全屏大屏轮播
          </button>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
        {(pack?.kpis || []).map((k) => (
          <div key={k.key} className="card" style={{ padding: '12px 14px' }}>
            <div className="sub-text" style={{ fontSize: 12 }}>{k.label}</div>
            <div className="tnum" style={{ fontSize: 22, fontWeight: 700, marginTop: 2 }}>{k.value}</div>
            <div className="sub-text" style={{ fontSize: 11.5 }}>目标 {k.target}</div>
          </div>
        ))}
      </div>

      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 8 }}>生成限期只读分享链接（免登录查看，过期自动失效 410）</div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <span className="sub-text" style={{ fontSize: 12 }}>有效期（分钟）：</span>
          <input className="input" type="number" style={{ width: 96 }} min={1} max={10080} value={ttl} onChange={(e) => setTtl(Number(e.target.value) || 60)} />
          <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleCreateShare()}>生成分享链接</button>
          {shareLink && (
            <span style={{ fontSize: 12 }}>
              <a href={shareLink.share_path} target="_blank" rel="noreferrer">{window.location.origin}{shareLink.share_path}</a>
              <span className="sub-text">（有效期至 {shareLink.expires_at}）</span>
            </span>
          )}
        </div>
      </div>

      {carouselOpen && activeSlide && (
        <div
          data-testid="executive-fullscreen-carousel"
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 9999,
            background: '#0f172a',
            color: '#f8fafc',
            display: 'flex',
            flexDirection: 'column',
            justifyContent: 'space-between',
            padding: '40px 56px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div>
              <h1 style={{ margin: 0, fontSize: 32 }}>{activeSlide.title}</h1>
              <div style={{ color: '#94a3b8', fontSize: 16, marginTop: 6 }}>{activeSlide.subtitle}</div>
            </div>
            <button type="button" className="btn" onClick={() => setCarouselOpen(false)}>退出全屏 (ESC)</button>
          </div>
          <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
            {activeSlide.kpis && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, minmax(200px, 1fr))', gap: 24, width: '100%' }}>
                {activeSlide.kpis.map((k) => (
                  <div key={k.key} style={{ background: '#1e293b', borderRadius: 16, padding: 28 }}>
                    <div style={{ color: '#94a3b8', fontSize: 16 }}>{k.label}</div>
                    <div className="tnum" style={{ fontSize: 44, fontWeight: 700, margin: '10px 0' }}>{k.value}</div>
                    <div style={{ color: '#38bdf8', fontSize: 14 }}>目标 {k.target}</div>
                  </div>
                ))}
              </div>
            )}
            {activeSlide.items && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14, width: '100%', maxWidth: 920 }}>
                {activeSlide.items.map((it) => (
                  <div key={it.label} style={{ background: '#1e293b', borderRadius: 12, padding: '18px 24px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <div>
                      <div style={{ fontSize: 20, fontWeight: 600 }}>{it.label}</div>
                      <div style={{ color: '#94a3b8', fontSize: 14, marginTop: 2 }}>{it.detail}</div>
                    </div>
                    <div className="tnum" style={{ fontSize: 28, fontWeight: 700, color: '#38bdf8' }}>{it.value}</div>
                  </div>
                ))}
              </div>
            )}
          </div>
          <div style={{ display: 'flex', justifyContent: 'center', gap: 10 }}>
            {(pack?.slides || []).map((sl, i) => (
              <button
                key={sl.slide_no}
                type="button"
                className={`btn btn-sm ${i === slideIdx ? 'btn-primary' : ''}`}
                onClick={() => setSlideIdx(i)}
              >
                {i + 1} / {pack?.slides.length}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
