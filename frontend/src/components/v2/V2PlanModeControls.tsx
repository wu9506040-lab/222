import { useEffect, useState } from 'react';
import { apiPost, isAbortError } from '../../api/client';
import { useAppContext } from '../../store/AppContext';
import { fmtNum, type V2ContextData, type V2Scope } from '../../utils/v2Api';

/** 统一的 MTS/MTO 计划模式快切控件：上下文驱动 SKU 下拉与预测权重 1↔0 切换。 */
export function V2PlanModeControls({
  ctx,
  scope,
  reload,
  testPrefix = 'v2-plan',
}: {
  ctx: V2ContextData | null;
  scope: V2Scope | null;
  reload: () => void;
  testPrefix?: string;
}) {
  const { pushToast } = useAppContext();
  const [selectedItem, setSelectedItem] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setSelectedItem((prev) => (prev && ctx?.items?.some((it) => it.item_code === prev) ? prev : (ctx?.items?.[0]?.item_code || '')));
  }, [ctx]);

  const items = ctx?.items || [];
  const selectedInfo = items.find((it) => it.item_code === selectedItem);
  const modeInfo = selectedItem ? ctx?.planning_modes?.[selectedItem] : undefined;
  const currentMode = String(modeInfo?.plan_mode || 'MTS').toUpperCase();
  const weight = modeInfo?.forecast_weight ?? (currentMode === 'MTS' ? 1 : 0);
  const canOperate = Boolean(scope && ctx && selectedItem);

  const handleSwitch = async (target: 'MTS' | 'MTO') => {
    if (!scope || !ctx || !selectedItem || currentMode === target) return;
    setBusy(true);
    try {
      const res = await apiPost<{ version?: { version_no?: number | string } }>('/v2/planning/mode-switch', {
        tenant_id: scope.tenantId,
        factory_code: scope.factoryCode,
        item_code: selectedItem,
        plan_mode: target,
        change_summary: `${selectedItem} 计划模式一键切换 ${currentMode}→${target}`,
      });
      pushToast('ok', `${selectedItem} 已切换为 ${target}（控制面版本 v${res?.version?.version_no ?? '-'}）`);
      reload();
    } catch (err) {
      if (isAbortError(err)) return;
      pushToast('err', err instanceof Error ? err.message : '计划模式切换失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="v2p-action-group" data-testid={`${testPrefix}-mode-controls`}>
      <label className="v2p-action-group">
        <span className="v2p-action-label">SKU</span>
        <select
          className="v2p-select"
          value={selectedItem}
          onChange={(e) => setSelectedItem(e.target.value)}
          disabled={!items.length}
          data-testid={`${testPrefix}-sku-select`}
          aria-label="选择计划 SKU"
        >
          {!items.length ? <option value="">暂无 SKU</option> : null}
          {items.map((it) => <option key={it.item_code} value={it.item_code}>{it.item_code} · {it.item_name}</option>)}
        </select>
      </label>
      <div className="v2p-mode-group" role="group" aria-label="MTS/MTO 计划模式快切">
        <button type="button" className={`v2p-mini-btn${currentMode === 'MTS' ? ' active' : ''}`} disabled={!canOperate || busy} onClick={() => void handleSwitch('MTS')} data-testid={`${testPrefix}-mode-MTS`}>MTS 备货</button>
        <button type="button" className={`v2p-mini-btn${currentMode === 'MTO' ? ' active' : ''}`} disabled={!canOperate || busy} onClick={() => void handleSwitch('MTO')} data-testid={`${testPrefix}-mode-MTO`}>MTO 按单</button>
      </div>
      <span className="v2p-mode-state" data-testid={`${testPrefix}-mode-state`}>
        {selectedInfo ? `${selectedItem} · ${currentMode} · 预测权重 ${fmtNum(weight, 1)}` : '暂无 SKU'}
      </span>
    </div>
  );
}
