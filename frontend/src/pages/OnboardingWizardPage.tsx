import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet, apiPost, getActiveTenant, isAbortError } from '../api/client';
import { useAppContext, useAsOfDate } from '../store/AppContext';

interface PackOption {
  pack_id: string;
  label: string;
  short_label: string;
  description: string;
}

interface WizardState {
  enterprise_name: string;
  industry_pack_id: string;
  as_of_date: string;
  autonomy_mode: string;
  readiness_score: number;
  available_packs: PackOption[];
  progress: { current_step?: number; completed_steps?: number[]; answers?: Record<string, string | number> };
}

interface HealthCheckItem {
  key: string;
  label: string;
  ok: boolean;
  count: number;
  blocking: boolean;
  jump_step: number;
  fix_hint: string;
}

interface HealthCheckResp {
  ready: boolean;
  score: number;
  blocker_count: number;
  checks: HealthCheckItem[];
}

interface UnitSuggestion {
  sku_id: string;
  unit_name: string;
  factor_to_base: number;
  pack_factor: number;
  notes: string;
}

interface AnalyzeResp {
  recommended_pack_id: string;
  recommended_base_uom: string;
  rationale: string;
  header_mapping: Record<string, string>;
  suggested_unit_conversions: UnitSuggestion[];
  rule_notes: string[];
}

const PACK_DEFAULT_UOM: Record<string, string> = { fmcg_food: '箱', packaging_print: '张', discrete_mfg: '件', electronics_smt: '片', process_chem: '吨', chemical_process: '吨', apparel_textile: '件', pharma_gmp: '盒' };
const STEP_TITLES = [
  '1. 企业档案与 AI 识别',
  '2. 组织架构',
  '3. 主数据与单位换算',
  '4. 期初与历史销量',
  '5. 行业参数与策略',
  '6. 健康检查与启用',
];

export default function OnboardingWizardPage() {
  const navigate = useNavigate();
  const { pushToast, refreshAll, platformCaps } = useAppContext();
  const [step, setStep] = useState(1);
  const [busy, setBusy] = useState(false);

  const [enterpriseName, setEnterpriseName] = useState('');
  const defaultAsOf = useAsOfDate();
  const [asOfDate, setAsOfDate] = useState(defaultAsOf);
  const [packId, setPackId] = useState(() => platformCaps?.active_pack_id || 'discrete_mfg');
  const [baseUom, setBaseUom] = useState(() => platformCaps?.uom?.base_uom || '件');
  const [cipMinutes, setCipMinutes] = useState(0);
  const [otCapH, setOtCapH] = useState(2);
  const [autonomyMode, setAutonomyMode] = useState('exception_auto');
  const [packs, setPacks] = useState<PackOption[]>([]);

  const [policyText, setPolicyText] = useState('');
  const [sampleHeaders, setSampleHeaders] = useState('');
  const [analysis, setAnalysis] = useState<AnalyzeResp | null>(null);

  const [factoryCode, setFactoryCode] = useState('');
  const [factoryName, setFactoryName] = useState('');
  const [whCode, setWhCode] = useState('');
  const [whName, setWhName] = useState('');
  const [lineCode, setLineCode] = useState('');
  const [lineName, setLineName] = useState('');

  const [skuId, setSkuId] = useState('');
  const [skuName, setSkuName] = useState('');
  const [skuUnit, setSkuUnit] = useState('件');
  const [shelfLifeDays, setShelfLifeDays] = useState('');

  const [health, setHealth] = useState<HealthCheckResp | null>(null);

  const loadState = async (signal?: AbortSignal) => {
    try {
      const [st, hc] = await Promise.all([
        apiGet<WizardState>('/onboarding/state', undefined, { signal }),
        apiGet<HealthCheckResp>('/onboarding/health-check', undefined, { signal }),
      ]);
      if (signal?.aborted) return;
      if (st.enterprise_name && st.enterprise_name !== '东莞鼎峰食品有限公司') setEnterpriseName(st.enterprise_name);
      if (st.as_of_date) setAsOfDate(st.as_of_date);
      if (st.industry_pack_id) { setPackId(st.industry_pack_id); const u = PACK_DEFAULT_UOM[st.industry_pack_id]; if (u) { setBaseUom(u); setSkuUnit(u); } }
      if (st.autonomy_mode) setAutonomyMode(st.autonomy_mode);
      if (st.available_packs) setPacks(st.available_packs);
      if (st.progress?.current_step && st.progress.current_step >= 1 && st.progress.current_step <= 6) {
        setStep(st.progress.current_step);
      }
      setHealth(hc);
    } catch (e) {
      if (!signal?.aborted && !isAbortError(e)) pushToast('warn', '加载开账向导状态失败');
    }
  };

  useEffect(() => { const ac = new AbortController(); void loadState(ac.signal); return () => ac.abort(); }, []);

  const handleAnalyze = async () => {
    setBusy(true);
    try {
      const headers = sampleHeaders
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await apiPost<AnalyzeResp>('/onboarding/analyze-materials', {
        policy_text: policyText,
        sample_headers: headers,
        sample_rows: [],
      });
      setAnalysis(res);
      setPackId(res.recommended_pack_id);
      setBaseUom(res.recommended_base_uom);
      pushToast('ok', 'AI 已完成资料识别并推荐行业包');
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '识别失败');
    } finally {
      setBusy(false);
    }
  };

  const handleAddOrg = async () => {
    setBusy(true);
    try {
      if (factoryCode && factoryName) {
        await apiPost('/master-data/factories', { factory_code: factoryCode, factory_name: factoryName });
      }
      if (whCode && whName) {
        await apiPost('/master-data/warehouses', { warehouse_code: whCode, warehouse_name: whName, role: 'CDC', capacity_cases: 20000 });
      }
      if (lineCode && lineName && factoryCode) {
        await apiPost('/master-data/production-lines', { line_code: lineCode, line_name: lineName, factory_code: factoryCode, net_rate: 120, hours_per_day: 12 });
      }
      pushToast('ok', '组织架构已保存');
      await loadState();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };

  const handleAddSku = async () => {
    if (!skuId || !skuName || !factoryCode) {
      pushToast('warn', '请填写 SKU 编码、名称及所属工厂');
      return;
    }
    setBusy(true);
    try {
      await apiPost('/master-data/skus', {
        sku_id: skuId,
        sku_name: skuName,
        factory_code: factoryCode,
        main_line: lineCode,
        unit: skuUnit,
        shelf_life_days: shelfLifeDays.trim() === '' ? null : Number(shelfLifeDays),
      });
      pushToast('ok', 'SKU 已保存');
      setSkuId('');
      setSkuName('');
      await loadState();
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存 SKU 失败');
    } finally {
      setBusy(false);
    }
  };

  const handleApplyConfig = async (runPlan: boolean) => {
    setBusy(true);
    try {
      const res = await apiPost<{ health_check?: HealthCheckResp }>('/onboarding/apply-answers', {
        enterprise_name: enterpriseName,
        as_of_date: asOfDate,
        industry_pack_id: packId,
        base_uom: baseUom,
        cip_minutes: cipMinutes,
        daily_ot_cap_h: otCapH,
        autonomy_mode: autonomyMode,
        run_initial_plan: runPlan,
        current_step: step,
      });
      if (res.health_check) setHealth(res.health_check);
      refreshAll();
      pushToast('ok', runPlan ? '已启用并触发首版计划' : '开账配置已保存');
      if (runPlan) navigate('/');
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };

  const handleInstallDemo = async () => {
    setBusy(true);
    try {
      await apiPost('/demo-pack/install', {});
      refreshAll();
      pushToast('ok', '官方演示账套已安装');
      navigate('/');
    } catch (e) {
      pushToast('err', e instanceof Error ? e.message : '安装演示账套失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ padding: 20, maxWidth: 1120, margin: '0 auto' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 20 }}>新企业 6 步 AI 融合开账向导</h2>
          <p className="sub-text" style={{ margin: '4px 0 0' }}>
            当前账套：<code>{getActiveTenant()}</code> · 空账套零预设业务数据 · 默认加班上限 {otCapH}h/日 · 换型 {cipMinutes} 分钟（每步自动持久化）
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="btn" disabled={busy} onClick={handleInstallDemo}>
            一键体验官方演示账套
          </button>
          <button type="button" className="btn" onClick={() => navigate('/')}>
            返回经营总览
          </button>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(6, 1fr)', gap: 8, marginBottom: 16 }}>
        {STEP_TITLES.map((title, idx) => {
          const n = idx + 1;
          const active = step === n;
          return (
            <button
              key={title}
              type="button"
              className={active ? 'btn btn-primary' : 'btn'}
              style={{ fontSize: 12, padding: '8px 6px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
              onClick={() => setStep(n)}
            >
              {n < step ? `✓ ${title}` : title}
            </button>
          );
        })}
      </div>

      <div className="card" style={{ padding: 20 }}>
        {step === 1 && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 180px 180px 120px', gap: 10 }}>
              <label style={{ fontSize: 12, color: '#475569' }}>企业名称<input className="input" style={{ width: '100%', marginTop: 3 }} placeholder="如：宏源精密五金" value={enterpriseName} onChange={(e) => setEnterpriseName(e.target.value)} /></label>
              <label style={{ fontSize: 12, color: '#475569' }}>计划基准日<input className="input" style={{ width: '100%', marginTop: 3 }} type="date" value={asOfDate} onChange={(e) => setAsOfDate(e.target.value)} /></label>
              <label style={{ fontSize: 12, color: '#475569' }}>行业模板<select className="input" style={{ width: '100%', marginTop: 3 }} value={packId} onChange={(e) => { const p = e.target.value; setPackId(p); const u = PACK_DEFAULT_UOM[p]; if (u) { setBaseUom(u); setSkuUnit(u); } }}>
                {packs.length > 0 ? packs.map((p) => (
                  <option key={p.pack_id} value={p.pack_id}>{p.short_label}</option>
                )) : (
                  <><option value="discrete_mfg">离散制造</option><option value="fmcg_food">食品快消</option><option value="process_chem">流程化工</option></>
                )}
              </select></label>
              <label style={{ fontSize: 12, color: '#475569' }}>基准单位<input className="input" style={{ width: '100%', marginTop: 3 }} placeholder="件 / 箱" value={baseUom} onChange={(e) => setBaseUom(e.target.value)} /></label>
            </div>
            <textarea
              className="input"
              rows={3}
              placeholder="粘贴企业制度/工艺说明（例如：冲压厂无保质期按件计量、禁止周末加班、换型调机30分钟）"
              value={policyText}
              onChange={(e) => setPolicyText(e.target.value)}
            />
            <input
              className="input"
              placeholder="粘贴 ERP 表头示例（逗号分隔，例如：存货编码, 品名规格, 核算单位, 发货工厂）"
              value={sampleHeaders}
              onChange={(e) => setSampleHeaders(e.target.value)}
            />
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={handleAnalyze}>
                AI 智能识别并推荐配置
              </button>
              <button type="button" className="btn" onClick={() => setStep(2)}>下一步：组织架构</button>
            </div>
            {analysis && (
              <div style={{ background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 8, padding: 12, fontSize: 13 }}>
                <div><strong>推荐行业包：</strong>{analysis.recommended_pack_id}（基准单位：{analysis.recommended_base_uom}）</div>
                <div><strong>理由：</strong>{analysis.rationale}</div>
                {analysis.rule_notes.length > 0 && <div><strong>提取规则：</strong>{analysis.rule_notes.join(' · ')}</div>}
              </div>
            )}
          </div>
        )}

        {step === 2 && (
          <div style={{ display: 'grid', gap: 10 }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
              <input className="input" placeholder="工厂编码（如 PLT-01）" value={factoryCode} onChange={(e) => setFactoryCode(e.target.value)} />
              <input className="input" placeholder="工厂名称" value={factoryName} onChange={(e) => setFactoryName(e.target.value)} />
              <input className="input" placeholder="仓库编码（如 WH-FG）" value={whCode} onChange={(e) => setWhCode(e.target.value)} />
              <input className="input" placeholder="仓库名称" value={whName} onChange={(e) => setWhName(e.target.value)} />
              <input className="input" placeholder="产线编码（如 LINE-01）" value={lineCode} onChange={(e) => setLineCode(e.target.value)} />
              <input className="input" placeholder="产线名称" value={lineName} onChange={(e) => setLineName(e.target.value)} />
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={handleAddOrg}>保存组织主数据</button>
              <button type="button" className="btn" onClick={() => setStep(3)}>下一步：主数据</button>
            </div>
          </div>
        )}

        {step === 3 && (
          <div style={{ display: 'grid', gap: 10 }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 100px 160px', gap: 10 }}>
              <input className="input" placeholder="SKU 编码" value={skuId} onChange={(e) => setSkuId(e.target.value)} />
              <input className="input" placeholder="SKU 名称" value={skuName} onChange={(e) => setSkuName(e.target.value)} />
              <input className="input" placeholder="单位" value={skuUnit} onChange={(e) => setSkuUnit(e.target.value)} />
              <input className="input" placeholder="保质期天(可空/9999)" value={shelfLifeDays} onChange={(e) => setShelfLifeDays(e.target.value)} />
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={handleAddSku}>录入 SKU</button>
              <button type="button" className="btn" onClick={() => navigate('/config')}>前往配置中心批量维护</button>
              <button type="button" className="btn" onClick={() => setStep(4)}>下一步：期初与销量</button>
            </div>
          </div>
        )}

        {step === 4 && (
          <div style={{ display: 'grid', gap: 10 }}>
            <p className="sub-text" style={{ margin: 0 }}>
              支持上传 Excel/CSV 历史销量与期初库存，或联系实施顾问通过标准企业数据包接口一键批量回灌。
            </p>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button type="button" className="btn" onClick={() => navigate('/review?tab=actuals')}>上传 CSV / 下载标准模板</button>
              <button type="button" className="btn" onClick={() => navigate('/config')}>打开数据导入工作台</button>
              <button type="button" className="btn btn-primary" onClick={() => setStep(5)}>下一步：行业参数与邀请账号</button>
            </div>
          </div>
        )}

        {step === 5 && (
          <div style={{ display: 'grid', gap: 10 }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
              <label style={{ fontSize: 13 }}>
                换型/CIP 时长（分钟）
                <input className="input" type="number" value={cipMinutes} onChange={(e) => setCipMinutes(Number(e.target.value))} />
              </label>
              <label style={{ fontSize: 13 }}>
                每日加班上限（小时）
                <input className="input" type="number" step="0.5" value={otCapH} onChange={(e) => setOtCapH(Number(e.target.value))} />
              </label>
              <label style={{ fontSize: 13 }}>
                自治策略模式
                <select className="input" value={autonomyMode} onChange={(e) => setAutonomyMode(e.target.value)}>
                  <option value="exception_auto">例外自治（推荐）</option>
                  <option value="strict_manual">严格人工确认</option>
                  <option value="high_auto">高度自治</option>
                </select>
              </label>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void handleApplyConfig(false)}>保存策略配置</button>
              <button type="button" className="btn" onClick={() => navigate('/workspace?tab=admin')}>邀请/创建岗位账号</button>
              <button type="button" className="btn" onClick={() => setStep(6)}>下一步：健康检查</button>
            </div>
          </div>
        )}

        {step === 6 && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div style={{ fontSize: 14 }}>
              <strong>上线就绪度：</strong>{health?.score ?? 0}% · 阻断项：{health?.blocker_count ?? 0} 项
            </div>
            <div style={{ display: 'grid', gap: 6 }}>
              {(health?.checks || []).map((chk) => (
                <div key={chk.key} style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', borderRadius: 6, background: chk.ok ? '#f0fdf4' : (chk.blocking ? '#fef2f2' : '#fffbeb'), fontSize: 13 }}>
                  <span>{chk.ok ? '✓' : (chk.blocking ? '✗' : '!')} {chk.label}（{chk.count}）</span>
                  {!chk.ok && (
                    <button type="button" className="btn" style={{ padding: '2px 8px', fontSize: 12 }} onClick={() => setStep(chk.jump_step)}>
                      {chk.fix_hint}
                    </button>
                  )}
                </div>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void handleApplyConfig(false)}>保存配置并刷新</button>
              <button type="button" className="btn" disabled={busy || !(health?.ready)} onClick={() => void handleApplyConfig(true)}>启用账套并跑首版计划</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
