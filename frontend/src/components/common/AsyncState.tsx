import { ReactNode } from 'react';

export interface AsyncStateProps {
  loading: boolean;
  error?: string | null;
  empty?: boolean;
  emptyMode?: 'no-data' | 'filtered';
  emptyText?: string;
  onClearFilters?: () => void;
  onRetry?: () => void;
  fromCache?: boolean;
  skeletonRows?: number;
  minHeight?: number;
  children: ReactNode;
}

/**
 * U10/U11/U13 统一异步四态容器：
 * 1) 骨架加载（Skeleton）
 * 2) 失败重试（区分彻底失败与缓存快照提示）
 * 3) 三态空态（真无数据 vs 筛选条件无匹配带一键清空 vs 加载异常）
 */
export function AsyncState({
  loading,
  error,
  empty = false,
  emptyMode = 'no-data',
  emptyText = '暂无数据记录',
  onClearFilters,
  onRetry,
  fromCache = false,
  skeletonRows = 4,
  minHeight = 140,
  children,
}: AsyncStateProps) {
  if (loading) {
    return (
      <div
        className="async-state-skeleton ui-skeleton-wrap"
        role="status"
        aria-busy="true"
        aria-label="正在加载数据"
        style={{ minHeight }}
      >
        {Array.from({ length: skeletonRows }).map((_, idx) => (
          <div
            key={idx}
            className="ui-skeleton-line"
            style={{
              height: idx === 0 ? 20 : 14,
              width: idx % 3 === 0 ? '96%' : idx % 3 === 1 ? '82%' : '68%',
            }}
          />
        ))}
      </div>
    );
  }

  if (error) {
    return (
      <div
        className="async-state-error"
        role="alert"
        data-empty-state="error"
        style={{
          minHeight,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          gap: 10,
          padding: 18,
          borderRadius: 8,
          background: fromCache ? '#fffbeb' : '#fef2f2',
          border: `1px solid ${fromCache ? '#fde68a' : '#fecaca'}`,
          color: fromCache ? '#92400e' : '#991b1b',
          textAlign: 'center',
        }}
      >
        <div style={{ fontWeight: 700, fontSize: 13 }}>
          {fromCache ? '实时数据获取失败（可重试恢复）' : '数据加载失败'}
        </div>
        <div style={{ fontSize: 12, color: fromCache ? '#b45309' : '#b91c1c', maxWidth: 420 }}>{error}</div>
        {onRetry && (
          <button type="button" className="btn btn-sm btn-secondary" onClick={onRetry}>
            重新加载
          </button>
        )}
      </div>
    );
  }

  if (empty) {
    const isFiltered = emptyMode === 'filtered';
    return (
      <div
        className="async-state-empty"
        data-empty-state={emptyMode}
        style={{
          minHeight,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          gap: 8,
          color: '#64748b',
          fontSize: 12.5,
          padding: 20,
          textAlign: 'center',
        }}
      >
        <div>{isFiltered ? '当前筛选条件下无匹配记录' : emptyText}</div>
        {isFiltered && onClearFilters && (
          <button type="button" className="btn btn-xs btn-soft" onClick={onClearFilters}>
            清空全部筛选条件
          </button>
        )}
      </div>
    );
  }

  return <>{children}</>;
}
