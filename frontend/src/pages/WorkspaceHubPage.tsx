import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { getActiveTenant } from '../api/client';
import AdminUsersAuditTenantsTab from '../components/collab/AdminUsersAuditTenantsTab';
import ApprovalsNoticesTab from '../components/collab/ApprovalsNoticesTab';
import CommentsDecisionsTab from '../components/collab/CommentsDecisionsTab';
import PersonalTodosTab from '../components/collab/PersonalTodosTab';
import { useAppContext } from '../store/AppContext';

type WorkspaceTab = 'todos' | 'approvals' | 'comments' | 'admin';

const TABS: Array<{ key: WorkspaceTab; label: string }> = [
  { key: 'todos', label: '个人待办与 SLA' },
  { key: 'approvals', label: '统一审批与变更通知' },
  { key: 'comments', label: '评论 @ 协同与拍板' },
  { key: 'admin', label: '账号权限、审计与租户' },
];

export default function WorkspaceHubPage() {
  const { currentUser } = useAppContext();
  const [searchParams, setSearchParams] = useSearchParams();
  const initialTab = (searchParams.get('tab') as WorkspaceTab) || 'todos';
  const [tab, setTab] = useState<WorkspaceTab>(
    TABS.some((t) => t.key === initialTab) ? initialTab : 'todos',
  );

  useEffect(() => {
    const t = searchParams.get('tab') as WorkspaceTab;
    if (t && TABS.some((x) => x.key === t) && t !== tab) {
      setTab(t);
    }
  }, [searchParams, tab]);

  const switchTab = (next: WorkspaceTab) => {
    setTab(next);
    setSearchParams({ tab: next });
  };

  return (
    <div style={{ padding: '16px 20px', maxWidth: 1380, margin: '0 auto', display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="card" style={{ padding: '14px 18px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, color: '#0f172a' }}>角色协同、统一审批与治理工作台</h2>
          <div className="sub-text" style={{ marginTop: 4, fontSize: 12.5 }}>
            当前身份：<strong>{currentUser.display_name}</strong>（{currentUser.role}） · 当前租户：<code>{getActiveTenant()}</code>
          </div>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          {TABS.map((t) => (
            <button
              key={t.key}
              type="button"
              className={`btn btn-sm ${tab === t.key ? 'btn-primary' : ''}`}
              onClick={() => switchTab(t.key)}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'todos' && <PersonalTodosTab />}
      {tab === 'approvals' && <ApprovalsNoticesTab />}
      {tab === 'comments' && <CommentsDecisionsTab />}
      {tab === 'admin' && <AdminUsersAuditTenantsTab />}
    </div>
  );
}
