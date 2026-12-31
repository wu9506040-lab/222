import React, { useMemo, useState } from 'react';

export type SortDir = 'asc' | 'desc';

export interface TablePagerSortResult<T> {
  page: number;
  pageSize: number;
  totalPages: number;
  totalItems: number;
  sortKey: string;
  sortDir: SortDir;
  pagedRows: T[];
  selectedIds: Set<string>;
  setPage: (p: number) => void;
  setPageSize: (sz: number) => void;
  toggleSort: (key: string) => void;
  toggleSelect: (id: string) => void;
  toggleSelectPage: () => void;
  clearSelection: () => void;
}

/**
 * U19-U20 通用长表分页、排序与批量勾选 Hook（零 any）。
 */
export function useTablePagerSort<T>(
  rows: T[],
  getId: (row: T) => string,
  comparators: Record<string, (a: T, b: T) => number>,
  defaultSortKey = '',
  defaultSortDir: SortDir = 'desc',
  defaultPageSize = 15,
): TablePagerSortResult<T> {
  const [page, setPageRaw] = useState(1);
  const [pageSize, setPageSizeRaw] = useState(defaultPageSize);
  const [sortKey, setSortKey] = useState(defaultSortKey);
  const [sortDir, setSortDir] = useState<SortDir>(defaultSortDir);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());

  const sortedRows = useMemo(() => {
    const cmp = sortKey ? comparators[sortKey] : undefined;
    if (!cmp) return rows;
    const copy = [...rows];
    copy.sort((a, b) => (sortDir === 'asc' ? cmp(a, b) : cmp(b, a)));
    return copy;
  }, [rows, sortKey, sortDir, comparators]);

  const totalItems = sortedRows.length;
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
  const safePage = Math.min(page, totalPages);

  const pagedRows = useMemo(() => {
    const start = (safePage - 1) * pageSize;
    return sortedRows.slice(start, start + pageSize);
  }, [sortedRows, safePage, pageSize]);

  const setPage = (p: number) => setPageRaw(Math.max(1, Math.min(totalPages, p)));
  const setPageSize = (sz: number) => {
    setPageSizeRaw(sz);
    setPageRaw(1);
  };

  const toggleSort = (key: string) => {
    if (sortKey === key) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortKey(key);
      setSortDir('desc');
    }
    setPageRaw(1);
  };

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleSelectPage = () => {
    const ids = pagedRows.map(getId);
    const allSelected = ids.length > 0 && ids.every((id) => selectedIds.has(id));
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        ids.forEach((id) => next.delete(id));
      } else {
        ids.forEach((id) => next.add(id));
      }
      return next;
    });
  };

  const clearSelection = () => setSelectedIds(new Set());

  return {
    page: safePage,
    pageSize,
    totalPages,
    totalItems,
    sortKey,
    sortDir,
    pagedRows,
    selectedIds,
    setPage,
    setPageSize,
    toggleSort,
    toggleSelect,
    toggleSelectPage,
    clearSelection,
  };
}

export const TablePagerBar: React.FC<{
  page: number;
  pageSize: number;
  totalPages: number;
  totalItems: number;
  onPageChange: (p: number) => void;
  onPageSizeChange: (sz: number) => void;
}> = ({ page, pageSize, totalPages, totalItems, onPageChange, onPageSizeChange }) => {
  if (totalItems === 0) return null;
  return (
    <div className="ui-table-pager" data-testid="table-pager-bar">
      <span>
        共 <strong>{totalItems}</strong> 条 · 第 <strong>{page}</strong> / {totalPages} 页
      </span>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
          每页
          <select
            aria-label="每页显示条数"
            value={pageSize}
            onChange={(e) => onPageSizeChange(Number(e.target.value))}
            style={{ fontSize: 12, padding: '2px 6px', borderRadius: 5, border: '1px solid #cbd5e1' }}
          >
            <option value={10}>10</option>
            <option value={15}>15</option>
            <option value={30}>30</option>
            <option value={50}>50</option>
          </select>
        </label>
        <button type="button" className="btn btn-xs btn-ghost" disabled={page <= 1} onClick={() => onPageChange(page - 1)}>
          上一页
        </button>
        <button type="button" className="btn btn-xs btn-ghost" disabled={page >= totalPages} onClick={() => onPageChange(page + 1)}>
          下一页
        </button>
      </div>
    </div>
  );
};
