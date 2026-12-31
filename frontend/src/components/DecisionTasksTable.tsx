import React, { useMemo } from 'react';
import { fmtNum } from '../api/client';
import { TablePagerBar, useTablePagerSort } from './common/TableControls';
import { downloadCsv } from '../utils/csv';
import type { DecisionRow } from '../utils/decisionRows';

interface Props {
  rows: DecisionRow[];
  totalRowCount: number;
  asOfDate: string;
  branchBusyId: string;
  getOwnerSla: (r: DecisionRow) => { owner: string; sla: string; cls: string };
  onOpenBranch: (r: DecisionRow) => void;
  onNavigate: (path: string) => void;
  onClearFilters: () => void;
  onToast: (kind: 'ok' | 'err' | 'warn', msg: string) => void;
}

export const DecisionTasksTable: React.FC<Props> = ({
  rows,
  totalRowCount,
  asOfDate,
  branchBusyId,
  getOwnerSla,
  onOpenBranch,
  onNavigate,
  onClearFilters,
  onToast,
}) => {
  const comparators = useMemo<Record<string, (a: DecisionRow, b: DecisionRow) => number>>(() => ({
    severity: (a, b) => (a.severity === 'high' ? 2 : 1) - (b.severity === 'high' ? 2 : 1),
    impact: (a, b) => Number(a.salesImpactYuan || 0) - Number(b.salesImpactYuan || 0),
    title: (a, b) => a.title.localeCompare(b.title, 'zh-CN'),
  }), []);

  const tableCtrl = useTablePagerSort<DecisionRow>(rows, (r) => r.id, comparators, 'impact', 'desc', 10);

  const handleExportSelectedCsv = () => {
    const picked = rows.filter((r) => tableCtrl.selectedIds.has(r.id));
    if (picked.length === 0) return;
    const headers = ['级别', '异常事项', '明细说明', '金额口径', '涉险金额(元)'];
    const body = picked.map((r) => [
      r.severity === 'high' ? '高优' : '关注',
      r.title,
      r.detail,
      r.amountKind || '',
      Math.round(r.salesImpactYuan || 0),
    ]);
    downloadCsv([headers, ...body], `decision_selected_${asOfDate || 'export'}.csv`);
    onToast('ok', `已批量导出 ${picked.length} 条已勾选异常任务`);
  };

  return (
    <div className="v136-card-scroll">
      {tableCtrl.selectedIds.size > 0 && (
        <div className="ui-bulk-bar" data-testid="bulk-action-bar">
          <span>已勾选 <strong>{tableCtrl.selectedIds.size}</strong> 条异常任务</span>
          <div style={{ display: 'flex', gap: 6 }}>
            <button type="button" className="btn btn-xs btn-primary" onClick={handleExportSelectedCsv}>
              批量导出已选 CSV
            </button>
            <button type="button" className="btn btn-xs btn-ghost" onClick={tableCtrl.clearSelection}>
              取消勾选
            </button>
          </div>
        </div>
      )}
      <table className="v136-table">
        <thead>
          <tr>
            <th style={{ width: 28 }}>
              <input
                type="checkbox"
                aria-label="全选当前页异常"
                checked={tableCtrl.pagedRows.length > 0 && tableCtrl.pagedRows.every((r) => tableCtrl.selectedIds.has(r.id))}
                onChange={tableCtrl.toggleSelectPage}
              />
            </th>
            <th>
              <button type="button" className="ui-sort-btn" data-testid="sort-severity-btn" onClick={() => tableCtrl.toggleSort('severity')}>
                级别 {tableCtrl.sortKey === 'severity' ? (tableCtrl.sortDir === 'asc' ? '↑' : '↓') : '⇅'}
              </button>
            </th>
            <th>
              <button type="button" className="ui-sort-btn" onClick={() => tableCtrl.toggleSort('title')}>
                异常事项与影响说明 {tableCtrl.sortKey === 'title' ? (tableCtrl.sortDir === 'asc' ? '↑' : '↓') : '⇅'}
              </button>
            </th>
            <th>责任岗位 / SLA</th>
            <th className="num">
              <button type="button" className="ui-sort-btn" data-testid="sort-impact-btn" onClick={() => tableCtrl.toggleSort('impact')}>
                金额口径 / 数值 {tableCtrl.sortKey === 'impact' ? (tableCtrl.sortDir === 'asc' ? '↑' : '↓') : '⇅'}
              </button>
            </th>
            <th style={{ textAlign: 'right' }}>处置动作</th>
          </tr>
        </thead>
        <tbody>
          {tableCtrl.pagedRows.map((r) => {
            const os = getOwnerSla(r);
            const checked = tableCtrl.selectedIds.has(r.id);
            return (
              <tr key={r.id} className="ui-clickable-row">
                <td>
                  <input
                    type="checkbox"
                    aria-label={`勾选 ${r.title}`}
                    checked={checked}
                    onChange={() => tableCtrl.toggleSelect(r.id)}
                  />
                </td>
                <td>
                  <span className={`v136-status ${r.severity === 'high' ? 'is-risk' : 'is-warn'}`}>
                    {r.severity === 'high' ? '高优' : '关注'}
                  </span>
                </td>
                <td>
                  <div style={{ fontWeight: 600, color: '#0f172a' }}>{r.title}</div>
                  <div style={{ fontSize: 11.5, color: '#64748b' }}>{r.detail}</div>
                </td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  <div style={{ fontSize: 11.5, fontWeight: 600, color: '#334155' }}>{os.owner}</div>
                  <span className={`pill ${os.cls}`} style={{ fontSize: 11, padding: '1px 5px', marginTop: 2 }}>{os.sla}</span>
                </td>
                <td
                  className="num tnum"
                  style={{ fontWeight: 600, whiteSpace: 'nowrap', color: r.amountKind === '资金占用' ? '#b45309' : '#0f172a' }}
                  title={r.salesImpactYuan > 0 ? `精确金额：¥${fmtNum(r.salesImpactYuan)}` : undefined}
                >
                  {r.salesImpactYuan > 0 ? (
                    <span>
                      <small style={{ fontSize: 11, fontWeight: 500, color: '#64748b', marginRight: 4 }}>{r.amountKind}</small>
                      {r.salesImpactYuan >= 10000
                        ? `¥${(r.salesImpactYuan / 10000).toFixed(1)}万`
                        : `¥${fmtNum(r.salesImpactYuan)}`}
                    </span>
                  ) : '—'}
                </td>
                <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                  <div style={{ display: 'inline-flex', gap: 6 }}>
                    <button
                      type="button"
                      className="btn btn-xs btn-soft"
                      disabled={branchBusyId === r.id}
                      onClick={() => onOpenBranch(r)}
                    >
                      {branchBusyId === r.id ? '算中…' : '生成分支'}
                    </button>
                    <button type="button" className="btn btn-xs btn-ghost" onClick={() => onNavigate(r.targetPath)}>
                      {r.actionLabel}
                    </button>
                  </div>
                </td>
              </tr>
            );
          })}
          {rows.length === 0 && (
            <tr>
              <td colSpan={6} style={{ textAlign: 'center', color: '#64748b', padding: 22 }}>
                {totalRowCount > 0 ? (
                  <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 }}>
                    <span>当前筛选或搜索条件下无匹配异常（全厂共 {totalRowCount} 条）</span>
                    <button type="button" className="btn btn-xs btn-soft" onClick={onClearFilters}>
                      清空全部筛选条件
                    </button>
                  </div>
                ) : (
                  <div style={{ color: '#059669' }}>当前筛选条件下无待处置异常 🎉</div>
                )}
              </td>
            </tr>
          )}
        </tbody>
      </table>
      <TablePagerBar
        page={tableCtrl.page}
        pageSize={tableCtrl.pageSize}
        totalPages={tableCtrl.totalPages}
        totalItems={tableCtrl.totalItems}
        onPageChange={tableCtrl.setPage}
        onPageSizeChange={tableCtrl.setPageSize}
      />
    </div>
  );
};
