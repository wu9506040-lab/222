import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet, apiPost } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import type { CollabTodosPayload, ManagedUser } from './collabTypes';

export default function PersonalTodosTab() {
  const navigate = useNavigate();
  const { pushToast, currentUser } = useAppContext();
  const [scope, setScope] = useState<'mine' | 'overdue' | 'all' | 'completed'>('mine');
  const [data, setData] = useState<CollabTodosPayload | null>(null);
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [loading, setLoading] = useState(false);

  const [title, setTitle] = useState('');
  const [category, setCategory] = useState('异常处置');
  const [targetId, setTargetId] = useState('');
  const [assignee, setAssignee] = useState('foreman');
  const [priority, setPriority] = useState<'高' | '中' | '低'>('高');
  const [dueAt, setDueAt] = useState('');
  const [resNotes, setResNotes] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [td, us] = await Promise.all([
        apiGet<CollabTodosPayload>('/collab/todos', { scope }, { noCache: true }),
        apiGet<{ users: ManagedUser[] }>('/auth/users', undefined, { noCache: true }),
      ]);
      setData(td);
      setUsers((us.users || []).filter((u) => u.is_active));
    } catch (e) {
      pushToast('err', `加载待办失败：${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  }, [scope, pushToast]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleCreate = async () => {
    if (!title.trim()) {
      pushToast('err', '请填写待办标题');
      return;
    }
    try {
      await apiPost('/collab/todos', {
        title: title.trim(),
        category,
        target_type: 'exception',
        target_id: targetId.trim(),
        target_route: '/decisions',
        assignee_username: assignee,
        priority,
        due_at: dueAt.trim(),
      });
      pushToast('ok', '待办已创建并通知责任人');
      setTitle('');
      setTargetId('');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleClaim = async (todoId: string) => {
    try {
      await apiPost(`/collab/todos/${todoId}/claim`, {});
      pushToast('ok', '已认领该待办并置为处理中');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleComplete = async (todoId: string) => {
    try {
      await apiPost(`/collab/todos/${todoId}/complete`, {
        resolution_note: (resNotes[todoId] || '').trim() || '已确认闭环处理完成',
      });
      pushToast('ok', '待办已完成闭环');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const sum = data?.summary;
  const items = data?.items || [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
        {[
          { k: 'mine', label: '我的待办', val: sum?.mine_open ?? 0, color: '#2563eb' },
          { k: 'overdue', label: '逾期预警 (SLA)', val: sum?.overdue_count ?? 0, color: '#dc2626' },
          { k: 'all', label: '全站待处理', val: sum?.all_open ?? 0, color: '#0f172a' },
          { k: 'completed', label: '已闭环完成', val: sum?.completed_count ?? 0, color: '#16a34a' },
        ].map((card) => (
          <button
            key={card.k}
            type="button"
            className="card"
            onClick={() => setScope(card.k as typeof scope)}
            style={{
              padding: '12px 14px',
              textAlign: 'left',
              cursor: 'pointer',
              border: scope === card.k ? `2px solid ${card.color}` : '1px solid var(--line-soft)',
              background: '#fff',
            }}
          >
            <div className="sub-text" style={{ fontSize: 12 }}>{card.label}</div>
            <div className="tnum" style={{ fontSize: 22, fontWeight: 700, color: card.color, marginTop: 2 }}>{card.val}</div>
          </button>
        ))}
      </div>

      {currentUser.role !== '高管只读' && (
        <div className="card" style={{ padding: 14 }}>
          <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>新建并指派待办 / 异常责任单</div>
          <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr 1fr 1fr 1fr auto', gap: 8, alignItems: 'center' }}>
            <input
              className="input"
              placeholder="待办标题（如：核查 L2 模具保养与缺料）"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
            <select className="input" value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="异常处置">异常处置</option>
              <option value="审批跟进">审批跟进</option>
              <option value="缺料隔离">缺料隔离</option>
              <option value="车间安灯">车间安灯</option>
            </select>
            <input
              className="input"
              placeholder="对象号 (如 MO-001)"
              value={targetId}
              onChange={(e) => setTargetId(e.target.value)}
            />
            <select className="input" value={assignee} onChange={(e) => setAssignee(e.target.value)}>
              {users.map((u) => (
                <option key={u.username} value={u.username}>
                  {u.display_name}（{u.role}）
                </option>
              ))}
            </select>
            <input
              className="input"
              type="date"
              title="截止日期（早于今日将标红逾期）"
              value={dueAt}
              onChange={(e) => setDueAt(e.target.value)}
            />
            <button type="button" className="btn btn-primary" onClick={() => void handleCreate()}>
              指派创建
            </button>
          </div>
          <div style={{ marginTop: 6, display: 'flex', gap: 8, alignItems: 'center' }}>
            <span className="sub-text" style={{ fontSize: 12 }}>优先级：</span>
            {(['高', '中', '低'] as const).map((p) => (
              <button
                key={p}
                type="button"
                className={`btn btn-sm ${priority === p ? 'btn-primary' : 'btn-ghost'}`}
                onClick={() => setPriority(p)}
              >
                {p}
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="card" style={{ padding: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <div style={{ fontWeight: 700, fontSize: 13 }}>
            待办列表（{items.length} 条）
          </div>
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => void load()} disabled={loading}>
            刷新
          </button>
        </div>
        {items.length === 0 ? (
          <div className="sub-text" style={{ padding: 24, textAlign: 'center' }}>当前筛选下暂无待办事项</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {items.map((td) => (
              <div
                key={td.todo_id}
                style={{
                  padding: '10px 12px',
                  borderRadius: 10,
                  border: td.is_overdue ? '1px solid #fca5a5' : '1px solid var(--line-soft)',
                  background: td.is_overdue ? '#fef2f2' : '#fff',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span className="pill" style={{ fontSize: 11 }}>{td.priority}优</span>
                    <span className="pill" style={{ fontSize: 11 }}>{td.category}</span>
                    <strong style={{ fontSize: 13 }}>{td.title}</strong>
                    {td.is_overdue && (
                      <span style={{ fontSize: 11, fontWeight: 700, color: '#dc2626', background: '#fee2e2', padding: '1px 6px', borderRadius: 999 }}>
                        已逾期 {td.overdue_hours}h
                      </span>
                    )}
                    <span className="sub-text" style={{ fontSize: 11.5 }}>状态：{td.status}</span>
                  </div>
                  <div className="sub-text" style={{ fontSize: 11.5 }}>
                    责任人：{td.assignee_name || td.assignee_username || '未指派'} · 截止：{td.due_at || '不限'}
                  </div>
                </div>
                {td.resolution_note && (
                  <div style={{ fontSize: 12, color: '#15803d' }}>闭环说明：{td.resolution_note}</div>
                )}
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  {td.status !== '已完成' && currentUser.role !== '高管只读' && (
                    <>
                      <button type="button" className="btn btn-sm" onClick={() => void handleClaim(td.todo_id)}>
                        认领处理
                      </button>
                      <input
                        className="input"
                        style={{ maxWidth: 260, height: 28, fontSize: 12 }}
                        placeholder="填写处理闭环说明..."
                        value={resNotes[td.todo_id] || ''}
                        onChange={(e) => setResNotes((prev) => ({ ...prev, [td.todo_id]: e.target.value }))}
                      />
                      <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleComplete(td.todo_id)}>
                        确认完成
                      </button>
                    </>
                  )}
                  {td.target_route && (
                    <button type="button" className="btn btn-sm btn-ghost" onClick={() => navigate(td.target_route)}>
                      跳转关联对象 ({td.target_id || td.target_type}) →
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
