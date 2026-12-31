import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet, apiPost } from '../api/client';
import { useAppContext } from '../store/AppContext';
import { SlideDrawer } from './SlideDrawer';

interface NotificationItem {
  notif_key: string;
  notice_id?: string;
  acked_by_me?: boolean;
  ack_count?: number;
  category: string;
  severity: string;
  title: string;
  detail: string;
  route: string;
  action_label: string;
  status: 'unread' | 'read' | 'dismissed';
}

interface AlertRules {
  load_warn_pct: number;
  inventory_min_days: number;
  forecast_drift_pct: number;
  notify_material_shortage: boolean;
  notify_data_anomaly: boolean;
}

interface NotificationPayload {
  unread_count: number;
  total_count: number;
  rules: AlertRules;
  items: NotificationItem[];
}

/** 顶栏轻量级「消息通知铃铛 + 异常抽屉」：超门槛异常安静收口在此，点击直达主线对应位置。 */
export default function NotificationCenter() {
  const navigate = useNavigate();
  const { factory, refreshTick, pushToast, isAuthenticated } = useAppContext();
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<NotificationPayload | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    if (!isAuthenticated) {
      setData(null);
      return;
    }
    apiGet<NotificationPayload>('/notifications', { factory })
      .then(setData)
      .catch(() => {});
  }, [factory, isAuthenticated]);

  useEffect(() => {
    load();
  }, [load, refreshTick]);

  const unread = data?.unread_count || 0;
  const items = data?.items || [];

  const updateState = async (payload: { notif_key?: string; status: string; mark_all?: boolean }) => {
    setBusy(true);
    try {
      const next = await apiPost<NotificationPayload>('/notifications/state', { ...payload, factory });
      setData(next);
    } catch (e) {
      pushToast('err', (e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const sevColor = (sev: string) => {
    if (sev === '高') return '#dc2626';
    if (sev === '中') return '#d97706';
    return '#2563eb';
  };

  return (
    <>
      <button
        type="button"
        className="btn btn-sm btn-ghost"
        onClick={() => {
          setOpen(true);
          load();
        }}
        title={unread > 0 ? `有 ${unread} 条未读异常提醒` : '异常消息通知（当前运转平稳）'}
        style={{
          position: 'relative',
          display: 'inline-flex',
          alignItems: 'center',
          gap: 5,
          height: 30,
          padding: '0 10px',
          border: '1px solid var(--line-soft)',
          background: unread > 0 ? '#fffbeb' : '#fff',
          color: unread > 0 ? '#92400e' : 'var(--ink)',
        }}
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9" />
          <path d="M13.73 21a2 2 0 0 1-3.46 0" />
        </svg>
        <span style={{ fontSize: 12, fontWeight: 600 }}>通知</span>
        {unread > 0 && (
          <span
            className="tnum"
            style={{
              minWidth: 16,
              height: 16,
              padding: '0 4px',
              borderRadius: 999,
              background: '#ef4444',
              color: '#fff',
              fontSize: 10.5,
              fontWeight: 700,
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            {unread}
          </span>
        )}
      </button>

      <SlideDrawer
        open={open}
        onClose={() => setOpen(false)}
        width={460}
        title="异常与消息通知"
        subtitle={
          data?.rules
            ? `当前提醒门槛：产线负荷 ≥ ${data.rules.load_warn_pct}% · 库存 < ${data.rules.inventory_min_days} 天${data.rules.forecast_drift_pct != null ? ` · 预测漂移 ≥ ${data.rules.forecast_drift_pct}%` : ''}`
            : '低于设定门槛的常规变动由系统后台静默完成'
        }
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, gap: 6, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              className="btn btn-sm"
              onClick={() => {
                setOpen(false);
                navigate('/config?tab=rules');
              }}
            >
              调整提醒门槛
            </button>
            <button
              className="btn btn-sm btn-primary"
              onClick={() => {
                setOpen(false);
                navigate('/workspace?tab=approvals');
              }}
            >
              协同与审批中心
            </button>
          </div>
          {unread > 0 && (
            <button
              className="btn btn-sm btn-ghost"
              disabled={busy}
              onClick={() => void updateState({ mark_all: true, status: 'read' })}
            >
              全部标为已读
            </button>
          )}
        </div>

        {items.length === 0 ? (
          <div
            style={{
              padding: '32px 18px',
              textAlign: 'center',
              borderRadius: 12,
              background: '#f0fdf4',
              border: '1px solid #bbf7d0',
              color: '#166534',
            }}
          >
            <div style={{ fontSize: 14, fontWeight: 700, marginBottom: 4 }}>一切运转平稳</div>
            <div style={{ fontSize: 12, color: '#15803d' }}>当前没有超出您设定警戒门槛的异常消息。</div>
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {items.map((it) => (
              <div
                key={it.notif_key}
                style={{
                  padding: '12px 14px',
                  borderRadius: 12,
                  border: it.status === 'unread' ? '1px solid #bfdbfe' : '1px solid var(--line-soft)',
                  background: it.status === 'unread' ? '#f8fbff' : '#ffffff',
                  transition: 'all 0.15s ease',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <span
                      style={{
                        width: 7,
                        height: 7,
                        borderRadius: '50%',
                        background: sevColor(it.severity),
                        flexShrink: 0,
                      }}
                    />
                    <span className="pill" style={{ fontSize: 11 }}>
                      {it.category}
                    </span>
                    {it.status === 'unread' && (
                      <span style={{ fontSize: 10.5, fontWeight: 700, color: '#2563eb' }}>未读</span>
                    )}
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void updateState({ notif_key: it.notif_key, status: 'dismissed' })}
                    style={{
                      border: 'none',
                      background: 'transparent',
                      color: 'var(--faint)',
                      fontSize: 11.5,
                      cursor: 'pointer',
                    }}
                    title="暂时忽略此条提醒"
                  >
                    忽略
                  </button>
                </div>

                <div style={{ fontSize: 13.5, fontWeight: 700, color: 'var(--ink)', marginTop: 6 }}>{it.title}</div>
                <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 4, lineHeight: 1.55 }}>{it.detail}</div>

                <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
                  <button
                    className="btn btn-sm btn-primary"
                    onClick={() => {
                      if (it.status === 'unread') {
                        void updateState({ notif_key: it.notif_key, status: 'read' });
                      }
                      setOpen(false);
                      navigate(it.route);
                    }}
                  >
                    {it.action_label} →
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        <div
          style={{
            marginTop: 18,
            paddingTop: 12,
            borderTop: '1px solid var(--line-soft)',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            fontSize: 12,
            color: 'var(--muted)',
          }}
        >
          <span>需要批量审批或回溯历史待办？</span>
          <button
            className="btn btn-sm btn-ghost"
            onClick={() => {
              setOpen(false);
              navigate('/config?tab=data');
            }}
          >
            进入完整审批记录 →
          </button>
        </div>
      </SlideDrawer>
    </>
  );
}
