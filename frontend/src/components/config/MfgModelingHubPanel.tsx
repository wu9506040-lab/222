import React, { useCallback, useEffect, useState } from 'react';
import { apiGet } from '../../api/client';
import {
  M1FamiliesTab,
  M2SfgTab,
  M5ChangeoverCipTab,
  M6OeeTab,
  M7FefoDisposalTab,
} from './MfgModelingCoreTabs';
import { M13CustomerPoTab, M14BomTraceTab } from './MfgModelingOrderTraceTabs';
import type {
  BatchGenealogyRow,
  BomVersionGroup,
  ChangeoverCipRule,
  CustomerBatchLockRow,
  CustomerRow,
  DisposalOrderRow,
  LineOeeItem,
  NearExpiryBatchRow,
  PoHeaderRow,
  ProductFamilyGroup,
  RepackTransferRecord,
  SfgInventoryRow,
  SfgWorkOrderRow,
  ValidVGroupRow,
} from './mfgModelingTypes';

type SubTab = 'm1' | 'm2' | 'm5' | 'm6' | 'm7' | 'm13' | 'm14';

const SUB_TABS: Array<{ key: SubTab; label: string }> = [
  { key: 'm1', label: 'M1 产品族与同源' },
  { key: 'm2', label: 'M2 半成品与前道' },
  { key: 'm5', label: 'M5 换线/过敏原/CIP' },
  { key: 'm6', label: 'M6 OEE三率产能' },
  { key: 'm7', label: 'M7 FEFO与临期处置' },
  { key: 'm13', label: 'M13 客户多行PO' },
  { key: 'm14', label: 'M14 BOM版本与谱系' },
];

export const MfgModelingHubPanel: React.FC = () => {
  const [sub, setSub] = useState<SubTab>('m1');
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState('');

  const [m1Data, setM1Data] = useState<{ families: ProductFamilyGroup[]; repack_transfers: RepackTransferRecord[] }>({ families: [], repack_transfers: [] });
  const [m2Data, setM2Data] = useState<{ sfg_inventory: SfgInventoryRow[]; upstream_work_orders: SfgWorkOrderRow[]; valid_v_groups: ValidVGroupRow[]; filtered_fake_v_groups: number }>({ sfg_inventory: [], upstream_work_orders: [], valid_v_groups: [], filtered_fake_v_groups: 0 });
  const [m5Data, setM5Data] = useState<{ rules: ChangeoverCipRule[]; allergen_sequence: Array<{ tag: string; rank: number }> }>({ rules: [], allergen_sequence: [] });
  const [m6Data, setM6Data] = useState<{ denominator_formula: string; avg_oee_pct: number; lines: LineOeeItem[] }>({ denominator_formula: '', avg_oee_pct: 0, lines: [] });
  const [m7Data, setM7Data] = useState<{ ka_min_accept_pct: number; fefo_blocked_total_qty: number; near_expiry_batches: NearExpiryBatchRow[]; disposal_orders: DisposalOrderRow[] }>({ ka_min_accept_pct: 66.7, fefo_blocked_total_qty: 0, near_expiry_batches: [], disposal_orders: [] });
  const [m13Data, setM13Data] = useState<{ customers: CustomerRow[]; purchase_orders: PoHeaderRow[] }>({ customers: [], purchase_orders: [] });
  const [m14Data, setM14Data] = useState<{
    bom_versions: BomVersionGroup[];
    work_order_version_bindings: Array<{ mo_id: string; sku_id: string; line_code: string; plan_qty: number; due_date: string; is_frozen: number; bom_version_locked: string }>;
    batch_genealogy: BatchGenealogyRow[];
    customer_batch_locks: CustomerBatchLockRow[];
  }>({ bom_versions: [], work_order_version_bindings: [], batch_genealogy: [], customer_batch_locks: [] });

  const loadTab = useCallback(async (target: SubTab, traceQ = '') => {
    setLoading(true);
    try {
      if (target === 'm1') {
        setM1Data(await apiGet('/mfg-modeling/families'));
      } else if (target === 'm2') {
        setM2Data(await apiGet('/mfg-modeling/sfg'));
      } else if (target === 'm5') {
        setM5Data(await apiGet('/mfg-modeling/changeover-cip'));
      } else if (target === 'm6') {
        setM6Data(await apiGet('/mfg-modeling/oee'));
      } else if (target === 'm7') {
        setM7Data(await apiGet('/mfg-modeling/fefo-disposal'));
      } else if (target === 'm13') {
        setM13Data(await apiGet('/mfg-modeling/customers-po'));
      } else if (target === 'm14') {
        setM14Data(
          await apiGet(
            traceQ
              ? `/mfg-modeling/bom-trace?sku_id=SKU-1004&trace_query=${encodeURIComponent(traceQ)}`
              : '/mfg-modeling/bom-trace?sku_id=SKU-1004'
          )
        );
      }
    } catch (e) {
      setMsg(`加载核心建模数据失败：${String(e)}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTab(sub);
  }, [sub, loadTab]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }} data-w4a-hub="1">
      <div className="settings-subtabs" style={{ flexWrap: 'wrap' }}>
        {SUB_TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            data-w4a-tab={t.key}
            className={`settings-subtab ${sub === t.key ? 'active' : ''}`}
            onClick={() => {
              setMsg('');
              setSub(t.key);
            }}
          >
            {t.label}
          </button>
        ))}
      </div>

      {msg && (
        <div
          data-w4a-toast="1"
          style={{
            padding: '8px 12px',
            borderRadius: 6,
            background: msg.includes('失败') || msg.includes('拦截') ? '#fef2f2' : '#ecfdf5',
            border: `1px solid ${msg.includes('失败') || msg.includes('拦截') ? '#fca5a5' : '#6ee7b7'}`,
            color: msg.includes('失败') || msg.includes('拦截') ? '#991b1b' : '#065f46',
            fontSize: 12,
          }}
        >
          {msg}
        </div>
      )}

      {loading && <div style={{ fontSize: 12, color: '#64748b', padding: 8 }}>正在加载核心制造建模账套数据…</div>}

      {!loading && sub === 'm1' && (
        <M1FamiliesTab families={m1Data.families} repacks={m1Data.repack_transfers} onMsg={setMsg} onReload={() => loadTab('m1')} />
      )}
      {!loading && sub === 'm2' && (
        <M2SfgTab
          inventory={m2Data.sfg_inventory}
          orders={m2Data.upstream_work_orders}
          vGroups={m2Data.valid_v_groups}
          filteredFake={m2Data.filtered_fake_v_groups}
          onMsg={setMsg}
          onReload={() => loadTab('m2')}
        />
      )}
      {!loading && sub === 'm5' && (
        <M5ChangeoverCipTab rules={m5Data.rules} allergens={m5Data.allergen_sequence} onMsg={setMsg} onReload={() => loadTab('m5')} />
      )}
      {!loading && sub === 'm6' && (
        <M6OeeTab lines={m6Data.lines} formula={m6Data.denominator_formula} avgOeePct={m6Data.avg_oee_pct} onMsg={setMsg} onReload={() => loadTab('m6')} />
      )}
      {!loading && sub === 'm7' && (
        <M7FefoDisposalTab
          kaMinPct={m7Data.ka_min_accept_pct}
          blockedTotal={m7Data.fefo_blocked_total_qty}
          batches={m7Data.near_expiry_batches}
          disposals={m7Data.disposal_orders}
          onMsg={setMsg}
          onReload={() => loadTab('m7')}
        />
      )}
      {!loading && sub === 'm13' && (
        <M13CustomerPoTab customers={m13Data.customers} purchaseOrders={m13Data.purchase_orders} onMsg={setMsg} onReload={() => loadTab('m13')} />
      )}
      {!loading && sub === 'm14' && (
        <M14BomTraceTab
          bomVersions={m14Data.bom_versions}
          moBindings={m14Data.work_order_version_bindings}
          genealogy={m14Data.batch_genealogy}
          batchLocks={m14Data.customer_batch_locks}
          onMsg={setMsg}
          onReload={() => loadTab('m14')}
          onSearchTrace={(q) => loadTab('m14', q)}
        />
      )}
    </div>
  );
};
