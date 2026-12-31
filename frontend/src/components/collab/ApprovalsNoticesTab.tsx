import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet, apiPost } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import type { ChangeRequestItem, PlanChangeNotice } from './collabTypes';

export default function ApprovalsNoticesTab() {
  const navigate = useNavigate();
  const { pushToast, currentUser } = useAppContext();
  const [crs, setCrs] = useState<ChangeRequestItem[]>([]);
  const [notices, setNotices] = useState<PlanChangeNotice[]>([]);
  const [rejectReasons, setRejectReasons] = useState<Record<string, string>>({});
  const [noticeSummary, setNoticeSummary] = useState('');
  const [noticeDetail, setNoticeDetail] = useState('');
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [crRes, nRes] = await Promise.all([
        apiGet<{ items: ChangeRequestItem[] }>('/governance/change-requests', { limit: 25 }, { noCache: true }),
        apiGet<{ items: PlanChangeNotice[] }>('/collab/notices', { limit: 30 }, { noCache: true }),
      ]);
      setCrs(crRes.items || []);
      setNotices(nRes.items || []);
    } catch (e) {
      pushToast('err', `加载审批与通知失败：${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleApprove = async (crNo: string) => {
    try {
      await apiPost(`/governance/change-requests/${crNo}/approve`, { actor: currentUser.display_name });
      pushToast('ok', `已批准变更单 ${crNo}`);
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleReject = async (crNo: string) => {
    const reason = (rejectReasons[crNo] || '').trim();
    if (!reason) {
      pushToast('err', '驳回变更单必须填写驳回原因（不能为空）');
      return;
    }
    try {
      await apiPost(`/governance/change-requests/${crNo}/reject`, {
        actor: currentUser.display_name,
        reason,
      });
      pushToast('ok', `已驳回变更单 ${crNo}`);
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleUrge = async (crNo: string) => {
    try {
      await apiPost(`/collab/approvals/${crNo}/action`, { mode: 'urge', note: '请尽快处理审批' });
      pushToast('ok', `已向审批人发送催办通知（${crNo}）`);
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleAck = async (noticeId: string) => {
    try {
      await apiPost(`/collab/notices/${noticeId}/ack`, {});
      pushToast('ok', '已确认已读回执');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleBroadcast = async () => {
    if (!noticeSummary.trim()) {
      pushToast('err', '请填写变更通知标题');
      return;
    }
    try {
      await apiPost('/collab/notices', {
        event_type: '计划变更通知',
        target_obj: 'PLAN',
        summary: noticeSummary.trim(),
        detail: noticeDetail.trim(),
        target_roles: ['排程主管', '需求计划员', '车间班长', '仓库管理员', '采购专员', '管理层'],
        route: '/workspace?tab=approvals',
      });
      pushToast('ok', '已向相关岗位推送变更通知');
      setNoticeSummary('');
      setNoticeDetail('');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const pendingCrs = crs.filter((c) => c.status === '待审批');
  const canApprove = currentUser.role === '管理层' || currentUser.role === '数据管理员';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="card" style={{ padding: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <div style={{ fontWeight: 700, fontSize: 13 }}>
            统一审批中心（待审批 {pendingCrs.length} 单 · 共 {crs.length} 单）
          </div>
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => void load()} disabled={loading}>
            刷新
          </button>
        </div>
        {crs.length === 0 ? (
          <div className="sub-text" style={{ padding: 20, textAlign: 'center' }}>暂无变更单记录</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {crs.map((cr) => {
              const isSelf =
                Boolean(cr.actor) &&
                (cr.actor.includes(currentUser.username) || cr.actor === currentUser.display_name);
              const reasonVal = (rejectReasons[cr.cr_no] || '').trim();
              return (
                <div
                  key={cr.cr_no}
                  style={{
                    padding: '10px 12px',
                    borderRadius: 10,
                    border: cr.status === '待审批' ? '1px solid #bfdbfe' : '1px solid var(--line-soft)',
                    background: cr.status === '待审批' ? '#f8fbff' : '#fff',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                    <div>
                      <strong>{cr.cr_no}</strong> · {cr.scenario}
                      <span className="pill" style={{ marginLeft: 8, fontSize: 11 }}>{cr.status}</span>
                    </div>
                    <div className="sub-text" style={{ fontSize: 11.5 }}>
                      发起人：{cr.actor} · {cr.created_at}
                    </div>
                  </div>
                  {cr.diff && cr.diff.length > 0 && (
                    <div className="sub-text" style={{ fontSize: 12, marginTop: 4 }}>
                      差异：{cr.diff.map((d) => d.text || `${d.label || d.key}: ${String(d.before)}→${String(d.after)}`).join('；')}
                    </div>
                  )}
                  {cr.status === '待审批' && (
                    <div style={{ display: 'flex', gap: 8, marginTop: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                      {canApprove && (
                        <>
                          <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            disabled={isSelf}
                            title={isSelf ? '禁止自审自批，请由其他审批人处理' : '批准生效'}
                            onClick={() => void handleApprove(cr.cr_no)}
                          >
                            {isSelf ? '禁止自审' : '批准生效'}
                          </button>
                          <input
                            className="input"
                            style={{ maxWidth: 260, height: 28, fontSize: 12 }}
                            placeholder="驳回原因（必填）..."
                            value={rejectReasons[cr.cr_no] || ''}
                            onChange={(e) => setRejectReasons((prev) => ({ ...prev, [cr.cr_no]: e.target.value }))}
                          />
                          <button
                            type="button"
                            className="btn btn-sm"
                            style={{ color: '#dc2626', borderColor: '#fca5a5' }}
                            disabled={!reasonVal}
                            title={!reasonVal ? '请先填写驳回原因' : '驳回该变更单'}
                            onClick={() => void handleReject(cr.cr_no)}
                          >
                            驳回
                          </button>
                        </>
                      )}
                      {currentUser.role !== '高管只读' && (
                        <button type="button" className="btn btn-sm btn-ghost" onClick={() => void handleUrge(cr.cr_no)}>
                          催办
                        </button>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>
          计划变更通知与已读回执（{notices.length} 条）
        </div>
        {currentUser.role !== '高管只读' && (
          <div style={{ display: 'grid', gridTemplateColumns: '1.5fr 2fr auto', gap: 8, marginBottom: 12 }}>
            <input
              className="input"
              placeholder="通知标题（如：L3 产线 12-10 插单 400 箱）"
              value={noticeSummary}
              onChange={(e) => setNoticeSummary(e.target.value)}
            />
            <input
              className="input"
              placeholder="通知详情与配合事项..."
              value={noticeDetail}
              onChange={(e) => setNoticeDetail(e.target.value)}
            />
            <button type="button" className="btn btn-primary" onClick={() => void handleBroadcast()}>
              推送变更通知
            </button>
          </div>
        )}
        {notices.length === 0 ? (
          <div className="sub-text" style={{ padding: 18, textAlign: 'center' }}>暂无计划变更通知</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {notices.map((n) => (
              <div
                key={n.notice_id}
                style={{
                  padding: '10px 12px',
                  borderRadius: 10,
                  border: n.acked_by_me ? '1px solid var(--line-soft)' : '1px solid #fcd34d',
                  background: n.acked_by_me ? '#fff' : '#fffbeb',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <div>
                    <span className="pill" style={{ fontSize: 11, marginRight: 6 }}>{n.event_type}</span>
                    <strong style={{ fontSize: 13 }}>{n.summary}</strong>
                  </div>
                  <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                    <span className="sub-text" style={{ fontSize: 11.5 }}>已回执 {n.ack_count} 人</span>
                    {!n.acked_by_me ? (
                      <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleAck(n.notice_id)}>
                        确认已读回执
                      </button>
                    ) : (
                      <span style={{ fontSize: 11.5, color: '#16a34a', fontWeight: 600 }}>已回执</span>
                    )}
                    <button type="button" className="btn btn-sm btn-ghost" onClick={() => navigate(n.route || '/aps')}>
                      前往 →
                    </button>
                  </div>
                </div>
                {n.detail && <div className="sub-text" style={{ fontSize: 12, marginTop: 4 }}>{n.detail}</div>}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
