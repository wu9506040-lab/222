import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { apiGet } from '../../api/client';
import {
  M1FamiliesTab,
  M2SfgTab,
  M5ChangeoverCipTab,
  M6OeeTab,
  M7FefoDisposalTab,
} from './MfgModelingCoreTabs';
import { M13CustomerPoTab, M14BomTraceTab } from './MfgModelingOrderTraceTabs';
import {
  M3DealerChannelTab,
  M4PromoLifecycleTab,
  M11SuppliersTab,
  M16TransfersTab,
  M17SubcontractTab,
} from './SupplyChainChannelTabs';
import {
  M8ToolingMoldsTab,
  M9LaborSkillsTab,
  M10UtilitiesTab,
  M15CoproductReworkTab,
} from './PlantResourcesTabs';
import {
  M18QualityMrbTab,
  M19CostVarianceTab,
  M22NpiEolTab,
  M23LogisticsLoadsTab,
  M24EquipmentPmTab,
  M25EsgCarbonTab,
} from './EnterpriseExtTabs';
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
import type {
  CoproductReworkRow,
  DealerChannelRow,
  InterPlantTransferRow,
  LaborSkillRow,
  PromoCampaignRow,
  SubcontractOrderRow,
  SupplierTierRow,
  ToolingMoldRow,
  UtilityConstraintRow,
} from './supplyChainExtTypes';
import type {
  CostVarianceRow,
  EquipmentPmRow,
  EsgCarbonRow,
  LogisticsLoadRow,
  NpiEolRow,
  QualityMrbRow,
} from './enterpriseExtTypes';

type SubTab =
  | 'm1' | 'm2' | 'm5' | 'm6' | 'm7' | 'm13' | 'm14'
  | 'm3' | 'm4' | 'm8' | 'm9' | 'm10' | 'm11' | 'm15' | 'm16' | 'm17'
  | 'm18' | 'm19' | 'm22' | 'm23' | 'm24' | 'm25';

type HubGroup = 'wave4a' | 'wave4b' | 'wave4c';

const WAVE4A_TABS: Array<{ key: SubTab; label: string }> = [
  { key: 'm1', label: 'M1 产品族与同源' },
  { key: 'm2', label: 'M2 半成品与前道' },
  { key: 'm5', label: 'M5 换线/过敏原/CIP' },
  { key: 'm6', label: 'M6 OEE三率产能' },
  { key: 'm7', label: 'M7 FEFO与临期处置' },
  { key: 'm13', label: 'M13 客户多行PO' },
  { key: 'm14', label: 'M14 BOM版本与谱系' },
];

const WAVE4B_TABS: Array<{ key: SubTab; label: string }> = [
  { key: 'm3', label: 'M3 经销商压货预警' },
  { key: 'm4', label: 'M4 促销全生命周期' },
  { key: 'm8', label: 'M8 模具寿命保养' },
  { key: 'm9', label: 'M9 人力技能认证' },
  { key: 'm10', label: 'M10 能源峰谷/蒸汽' },
  { key: 'm11', label: 'M11 供应商阶梯价' },
  { key: 'm15', label: 'M15 联副产品返工' },
  { key: 'm16', label: 'M16 多厂调拨在途' },
  { key: 'm17', label: 'M17 委外OEM代工' },
];

const WAVE4C_TABS: Array<{ key: SubTab; label: string }> = [
  { key: 'm18', label: 'M18 质量MRB与8D' },
  { key: 'm19', label: 'M19 成本差异与毛利' },
  { key: 'm22', label: 'M22 NPI爬坡与EOL' },
  { key: 'm23', label: 'M23 物流配载温区' },
  { key: 'm24', label: 'M24 设备PM与备件' },
  { key: 'm25', label: 'M25 ESG碳排证照' },
];

const ALL_HUB_TABS: Array<{ key: SubTab; label: string; group: HubGroup }> = [
  ...WAVE4A_TABS.map((t) => ({ ...t, group: 'wave4a' as HubGroup })),
  ...WAVE4B_TABS.map((t) => ({ ...t, group: 'wave4b' as HubGroup })),
  ...WAVE4C_TABS.map((t) => ({ ...t, group: 'wave4c' as HubGroup })),
];

export const MfgModelingHubPanel: React.FC = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialSub = (searchParams.get('sub') || '').toLowerCase() as SubTab;
  const initialMatch = ALL_HUB_TABS.find((t) => t.key === initialSub);
  const [group, setGroup] = useState<HubGroup>(initialMatch ? initialMatch.group : 'wave4a');
  const [sub, setSub] = useState<SubTab>(initialMatch ? initialMatch.key : 'm1');
  const [hubQuery, setHubQuery] = useState('');

  useEffect(() => {
    const paramSub = (searchParams.get('sub') || '').toLowerCase() as SubTab;
    const hit = ALL_HUB_TABS.find((t) => t.key === paramSub);
    if (hit && hit.key !== sub) {
      setGroup(hit.group);
      setSub(hit.key);
    }
  }, [searchParams, sub]);

  const selectSubTab = useCallback((nextSub: SubTab, nextGroup?: HubGroup) => {
    const hit = ALL_HUB_TABS.find((t) => t.key === nextSub);
    setGroup(nextGroup || (hit ? hit.group : 'wave4a'));
    setSub(nextSub);
    const nextParams = new URLSearchParams(searchParams);
    nextParams.set('tab', 'modeling');
    nextParams.set('sub', nextSub);
    setSearchParams(nextParams, { replace: true });
  }, [searchParams, setSearchParams]);

  const quickMatches = useMemo(() => {
    const kw = hubQuery.trim().toLowerCase();
    if (!kw) return [];
    return ALL_HUB_TABS.filter((t) => `${t.key} ${t.label}`.toLowerCase().includes(kw));
  }, [hubQuery]);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState('');

  // Wave 4A state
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

  // Wave 4B state
  const [m3Data, setM3Data] = useState<{ rows: DealerChannelRow[]; summary: { red_alert_count: number; total_channel_inventory_qty: number } }>({ rows: [], summary: { red_alert_count: 0, total_channel_inventory_qty: 0 } });
  const [m4Data, setM4Data] = useState<{ campaigns: PromoCampaignRow[]; summary: { total_incremental_uplift_qty: number; total_gift_planned_qty: number } }>({ campaigns: [], summary: { total_incremental_uplift_qty: 0, total_gift_planned_qty: 0 } });
  const [m8Data, setM8Data] = useState<{ molds: ToolingMoldRow[]; summary: { maintenance_alert_count: number } }>({ molds: [], summary: { maintenance_alert_count: 0 } });
  const [m9Data, setM9Data] = useState<{ skills: LaborSkillRow[]; summary: { gap_role_count: number } }>({ skills: [], summary: { gap_role_count: 0 } });
  const [m10Data, setM10Data] = useState<{ utilities: UtilityConstraintRow[]; summary: { tight_alert_count: number } }>({ utilities: [], summary: { tight_alert_count: 0 } });
  const [m11Data, setM11Data] = useState<{ suppliers: SupplierTierRow[] }>({ suppliers: [] });
  const [m15Data, setM15Data] = useState<{ rules: CoproductReworkRow[] }>({ rules: [] });
  const [m16Data, setM16Data] = useState<{ transfers: InterPlantTransferRow[]; summary: { in_transit_total_qty: number } }>({ transfers: [], summary: { in_transit_total_qty: 0 } });
  const [m17Data, setM17Data] = useState<{ orders: SubcontractOrderRow[]; summary: { total_plan_qty: number; total_fee_yuan: number } }>({ orders: [], summary: { total_plan_qty: 0, total_fee_yuan: 0 } });

  // Wave 4C state
  const [m18Data, setM18Data] = useState<{ records: QualityMrbRow[]; summary: { pending_hold_count: number; qa_hold_total_qty: number } }>({ records: [], summary: { pending_hold_count: 0, qa_hold_total_qty: 0 } });
  const [m19Data, setM19Data] = useState<{ rows: CostVarianceRow[]; summary: { monthly_cost_variance_yuan: number; low_margin_alert_count: number } }>({ rows: [], summary: { monthly_cost_variance_yuan: 0, low_margin_alert_count: 0 } });
  const [m22Data, setM22Data] = useState<{ items: NpiEolRow[]; summary: { npi_count: number; eol_obsolete_risk_yuan: number } }>({ items: [], summary: { npi_count: 0, eol_obsolete_risk_yuan: 0 } });
  const [m23Data, setM23Data] = useState<{ loads: LogisticsLoadRow[]; summary: { low_fill_alert_count: number } }>({ loads: [], summary: { low_fill_alert_count: 0 } });
  const [m24Data, setM24Data] = useState<{ equipments: EquipmentPmRow[]; summary: { spare_shortage_count: number } }>({ equipments: [], summary: { spare_shortage_count: 0 } });
  const [m25Data, setM25Data] = useState<{ records: EsgCarbonRow[]; summary: { total_tco2e: number; over_target_factory_count: number; avg_green_power_pct: number } }>({ records: [], summary: { total_tco2e: 0, over_target_factory_count: 0, avg_green_power_pct: 0 } });

  const loadTab = useCallback(async (target: SubTab, traceQ = '') => {
    setLoading(true);
    try {
      if (target === 'm1') setM1Data(await apiGet('/mfg-modeling/families'));
      else if (target === 'm2') setM2Data(await apiGet('/mfg-modeling/sfg'));
      else if (target === 'm5') setM5Data(await apiGet('/mfg-modeling/changeover-cip'));
      else if (target === 'm6') setM6Data(await apiGet('/mfg-modeling/oee'));
      else if (target === 'm7') setM7Data(await apiGet('/mfg-modeling/fefo-disposal'));
      else if (target === 'm13') setM13Data(await apiGet('/mfg-modeling/customers-po'));
      else if (target === 'm14') {
        setM14Data(
          await apiGet(
            traceQ
              ? `/mfg-modeling/bom-trace?sku_id=SKU-1004&trace_query=${encodeURIComponent(traceQ)}`
              : '/mfg-modeling/bom-trace?sku_id=SKU-1004'
          )
        );
      } else if (target === 'm3') setM3Data(await apiGet('/supply-chain-ext/dealer-channel'));
      else if (target === 'm4') setM4Data(await apiGet('/supply-chain-ext/promo-lifecycle'));
      else if (target === 'm8') setM8Data(await apiGet('/supply-chain-ext/molds'));
      else if (target === 'm9') setM9Data(await apiGet('/supply-chain-ext/labor-skills'));
      else if (target === 'm10') setM10Data(await apiGet('/supply-chain-ext/utilities'));
      else if (target === 'm11') setM11Data(await apiGet('/supply-chain-ext/suppliers'));
      else if (target === 'm15') setM15Data(await apiGet('/supply-chain-ext/coproduct-rework'));
      else if (target === 'm16') setM16Data(await apiGet('/supply-chain-ext/transfers'));
      else if (target === 'm17') setM17Data(await apiGet('/supply-chain-ext/subcontract'));
      else if (target === 'm18') setM18Data(await apiGet('/enterprise-ext/quality-mrb'));
      else if (target === 'm19') setM19Data(await apiGet('/enterprise-ext/cost-variance'));
      else if (target === 'm22') setM22Data(await apiGet('/enterprise-ext/npi-eol'));
      else if (target === 'm23') setM23Data(await apiGet('/enterprise-ext/logistics-loads'));
      else if (target === 'm24') setM24Data(await apiGet('/enterprise-ext/equipment-pm'));
      else if (target === 'm25') setM25Data(await apiGet('/enterprise-ext/esg-carbon'));
    } catch (e) {
      setMsg(`加载建模数据失败：${String(e)}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTab(sub);
  }, [sub, loadTab]);

  const reloadCurrent = useCallback(async () => {
    await loadTab(sub);
  }, [loadTab, sub]);

  const switchGroup = (next: HubGroup) => {
    if (next === 'wave4a') selectSubTab('m1', 'wave4a');
    else if (next === 'wave4b') selectSubTab('m3', 'wave4b');
    else selectSubTab('m18', 'wave4c');
  };

  const activeTabs = group === 'wave4a' ? WAVE4A_TABS : group === 'wave4b' ? WAVE4B_TABS : WAVE4C_TABS;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <div>
          <h3 style={{ margin: 0, fontSize: 16 }}>制造、供应链与经营合规建模中心（M1–M25）</h3>
          <div style={{ fontSize: 12, color: '#64748b', marginTop: 2 }}>
            覆盖核心制造建模（M1–M14）、供应链与资源扩展（M3–M17）及质量/成本/生命周期/物流/设备PM/ESG（M18–M25）。
          </div>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button
            className={group === 'wave4a' ? 'btn-primary btn-xs' : 'btn-ghost btn-xs'}
            onClick={() => switchGroup('wave4a')}
          >
            核心制造建模 (M1/M2/M5/M6/M7/M13/M14)
          </button>
          <button
            className={group === 'wave4b' ? 'btn-primary btn-xs' : 'btn-ghost btn-xs'}
            onClick={() => switchGroup('wave4b')}
          >
            供应链与资源扩展 (M3/M4/M8–M11/M15–M17)
          </button>
          <button
            className={group === 'wave4c' ? 'btn-primary btn-xs' : 'btn-ghost btn-xs'}
            onClick={() => switchGroup('wave4c')}
          >
            经营与合规扩展 (M18/M19/M22–M25)
          </button>
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, borderBottom: '1px solid #e2e8f0', paddingBottom: 8 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
          {activeTabs.map((t) => (
            <button
              key={t.key}
              className={sub === t.key ? 'btn-primary btn-xs' : 'btn-ghost btn-xs'}
              onClick={() => selectSubTab(t.key, group)}
            >
              {t.label}
            </button>
          ))}
        </div>
        <div style={{ position: 'relative', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <input
            type="search"
            data-testid="mfg-hub-search"
            value={hubQuery}
            onChange={(e) => setHubQuery(e.target.value)}
            placeholder="快速直达 M1–M25（如 M18 / 模具 / 碳排）…"
            aria-label="搜索 M1 到 M25 建模模块"
            style={{ width: 220, height: 28, padding: '0 10px', fontSize: 12, borderRadius: 7, border: '1px solid #cbd5e1', background: '#fff' }}
          />
          {quickMatches.length > 0 && (
            <div style={{ position: 'absolute', top: 'calc(100% + 4px)', right: 0, zIndex: 40, minWidth: 240, maxHeight: 240, overflowY: 'auto', background: '#fff', border: '1px solid #cbd5e1', borderRadius: 8, boxShadow: '0 10px 24px rgba(15,23,42,0.14)', padding: 4 }}>
              {quickMatches.map((m) => (
                <button
                  key={m.key}
                  type="button"
                  onClick={() => { selectSubTab(m.key, m.group); setHubQuery(''); }}
                  style={{ display: 'flex', width: '100%', justifyContent: 'space-between', alignItems: 'center', padding: '6px 8px', border: 'none', background: m.key === sub ? '#eff6ff' : 'transparent', borderRadius: 6, cursor: 'pointer', fontSize: 12, textAlign: 'left', color: '#0f172a' }}
                >
                  <span>{m.label}</span>
                  <span style={{ fontSize: 10.5, color: '#64748b' }}>{m.key.toUpperCase()}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      {msg && (
        <div style={{ padding: '7px 12px', borderRadius: 6, background: '#ecfdf5', border: '1px solid #a7f3d0', color: '#065f46', fontSize: 12, display: 'flex', justifyContent: 'space-between' }}>
          <span>{msg}</span>
          <button onClick={() => setMsg('')} style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: '#065f46' }}>✕</button>
        </div>
      )}

      {loading && <div style={{ fontSize: 12, color: '#64748b' }}>正在加载建模数据...</div>}

      {sub === 'm1' && <M1FamiliesTab families={m1Data.families} repacks={m1Data.repack_transfers} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm2' && <M2SfgTab inventory={m2Data.sfg_inventory} orders={m2Data.upstream_work_orders} vGroups={m2Data.valid_v_groups} filteredFake={m2Data.filtered_fake_v_groups} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm5' && <M5ChangeoverCipTab rules={m5Data.rules} allergens={m5Data.allergen_sequence} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm6' && <M6OeeTab formula={m6Data.denominator_formula} avgOeePct={m6Data.avg_oee_pct} lines={m6Data.lines} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm7' && <M7FefoDisposalTab kaMinPct={m7Data.ka_min_accept_pct} blockedTotal={m7Data.fefo_blocked_total_qty} batches={m7Data.near_expiry_batches} disposals={m7Data.disposal_orders} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm13' && <M13CustomerPoTab customers={m13Data.customers} purchaseOrders={m13Data.purchase_orders} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm14' && <M14BomTraceTab bomVersions={m14Data.bom_versions} moBindings={m14Data.work_order_version_bindings} genealogy={m14Data.batch_genealogy} batchLocks={m14Data.customer_batch_locks} onSearchTrace={(q: string) => loadTab('m14', q)} onMsg={setMsg} onReload={reloadCurrent} />}

      {sub === 'm3' && <M3DealerChannelTab rows={m3Data.rows} redCount={m3Data.summary.red_alert_count} totalInv={m3Data.summary.total_channel_inventory_qty} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm4' && <M4PromoLifecycleTab campaigns={m4Data.campaigns} totalUplift={m4Data.summary.total_incremental_uplift_qty} totalGift={m4Data.summary.total_gift_planned_qty} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm8' && <M8ToolingMoldsTab molds={m8Data.molds} alertCount={m8Data.summary.maintenance_alert_count} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm9' && <M9LaborSkillsTab skills={m9Data.skills} gapCount={m9Data.summary.gap_role_count} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm10' && <M10UtilitiesTab utilities={m10Data.utilities} tightCount={m10Data.summary.tight_alert_count} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm11' && <M11SuppliersTab suppliers={m11Data.suppliers} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm15' && <M15CoproductReworkTab rules={m15Data.rules} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm16' && <M16TransfersTab transfers={m16Data.transfers} inTransitTotal={m16Data.summary.in_transit_total_qty} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm17' && <M17SubcontractTab orders={m17Data.orders} totalPlan={m17Data.summary.total_plan_qty} totalFee={m17Data.summary.total_fee_yuan} onMsg={setMsg} onReload={reloadCurrent} />}

      {sub === 'm18' && <M18QualityMrbTab records={m18Data.records} pendingCount={m18Data.summary.pending_hold_count} holdTotal={m18Data.summary.qa_hold_total_qty} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm19' && <M19CostVarianceTab rows={m19Data.rows} monthlyVar={m19Data.summary.monthly_cost_variance_yuan} lowMarginCount={m19Data.summary.low_margin_alert_count} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm22' && <M22NpiEolTab items={m22Data.items} npiCount={m22Data.summary.npi_count} eolRiskYuan={m22Data.summary.eol_obsolete_risk_yuan} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm23' && <M23LogisticsLoadsTab loads={m23Data.loads} lowFillCount={m23Data.summary.low_fill_alert_count} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm24' && <M24EquipmentPmTab equipments={m24Data.equipments} shortageCount={m24Data.summary.spare_shortage_count} onMsg={setMsg} onReload={reloadCurrent} />}
      {sub === 'm25' && <M25EsgCarbonTab records={m25Data.records} totalCo2={m25Data.summary.total_tco2e} overTargetCount={m25Data.summary.over_target_factory_count} avgGreenPct={m25Data.summary.avg_green_power_pct} onMsg={setMsg} onReload={reloadCurrent} />}
    </div>
  );
};
