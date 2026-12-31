import React from 'react';

export interface PageStateBannerProps {
  loading?: boolean;
  error?: string;
  loadingText?: string;
  errorTitle?: string;
  fromCache?: boolean;
  onRetry?: () => void;
  compact?: boolean;
}

/**
 * U10/U11 统一的骨架加载与失败重试/缓存兜底组件：
 * 严禁在加载中或接口失败时把 KPI 伪装成健康的 0。
 */
export function PageStateBanner({
  loading = false,
  error = '',
  loadingText = '正在读取最新数据，请稍候…',
  errorTitle = '数据加载失败，暂不展示默认值以免误判',
  fromCache = false,
  onRetry,
  compact = false,
}: PageStateBannerProps) {
  if (error) {
    return (
      <div
        role="alert"
        data-state-banner="error"
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
          padding: compact ? '10px 14px' : '14px 18px',
          borderRadius: 10,
          background: fromCache ? '#fffbeb' : '#fef2f2',
          border: `1px solid ${fromCache ? '#fde68a' : '#fecaca'}`,
          color: fromCache ? '#92400e' : '#991b1b',
          fontSize: compact ? 12.5 : 13,
        }}
      >
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 700 }}>
            {fromCache ? `${errorTitle}（当前显示上次缓存快照）` : errorTitle}
          </div>
          <div style={{ fontSize: 12, color: fromCache ? '#b45309' : '#b91c1c', marginTop: 2 }}>{error}</div>
        </div>
        {onRetry && (
          <button
            type="button"
            className="btn btn-sm"
            style={{
              borderColor: fromCache ? '#f59e0b' : '#f87171',
              color: fromCache ? '#92400e' : '#991b1b',
              background: '#fff',
              flexShrink: 0,
            }}
            onClick={onRetry}
          >
            重试加载
          </button>
        )}
      </div>
    );
  }
  if (loading) {
    if (compact) {
      return (
        <div role="status" aria-busy="true" data-state-banner="loading" className="ui-skeleton-wrap">
          <div style={{ fontSize: 12.5, color: '#475569' }}>{loadingText}</div>
          <div className="ui-skeleton-line" style={{ width: '78%' }} />
          <div className="ui-skeleton-line" style={{ width: '56%' }} />
        </div>
      );
    }
    return (
      <div role="status" aria-busy="true" data-state-banner="loading" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div style={{ fontSize: 12.5, color: '#475569', padding: '2px 2px' }}>{loadingText}</div>
        <div className="ds-skeleton-grid">
          <div className="ds-skeleton-card" />
          <div className="ds-skeleton-card" />
          <div className="ds-skeleton-card" />
          <div className="ds-skeleton-card" />
        </div>
        <div className="ds-skeleton-panel" />
      </div>
    );
  }
  return null;
}

export interface WriteFeedbackBarProps {
  status: 'idle' | 'saving' | 'saved' | 'error';
  message?: string;
  onDismiss?: () => void;
}

/**
 * U12 写操作统一状态反馈条（提交中/已落账/失败）。
 */
export function WriteFeedbackBar({ status, message, onDismiss }: WriteFeedbackBarProps) {
  if (status === 'idle' || !message) return null;
  const cls =
    status === 'saving'
      ? 'ui-write-feedback is-saving'
      : status === 'saved'
        ? 'ui-write-feedback is-saved'
        : 'ui-write-feedback is-error';
  return (
    <div role="status" data-write-feedback={status} className={cls}>
      <span>{message}</span>
      {onDismiss && status !== 'saving' && (
        <button
          type="button"
          className="btn btn-xs btn-ghost"
          onClick={onDismiss}
          aria-label="关闭提示"
        >
          ✕
        </button>
      )}
    </div>
  );
}

export interface LoginGateProps {
  loginName: string;
  setLoginName: (v: string) => void;
  loginPwd: string;
  setLoginPwd: (v: string) => void;
  loginBusy: boolean;
  loginError: string;
  onSubmit: (e: React.FormEvent) => void;
}

/**
 * T18 未登录访客全页登录门禁：未鉴权前不渲染任何业务 KPI 或经营金额。
 */
export function LoginGate({
  loginName,
  setLoginName,
  loginPwd,
  setLoginPwd,
  loginBusy,
  loginError,
  onSubmit,
}: LoginGateProps) {
  return (
    <div
      data-login-gate="1"
      style={{
        minHeight: 'calc(100vh - 64px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 24,
        background: '#f8fafc',
      }}
    >
      <div
        style={{
          width: '100%',
          maxWidth: 400,
          background: '#fff',
          border: '1px solid #e2e8f0',
          borderRadius: 14,
          padding: '28px 26px',
          boxShadow: '0 8px 30px rgba(15, 23, 42, 0.06)',
        }}
      >
        <h1 style={{ margin: 0, fontSize: 19, color: '#0f172a', fontWeight: 700 }}>请登录产销一体智能平台</h1>
        <p style={{ margin: '6px 0 18px', fontSize: 12.5, color: '#64748b' }}>
          为保护企业经营数据与排产参数，未登录状态下不展示业务指标。请使用分配的岗位账号密码登录。
        </p>
        <form style={{ display: 'flex', flexDirection: 'column', gap: 12 }} onSubmit={onSubmit} noValidate>
          <label className="field-label">
            用户名
            <input
              className="text-input"
              autoComplete="username"
              value={loginName}
              onChange={(e) => setLoginName(e.target.value)}
              placeholder="请输入用户名"
              disabled={loginBusy}
              data-gate-username="1"
            />
          </label>
          <label className="field-label">
            密码
            <input
              className="text-input"
              type="password"
              autoComplete="current-password"
              value={loginPwd}
              onChange={(e) => setLoginPwd(e.target.value)}
              placeholder="请输入密码"
              disabled={loginBusy}
              data-gate-password="1"
            />
          </label>
          {loginError && (
            <div role="alert" style={{ fontSize: 12, color: '#b91c1c', background: '#fef2f2', padding: '6px 10px', borderRadius: 6, border: '1px solid #fecaca' }}>
              {loginError}
            </div>
          )}
          <button type="submit" className="btn btn-primary" disabled={loginBusy} data-gate-submit="1" style={{ marginTop: 4 }}>
            {loginBusy ? '登录中…' : '登录系统'}
          </button>
        </form>
      </div>
    </div>
  );
}
