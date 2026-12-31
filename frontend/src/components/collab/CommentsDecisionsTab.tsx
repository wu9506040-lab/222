import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import type { CollabComment, ManagedUser } from './collabTypes';

export default function CommentsDecisionsTab() {
  const { pushToast, currentUser } = useAppContext();
  const [targetType, setTargetType] = useState('exception');
  const [targetId, setTargetId] = useState('');
  const [items, setItems] = useState<CollabComment[]>([]);
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [body, setBody] = useState('');
  const [attachName, setAttachName] = useState('');
  const [pinIt, setPinIt] = useState(false);

  const load = useCallback(async () => {
    try {
      const [cRes, uRes] = await Promise.all([
        apiGet<{ items: CollabComment[] }>(
          '/collab/comments',
          { target_type: targetId ? targetType : '', target_id: targetId.trim() },
          { noCache: true },
        ),
        apiGet<{ users: ManagedUser[] }>('/auth/users', undefined, { noCache: true }),
      ]);
      setItems(cRes.items || []);
      setUsers((uRes.users || []).filter((u) => u.is_active));
    } catch (e) {
      pushToast('err', `加载评论失败：${(e as Error).message}`);
    }
  }, [targetType, targetId, pushToast]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleSubmit = async () => {
    if (!body.trim()) {
      pushToast('err', '请输入评论或拍板内容');
      return;
    }
    try {
      const res = await apiPost<CollabComment & { created_todo_ids?: string[] }>('/collab/comments', {
        target_type: targetType,
        target_id: targetId.trim() || 'GENERAL',
        body: body.trim(),
        attachment_name: attachName.trim(),
        is_pinned_decision: pinIt,
      });
      const mentionCnt = (res.created_todo_ids || []).length;
      pushToast('ok', `留痕已提交${mentionCnt > 0 ? `，已为 @ 对象自动创建 ${mentionCnt} 条待办` : ''}`);
      setBody('');
      setAttachName('');
      setPinIt(false);
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleTogglePin = async (cid: string, nextPin: boolean) => {
    try {
      await apiPost(`/collab/comments/${cid}/pin`, { pinned: nextPin });
      pushToast('ok', nextPin ? '已置顶为拍板结论' : '已取消置顶');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const canPin = ['管理层', '需求计划员', '排程主管', '数据管理员'].includes(currentUser.role);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>
          对象评论、@提及协同与拍板结论置顶（写入审计日志）
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '160px 220px 1fr', gap: 8, marginBottom: 8 }}>
          <select className="input" value={targetType} onChange={(e) => setTargetType(e.target.value)}>
            <option value="exception">异常事件</option>
            <option value="work_order">生产工单</option>
            <option value="branch">推演分支</option>
            <option value="forecast">预测调整</option>
          </select>
          <input
            className="input"
            placeholder="对象编号（如 MO-2612-004）"
            value={targetId}
            onChange={(e) => setTargetId(e.target.value)}
          />
          <input
            className="input"
            placeholder="附件文件名备注（可选，如：现场照片.jpg）"
            value={attachName}
            onChange={(e) => setAttachName(e.target.value)}
          />
        </div>
        {currentUser.role !== '高管只读' && (
          <>
            <textarea
              className="input"
              rows={3}
              placeholder="输入评审意见或拍板结论，支持 @username 自动给对方生成待办..."
              value={body}
              onChange={(e) => setBody(e.target.value)}
              style={{ width: '100%', padding: 10, resize: 'vertical' }}
            />
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 8, flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                <span className="sub-text" style={{ fontSize: 11.5 }}>快捷 @：</span>
                {users.slice(0, 6).map((u) => (
                  <button
                    key={u.username}
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => setBody((prev) => `${prev}${prev && !prev.endsWith(' ') ? ' ' : ''}@${u.username} `)}
                  >
                    @{u.username}
                  </button>
                ))}
              </div>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
                  <input type="checkbox" checked={pinIt} onChange={(e) => setPinIt(e.target.checked)} />
                  置顶为拍板结论
                </label>
                <button type="button" className="btn btn-primary" onClick={() => void handleSubmit()}>
                  提交评论留痕
                </button>
              </div>
            </div>
          </>
        )}
      </div>

      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>
          留痕讨论流（{items.length} 条 · 置顶结论优先）
        </div>
        {items.length === 0 ? (
          <div className="sub-text" style={{ padding: 20, textAlign: 'center' }}>暂无评论记录</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {items.map((c) => (
              <div
                key={c.comment_id}
                style={{
                  padding: '10px 12px',
                  borderRadius: 10,
                  border: c.is_pinned_decision ? '1px solid #2563eb' : '1px solid var(--line-soft)',
                  background: c.is_pinned_decision ? '#eff6ff' : '#fff',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    {c.is_pinned_decision && (
                      <span style={{ fontSize: 11, fontWeight: 700, color: '#fff', background: '#2563eb', padding: '1px 7px', borderRadius: 999 }}>
                        置顶拍板
                      </span>
                    )}
                    <strong>{c.author_name}</strong>
                    <span className="pill" style={{ fontSize: 11 }}>{c.target_type}:{c.target_id}</span>
                    {c.mentions.length > 0 && (
                      <span className="sub-text" style={{ fontSize: 11.5 }}>@{c.mentions.join(' @')}</span>
                    )}
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                    <span className="sub-text" style={{ fontSize: 11 }}>{c.created_at}</span>
                    {canPin && (
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        onClick={() => void handleTogglePin(c.comment_id, !c.is_pinned_decision)}
                      >
                        {c.is_pinned_decision ? '取消置顶' : '置顶拍板'}
                      </button>
                    )}
                  </div>
                </div>
                <div style={{ fontSize: 13, marginTop: 6, lineHeight: 1.5 }}>{c.body}</div>
                {c.attachment_name && (
                  <div className="sub-text" style={{ fontSize: 11.5, marginTop: 4 }}>附件：{c.attachment_name}</div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
