import React from 'react';

export function UnifiedPageHeader({
  eyebrow,
  title,
  description,
  scopeLabel,
  actions,
}: {
  eyebrow: string;
  title: string;
  description: string;
  scopeLabel: string;
  actions?: React.ReactNode;
}) {
  return (
    <header className="v2p-head">
      <div className="v2p-head-main">
        <span className="v2p-eyebrow">{eyebrow}</span>
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
      <div className="v2p-head-side">
        <span className="v2p-scope" data-testid="v2p-scope-chip">{scopeLabel}</span>
        {actions ? <div className="v2p-actions">{actions}</div> : null}
      </div>
    </header>
  );
}

export function UnifiedPageState({
  scopeLoading,
  scopeError,
  loading,
  error,
  hasData,
  emptyText,
  onRetry,
  onRetryScope,
}: {
  scopeLoading: boolean;
  scopeError: string;
  loading: boolean;
  error: string;
  hasData: boolean;
  emptyText: string;
  onRetry?: () => void;
  onRetryScope?: () => void;
}) {
  if (scopeError) {
    return (
      <div className="v2p-alert" data-testid="v2p-scope-error">
        账套/工厂范围加载失败：{scopeError}
        {onRetryScope ? <button type="button" className="v2p-link-btn" onClick={onRetryScope}>重试</button> : null}
      </div>
    );
  }
  if (loading || scopeLoading) {
    return <div className="v2p-loading" data-testid="v2p-loading">正在读取标准计划数据…</div>;
  }
  if (error) {
    return (
      <div className="v2p-alert" data-testid="v2p-error">
        标准计划数据加载失败：{error}
        {onRetry ? <button type="button" className="v2p-link-btn" onClick={onRetry}>重新加载</button> : null}
      </div>
    );
  }
  if (!hasData) {
    return <div className="v2p-empty" data-testid="v2p-empty">{emptyText}</div>;
  }
  return null;
}
