import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import type { ActualsStatusPayload, CsvValidationResult, IngestionCatalogItem } from './reviewTypes';

export default function ActualsImportTab() {
  const { pushToast } = useAppContext();
  const [status, setStatus] = useState<ActualsStatusPayload | null>(null);
  const [catalog, setCatalog] = useState<IngestionCatalogItem[]>([]);
  const [targetTable, setTargetTable] = useState('sales_history');
  const [file, setFile] = useState<File | null>(null);
  const [validation, setValidation] = useState<CsvValidationResult | null>(null);
  const [previewJobId, setPreviewJobId] = useState('');
  const [rollAsOf, setRollAsOf] = useState(true);
  const [receipt, setReceipt] = useState<Record<string, unknown> | null>(null);

  const load = useCallback(async () => {
    try {
      const [st, cat] = await Promise.all([
        apiGet<ActualsStatusPayload>('/actuals/status', undefined, { noCache: true }),
        apiGet<{ tables: IngestionCatalogItem[] }>('/ingestion/catalog', undefined, { noCache: true }),
      ]);
      setStatus(st);
      setCatalog(cat.tables || []);
    } catch (e) {
      pushToast('err', `加载实绩回流状态失败：${(e as Error).message}`);
    }
  }, [pushToast]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleDownloadTemplate = async (tbl: string) => {
    try {
      const token = window.localStorage.getItem('platform_auth_token') || '';
      const resp = await fetch(`/api/v1/actuals/templates/${tbl}`, {
        headers: token ? { 'X-Platform-Token': token } : {},
      });
      if (!resp.ok) throw new Error(`模板下载失败 (${resp.status})`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${tbl}_template.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      pushToast('ok', `已下载 ${tbl} 标准模板`);
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleValidateAndPreview = async () => {
    if (!file) {
      pushToast('err', '请先选择 CSV 文件');
      return;
    }
    try {
      const fd = new FormData();
      fd.append('file', file);
      fd.append('target_table', targetTable);
      const token = window.localStorage.getItem('platform_auth_token') || '';
      const valResp = await fetch('/api/v1/ingestion/validate-csv', {
        method: 'POST',
        headers: token ? { 'X-Platform-Token': token } : {},
        body: fd,
      });
      const valJson = await valResp.json();
      if (!valResp.ok) throw new Error(valJson.message || '校验请求失败');
      const vRes = valJson.data as CsvValidationResult;
      setValidation(vRes);
      if (vRes.valid) {
        const fd2 = new FormData();
        fd2.append('file', file);
        const pResp = await fetch('/api/v1/ingestion/preview', {
          method: 'POST',
          headers: token ? { 'X-Platform-Token': token } : {},
          body: fd2,
        });
        const pJson = await pResp.json();
        if (pResp.ok && pJson.data?.job_id) {
          setPreviewJobId(String(pJson.data.job_id));
        }
        pushToast('ok', `校验通过：共 ${vRes.total_rows} 行有效，可确认入库`);
      } else {
        setPreviewJobId('');
        pushToast('err', `发现 ${vRes.error_rows} 行异常，请按下方坏行坏列明细修正`);
      }
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleCommit = async () => {
    if (!previewJobId) return;
    try {
      const res = await apiPost<Record<string, unknown>>('/actuals/commit', {
        job_id: previewJobId,
        target_table: targetTable,
        roll_as_of_date: rollAsOf,
      });
      setReceipt(res);
      pushToast('ok', '实绩导入成功，已生成回执（支持整批撤销）');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  const handleRollback = async (jobId: string) => {
    try {
      await apiPost(`/ingestion/jobs/${jobId}/rollback`, {});
      pushToast('ok', `已整批撤销导入任务 ${jobId}`);
      setReceipt(null);
      setPreviewJobId('');
      void load();
    } catch (e) {
      pushToast('err', (e as Error).message);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10 }}>
        {(status?.feeds || []).map((f) => (
          <div key={f.key} className="card" style={{ padding: '12px 14px' }}>
            <div style={{ fontWeight: 700, fontSize: 13 }}>{f.label}</div>
            <div className="tnum" style={{ fontSize: 20, fontWeight: 700, marginTop: 4 }}>{f.row_count.toLocaleString()} 行</div>
            <div className="sub-text" style={{ fontSize: 11.5, marginTop: 4 }}>
              最新日期：{f.latest_date || '暂无'} · 隔离：{f.quarantine_count}
            </div>
            <button type="button" className="btn btn-sm btn-ghost" style={{ marginTop: 6 }} onClick={() => void handleDownloadTemplate(f.table_name)}>
              下载模板 CSV
            </button>
          </div>
        ))}
      </div>

      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 8 }}>
          实绩回流 / 批量 CSV 校验、预览入库与整批撤销（当前基准日：<code>{status?.as_of_date || '—'}</code>）
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <select className="input" style={{ width: 230 }} value={targetTable} onChange={(e) => setTargetTable(e.target.value)}>
            {catalog.map((t) => <option key={t.table_name} value={t.table_name}>{t.label}</option>)}
          </select>
          <input type="file" accept=".csv" onChange={(e) => { setFile(e.target.files?.[0] || null); setValidation(null); setPreviewJobId(''); }} />
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
            <input type="checkbox" checked={rollAsOf} onChange={(e) => setRollAsOf(e.target.checked)} />
            导入销量后自动滚动基准日
          </label>
          <button type="button" className="btn btn-sm" onClick={() => void handleValidateAndPreview()}>校验并预览</button>
          {previewJobId && (
            <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleCommit()}>确认入库</button>
          )}
        </div>

        {validation && (
          <div style={{ marginTop: 10, padding: 10, borderRadius: 8, border: validation.valid ? '1px solid #bbf7d0' : '1px solid #fca5a5', background: validation.valid ? '#f0fdf4' : '#fef2f2' }}>
            <div style={{ fontWeight: 700, fontSize: 12.5, color: validation.valid ? '#15803d' : '#b91c1c' }}>
              {validation.valid
                ? `校验通过：共 ${validation.total_rows} 行全部合法`
                : `校验未通过：共 ${validation.total_rows} 行，异常 ${validation.error_rows} 行`}
            </div>
            {validation.errors.length > 0 && (
              <ul style={{ margin: '6px 0 0 18px', fontSize: 12, color: '#991b1b' }}>
                {validation.errors.slice(0, 12).map((er, i) => (
                  <li key={`${er.row_no}-${er.column}-${i}`}>
                    第 {er.row_no} 行 / 列 <code>{er.column}</code>：{er.reason}（原值：{er.raw_value || '空'}）
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        {receipt && (
          <div style={{ marginTop: 10, padding: 10, borderRadius: 8, border: '1px solid #93c5fd', background: '#eff6ff', fontSize: 12 }}>
            <strong>入库回执：</strong>任务 <code>{String(receipt.job_id || previewJobId)}</code> · 基准日 {String(receipt.prev_as_of_date)} → {String(receipt.new_as_of_date)} · 最新 WAPE {String(receipt.wape_pct)}% / Bias {String(receipt.bias_pct)}%
            <button type="button" className="btn btn-sm" style={{ marginLeft: 10, color: '#dc2626' }} onClick={() => void handleRollback(String(receipt.job_id || previewJobId))}>
              撤销整批导入
            </button>
          </div>
        )}
      </div>

      <div className="card" style={{ padding: 14 }}>
        <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 8 }}>受支持标准导入表清单（{catalog.length} 张表）</div>
        <div style={{ overflowX: 'auto' }}>
          <table className="table" style={{ width: '100%', fontSize: 12 }}>
            <thead><tr><th>目标表</th><th>必填字段</th><th>可选字段</th><th>模板</th></tr></thead>
            <tbody>
              {catalog.map((t) => (
                <tr key={t.table_name}>
                  <td><strong>{t.label}</strong></td>
                  <td><code>{t.required_fields.join(', ')}</code></td>
                  <td className="sub-text">{t.optional_fields.join(', ')}</td>
                  <td><button type="button" className="btn btn-sm btn-ghost" onClick={() => void handleDownloadTemplate(t.table_name)}>下载 CSV</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
