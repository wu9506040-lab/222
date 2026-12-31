import React from 'react';

export interface PageStateBannerProps {
  loading?: boolean;
  error?: string;
  loadingText?: string;
  errorTitle?: string;
  onRetry?: () => void;
  compact?: boolean;
}

/**
 * 统一的加载/错误重试状态组件：严禁在加载中或接口失败时把 KPI 伪装成健康的 0。
 */
export function PageStateBanner({
  loading = false,
  error = '',
  loadingText = '正在读取最新数据，请稍候…',
  errorTitle = '数据加载失败，暂不展示默认值以免误判',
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
          padding: compact ? '10px 14px' : '16px 20px',
          borderRadius: 10,
          background: '#fef2f2',
          border: '1px solid #fecaca',
          color: '#991b1b',
          fontSize: compact ? 12.5 : 13.5,
        }}
      >
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 700 }}>{errorTitle}</div>
          <div style={{ fontSize: 12, color: '#b91c1c', marginTop: 2 }}>{error}</div>
        </div>
        {onRetry && (
          <button
            type="button"
            className="btn btn-sm"
            style={{ borderColor: '#f87171', color: '#991b1b', background: '#fff', flexShrink: 0 }}
            onClick={onRetry}
          >
            重试加载
          </button>
        )}
      </div>
    );
  }
  if (loading) {
    return (
      <div
        role="status"
        data-state-banner="loading"
        style={{
          padding: compact ? '10px 14px' : '20px 24px',
          borderRadius: 10,
          background: '#f8fafc',
          border: '1px solid #e2e8f0',
          color: '#475569',
          fontSize: compact ? 12.5 : 13.5,
        }}
      >
        {loadingText}
      </div>
    );
  }
  return null;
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
