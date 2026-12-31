import { useCallback, useEffect, useState } from 'react';
import { apiDelete, apiGet, apiPatch, apiPost, getActiveTenant, setActiveTenant } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import {
  ALL_ROLES,
  type AuditLogsPayload,
  type ManagedUser,
  type RbacRoleRow,
  type TenantItem,
} from './collabTypes';

export default function AdminUsersAuditTenantsTab() {
  const { pushToast, currentUser, refreshAll } = useAppContext();
  const isAdmin = currentUser.role === '管理层';

  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [matrix, setMatrix] = useState<RbacRoleRow[]>([]);
  const [audit, setAudit] = useState<AuditLogsPayload | null>(null);
  const [tenants, setTenants] = useState<TenantItem[]>([]);
  const [activeTenant, setActiveTenantState] = useState(getActiveTenant());

  // 建号表单
  const [newUname, setNewUname] = useState('');
  const [newDname, setNewDname] = useState('');
  const [newPwd, setNewPwd] = useState('123456');
  const [newRole, setNewRole] = useState<string>('车间班长');
  const [newScope, setNewScope] = useState('all');

  // 审计筛选
  const [auditQ, setAuditQ] = useState('');
  const [auditActor, setAuditActor] = useState('');
  const [auditTarget, setAuditTarget] = useState('');
  const [auditAction, setAuditAction] = useState('');
  const [hideLogin, setHideLogin] = useState(true);
  const [auditPage, setAuditPage] = useState(1);

  // 租户表单
  const [newSlug, setNewSlug] = useState('');
  const [newTenantName, setNewTenantName] = useState('');
  const [delConfirm, setDelConfirm] = useState<Record<string, string>>({});

  const loadCore = useCallback(async () => {
    try {
      const [uRes, mRes, tRes] = await Promise.all([
        apiGet<{ users: ManagedUser[] }>('/auth/users', { include_inactive: true }, { noCache: true }),
        apiGet<{ roles: RbacRoleRow[] }>('/collab/rbac-matrix', undefined, { noCache: true }),
        apiGet<{ items: TenantItem[] }>('/platform/tenants', undefined, { noCache: true }),
      ]);
      setUsers(uRes.users || []);
      setMatrix(mRes.roles || []);
      setTenants(tRes.items || []);
    } catch (e) {
      pushToast('err', `加载管理数据失败：${(e as Error).message}`);
    }
  }, [pushToast]);

  const loadAudit = useCallback(async () => {
    try {
      const res = await apiGet<AuditLogsPayload>(
        '/collab/audit-logs',
        {
          q: auditQ.trim(),
          actor: auditActor.trim(),
          target_obj: auditTarget.trim(),
          action_type: auditAction,
          hide_login: hideLogin,
          page: auditPage,
          page_size: 20,
        },
        { noCache: true },
      );
      setAudit(res);
    } catch (e) {
      pushToast('err', `加载审计日志失败：${(e as Error).message}`);
    }
  }, [auditQ, auditActor, auditTarget, auditAction, hideLogin, auditPage, pushToast]);

  useEffect(() => {
    void loadCore();
  }, [loadCore]);

  useEffect(() => {
    void loadAudit();
  }, [loadAudit]);

  const handleCreateUser = async () => {
    if (!newUname.trim() || !newPwd.trim()) {
      pushToast('err', '请填写登录账号和初始密码');
      return;
    }
    try {
      await apiPost('/auth/users', {
        username: newUname.trim(),
        display_name: newDname.trim() || newUname.trim(),
        password: newPwd,
        role: newRole,
        factory_scope: newScope,
        must_change_password: false,
      });
      pushToast('ok', `已创建账号 ${newUname.trim()}（${newRole}）`);
      setNewUname('');
      setNewDname('');
      void loadCore();
      void loadAudit();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleToggleActive = async (u: ManagedUser) => {
    try {
      await apiPatch(`/auth/users/${u.user_id}`, { is_active: !u.is_active });
      pushToast('ok', `${u.username} 已${u.is_active ? '停用' : '启用'}`);
      void loadCore();
      void loadAudit();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleUnlock = async (u: ManagedUser) => {
    try {
      await apiPost(`/auth/users/${u.user_id}/unlock`, {});
      pushToast('ok', `已解除 ${u.username} 登录锁定`);
      void loadCore();
      void loadAudit();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleResetPwd = async (u: ManagedUser) => {
    const next = window.prompt(`为「${u.username}」设置新密码（至少 6 位）：`, '123456');
    if (!next) return;
    try {
      await apiPost(`/auth/users/${u.user_id}/reset-password`, {
        new_password: next,
        must_change_password: false,
      });
      pushToast('ok', `已重置 ${u.username} 密码并吊销旧会话`);
      void loadAudit();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleExportCsv = async () => {
    try {
      const qs = new URLSearchParams({
        q: auditQ.trim(),
        actor: auditActor.trim(),
        target_obj: auditTarget.trim(),
        action_type: auditAction,
        hide_login: String(hideLogin),
      });
      const token = window.localStorage.getItem('platform_auth_token') || '';
      const resp = await fetch(`/api/v1/collab/audit-logs/export?${qs.toString()}`, {
        headers: token ? { 'X-Platform-Token': token } : {},
      });
      if (!resp.ok) throw new Error(`导出失败 (${resp.status})`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'audit_logs.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      pushToast('ok', '审计日志 CSV 已开始下载');
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleCreateTenant = async () => {
    if (!newSlug.trim() || !newTenantName.trim()) {
      pushToast('err', '请填写租户标识（小写字母/数字/下划线）和显示名称');
      return;
    }
    try {
      await apiPost('/platform/tenants', {
        tenant_slug: newSlug.trim().toLowerCase(),
        display_name: newTenantName.trim(),
        industry_pack_id: 'discrete_mfg',
      });
      pushToast('ok', `已创建隔离租户 ${newSlug.trim()}`);
      setNewSlug('');
      setNewTenantName('');
      void loadCore();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleSwitchTenant = async (slug: string) => {
    try {
      const res = await apiPost<{ tenant_slug: string; token: string }>(`/platform/tenants/${slug}/switch-token`, {});
      setActiveTenant(res.tenant_slug, res.token);
      setActiveTenantState(res.tenant_slug);
      pushToast('ok', `已切换至租户：${res.tenant_slug}（令牌已重新绑定）`);
      refreshAll();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleSoftDeleteTenant = async (slug: string) => {
    const confirmVal = (delConfirm[slug] || '').trim();
    if (confirmVal !== slug) {
      pushToast('err', `请先输入完整租户标识「${slug}」以确认删除`);
      return;
    }
    try {
      await apiDelete(`/platform/tenants/${slug}?confirm_slug=${encodeURIComponent(confirmVal)}`);
      pushToast('ok', `租户 ${slug} 已自动备份并移入回收站（可恢复）`);
      void loadCore();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleRestoreTenant = async (slug: string) => {
    try {
      await apiPost(`/platform/tenants/${slug}/restore`, {});
      pushToast('ok', `租户 ${slug} 已恢复上线`);
      void loadCore();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* 1. 用户管理 */}
      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>
          账号与岗位管理（{users.length} 个账号 · 支持建号/停启用/解锁/重置密码）
        </div>
        {isAdmin && (
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr 1fr 0.8fr auto', gap: 8, marginBottom: 12 }}>
            <input className="input" placeholder="登录名 (英文)" value={newUname} onChange={(e) => setNewUname(e.target.value)} />
            <input className="input" placeholder="姓名" value={newDname} onChange={(e) => setNewDname(e.target.value)} />
            <input className="input" placeholder="初始密码" value={newPwd} onChange={(e) => setNewPwd(e.target.value)} />
            <select className="input" value={newRole} onChange={(e) => setNewRole(e.target.value)}>
              {ALL_ROLES.map((r) => (
                <option key={r} value={r}>{r}</option>
              ))}
            </select>
            <input className="input" placeholder="工厂范围" value={newScope} onChange={(e) => setNewScope(e.target.value)} />
            <button type="button" className="btn btn-primary" onClick={() => void handleCreateUser()}>新增账号</button>
          </div>
        )}
        <div style={{ overflowX: 'auto' }}>
          <table className="table" style={{ width: '100%', fontSize: 12 }}>
            <thead>
              <tr>
                <th>账号</th>
                <th>姓名</th>
                <th>岗位角色</th>
                <th>工厂范围</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.user_id}>
                  <td><code>{u.username}</code></td>
                  <td>{u.display_name}</td>
                  <td><span className="pill" style={{ fontSize: 11 }}>{u.role}</span></td>
                  <td>{u.factory_scope || 'all'}</td>
                  <td>
                    {u.is_active ? (
                      <span style={{ color: '#16a34a', fontWeight: 600 }}>启用</span>
                    ) : (
                      <span style={{ color: '#64748b' }}>已停用</span>
                    )}
                    {u.is_locked && (
                      <span style={{ color: '#dc2626', fontWeight: 700, marginLeft: 6 }}>
                        已锁定({u.failed_attempts})
                      </span>
                    )}
                  </td>
                  <td style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {isAdmin && (
                      <>
                        <button type="button" className="btn btn-sm" onClick={() => void handleToggleActive(u)}>
                          {u.is_active ? '停用' : '启用'}
                        </button>
                        <button type="button" className="btn btn-sm" onClick={() => void handleUnlock(u)}>
                          解锁
                        </button>
                        <button type="button" className="btn btn-sm btn-ghost" onClick={() => void handleResetPwd(u)}>
                          重置密码
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* 2. 9角色权限矩阵 */}
      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>9 大岗位细粒度权限矩阵（查看 / 编辑 / 审批 / 配置）</div>
        <div style={{ overflowX: 'auto' }}>
          <table className="table" style={{ width: '100%', fontSize: 12 }}>
            <thead>
              <tr>
                <th>角色</th>
                <th>查看范围</th>
                <th>编辑权限</th>
                <th>审批权限</th>
                <th>全局配置</th>
              </tr>
            </thead>
            <tbody>
              {matrix.map((m) => (
                <tr key={m.role}>
                  <td><strong>{m.role}</strong></td>
                  <td>{m.view_domains.join('、')}</td>
                  <td>{m.edit_domains.join('、')}</td>
                  <td>{m.approve_domains.join('、')}</td>
                  <td>{m.config_access}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* 3. 审计日志筛选与导出 */}
      <div className="card" style={{ padding: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
          <div style={{ fontWeight: 700, fontSize: 13 }}>
            审计日志检索与导出（共 {audit?.total ?? 0} 条{hideLogin && audit ? ` · 已折叠登录事件 ${audit.hidden_login_count} 条` : ''}）
          </div>
          <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleExportCsv()}>
            导出 CSV
          </button>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr 1fr 1fr auto auto', gap: 8, marginBottom: 10, alignItems: 'center' }}>
          <input className="input" placeholder="关键词检索..." value={auditQ} onChange={(e) => { setAuditQ(e.target.value); setAuditPage(1); }} />
          <input className="input" placeholder="操作人" value={auditActor} onChange={(e) => { setAuditActor(e.target.value); setAuditPage(1); }} />
          <input className="input" placeholder="目标对象 (如 MO/CR)" value={auditTarget} onChange={(e) => { setAuditTarget(e.target.value); setAuditPage(1); }} />
          <select className="input" value={auditAction} onChange={(e) => { setAuditAction(e.target.value); setAuditPage(1); }}>
            <option value="">全部动作类型</option>
            {(audit?.facets.action_types || []).map((t) => (
              <option key={t} value={t}>{t}</option>
            ))}
          </select>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, whiteSpace: 'nowrap' }}>
            <input type="checkbox" checked={hideLogin} onChange={(e) => { setHideLogin(e.target.checked); setAuditPage(1); }} />
            折叠登录噪声
          </label>
          <button type="button" className="btn btn-sm" onClick={() => void loadAudit()}>筛选</button>
        </div>
        <div style={{ overflowX: 'auto' }}>
          <table className="table" style={{ width: '100%', fontSize: 11.5 }}>
            <thead>
              <tr>
                <th>时间</th>
                <th>操作人</th>
                <th>动作</th>
                <th>对象</th>
                <th>变更前 → 变更后</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {(audit?.items || []).map((row) => (
                <tr key={row.id}>
                  <td style={{ whiteSpace: 'nowrap' }}>{row.logged_at}</td>
                  <td>{row.actor}</td>
                  <td><span className="pill" style={{ fontSize: 10.5 }}>{row.action_type}</span></td>
                  <td><code>{row.target_obj}</code></td>
                  <td style={{ maxWidth: 340, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {row.before_val ? `${row.before_val} → ` : ''}{row.after_val}
                  </td>
                  <td>{row.approval_status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 8, alignItems: 'center' }}>
          <button type="button" className="btn btn-sm" disabled={auditPage <= 1} onClick={() => setAuditPage((p) => Math.max(1, p - 1))}>
            上一页
          </button>
          <span className="sub-text" style={{ fontSize: 12 }}>第 {auditPage} 页</span>
          <button
            type="button"
            className="btn btn-sm"
            disabled={!audit || audit.items.length < 20}
            onClick={() => setAuditPage((p) => p + 1)}
          >
            下一页
          </button>
        </div>
      </div>

      {/* 4. 多租户隔离切换与安全删除 */}
      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>
          多租户空间管理（当前绑定的租户：<code>{activeTenant}</code> · 令牌强校验防越权）
        </div>
        {isAdmin && (
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1.5fr auto', gap: 8, marginBottom: 12 }}>
            <input className="input" placeholder="租户标识（小写字母/数字/下划线）" value={newSlug} onChange={(e) => setNewSlug(e.target.value)} />
            <input className="input" placeholder="租户显示名称（如：华东二厂）" value={newTenantName} onChange={(e) => setNewTenantName(e.target.value)} />
            <button type="button" className="btn btn-primary" onClick={() => void handleCreateTenant()}>创建租户</button>
          </div>
        )}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {tenants.map((t) => (
            <div
              key={t.tenant_slug}
              style={{
                padding: '10px 12px',
                borderRadius: 10,
                border: t.tenant_slug === activeTenant ? '1px solid #2563eb' : '1px solid var(--line-soft)',
                background: t.status === 'soft_deleted' ? '#f8fafc' : '#fff',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 8,
                flexWrap: 'wrap',
              }}
            >
              <div>
                <strong>{t.display_name}</strong> (<code>{t.tenant_slug}</code>)
                <span className="pill" style={{ marginLeft: 8, fontSize: 11 }}>{t.status}</span>
                <span className="sub-text" style={{ marginLeft: 8, fontSize: 11.5 }}>{t.storage_label}</span>
              </div>
              <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                {isAdmin && t.status === 'active' && (
                  <button type="button" className="btn btn-sm" onClick={() => void handleSwitchTenant(t.tenant_slug)}>
                    {t.tenant_slug === activeTenant ? '当前使用中' : '切换至此租户'}
                  </button>
                )}
                {isAdmin && !t.is_default && t.status === 'active' && (
                  <>
                    <input
                      className="input"
                      style={{ width: 150, height: 28, fontSize: 11.5 }}
                      placeholder={`输入 ${t.tenant_slug} 确认`}
                      value={delConfirm[t.tenant_slug] || ''}
                      onChange={(e) => setDelConfirm((prev) => ({ ...prev, [t.tenant_slug]: e.target.value }))}
                    />
                    <button
                      type="button"
                      className="btn btn-sm"
                      style={{ color: '#dc2626', borderColor: '#fca5a5' }}
                      onClick={() => void handleSoftDeleteTenant(t.tenant_slug)}
                    >
                      软删除(备份)
                    </button>
                  </>
                )}
                {isAdmin && t.status === 'soft_deleted' && (
                  <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleRestoreTenant(t.tenant_slug)}>
                    恢复租户
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
