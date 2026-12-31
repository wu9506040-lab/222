import { useEffect, useMemo, useState } from 'react';
import { apiDelete, apiGet, apiPost } from '../api/client';
import { useAppContext, type BasketItem, type BasketItemPatch } from '../store/AppContext';

import {
  buildMetrics,
  parseNum,
  toDraft,
  type EditDraft,
  type SavedScenarioItem,
  type ScenarioCompareResp,
} from './sim/globalSimHelpers';
import { GlobalSimModals } from './sim/GlobalSimModals';
import { GlobalSimScenarioPkPanel } from './sim/GlobalSimScenarioPkPanel';
import { GlobalSimBasketPanel, type MttrScenarioResult } from './sim/GlobalSimBasketPanel';
import { SandboxExplainabilityPanel } from './sim/SandboxExplainabilityPanel';

/**
 * 多因子推演沙箱工作台（Wave 64 #125/#126）：
 * 左栏 = 统一多模态自然语言/语音/文件事件篮子（逐条可见原文与解析标签，可启停/微调/删除）
 * 右栏 = 4层「情景差异与决策可解释性工作台」（L1净影响摘要 + L2对象级变更明细 + L3连锁传导与归因 + L4决策依据与签核单）
 */
export default function GlobalSimBar() {
  const {
    currentUser,
    factory,
    sandbox,
    addBasketItem,
    uploadBasketFile,
    updateBasketItem,
    removeBasketItem,
    clearBasket,
    evaluateBasket,
    selectSandboxCandidate,
    commitSandbox,
    rollbackLastCommit,
    dismissCommitReceipt,
    discardSandbox,
    undoSandboxOp,
    setSandboxComposerOpen,
    pushToast,
  } = useAppContext();

  const [collapsed, setCollapsed] = useState(!sandbox.composerOpen);
  const [inputText, setInputText] = useState('');
  const [adding, setAdding] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState<EditDraft | null>(null);
  const [savingEdit, setSavingEdit] = useState(false);
  const [commitOpen, setCommitOpen] = useState(false);
  const [commitNote, setCommitNote] = useState('');
  const [rollbackBusy, setRollbackBusy] = useState(false);

  // 三态方案留痕与双方案 PK
  const [pkOpen, setPkOpen] = useState(false);
  const [financeWbOpen, setFinanceWbOpen] = useState(false);
  const [savedScenarios, setSavedScenarios] = useState<SavedScenarioItem[]>([]);
  const [pkLoading, setPkLoading] = useState(false);
  const [saveName, setSaveName] = useState('');
  const [saveNote, setSaveNote] = useState('');
  const [savingScenario, setSavingScenario] = useState(false);
  const [pkA, setPkA] = useState('');
  const [pkB, setPkB] = useState('');
  const [pkResult, setPkResult] = useState<ScenarioCompareResp | null>(null);
  const [pkBusy, setPkBusy] = useState(false);
  const [splittingId, setSplittingId] = useState<string | null>(null);
  const [mttrLoadingId, setMttrLoadingId] = useState<string | null>(null);
  const [mttrMap, setMttrMap] = useState<Record<string, MttrScenarioResult>>({});

  async function handleFetchMttr(it: BasketItem) {
    const p = it.parsed?.params || {};
    const lc = String(p.line_code || 'L4');
    const sd = String(p.start_date || new Date().toISOString().slice(0, 10));
    setMttrLoadingId(it.id);
    try {
      const resp = await apiPost<(typeof mttrMap)[string]>('/sandbox/mttr-scenarios', {
        line_code: lc,
        start_date: sd,
        factory: sandbox.data?.factory || 'all',
        actor: currentUser?.display_name || currentUser?.username || '',
      });
      if (resp?.tiers) setMttrMap((prev) => ({ ...prev, [it.id]: resp }));
    } catch (e) {
      pushToast('err', `MTTR 推演加载失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setMttrLoadingId(null);
    }
  }

  const handleSplitCompound = async (it: BasketItem) => {
    const clauses = it.parsed?.compound_clauses || [];
    if (clauses.length < 2) return;
    setSplittingId(it.id);
    try {
      for (const c of clauses) {
        await addBasketItem({ raw_input: c, source_type: 'manual' });
      }
      await removeBasketItem(it.id);
      pushToast('ok', `已将复合口语拆分为 ${clauses.length} 条独立事件，可分别核对幅度后推演`);
    } catch (e) {
      pushToast('err', `拆分失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setSplittingId(null);
    }
  };

  const loadSavedScenarios = async () => {
    setPkLoading(true);
    try {
      const res = await apiGet<{ scenarios: SavedScenarioItem[]; count: number }>(
        `/sandbox/scenarios?factory=${encodeURIComponent(factory || 'all')}&limit=30`,
      );
      const list = res.scenarios || [];
      setSavedScenarios(list);
      if (list.length >= 2) {
        setPkA((prev) => prev || list[0].scenario_id);
        setPkB((prev) => prev || list[1].scenario_id);
      } else if (list.length === 1) {
        setPkA((prev) => prev || list[0].scenario_id);
      }
    } catch (e) {
      pushToast('warn', `加载留痕方案失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setPkLoading(false);
    }
  };

  const handleSaveScenario = async () => {
    const sid = sandbox.data?.session_id;
    if (!sid) return;
    const nm = saveName.trim() || `推演留痕 ${new Date().toLocaleTimeString('zh-CN', { hour12: false }).slice(0, 5)}`;
    setSavingScenario(true);
    try {
      const saved = await apiPost<SavedScenarioItem>(`/sandbox/${encodeURIComponent(sid)}/scenarios`, {
        name: nm,
        note: saveNote.trim(),
        actor: sandbox.data?.actor || '计划员',
      });
      pushToast('ok', `已留存方案「${saved.name}」（留痕方案，不影响正式计划）`);
      setSaveName('');
      setSaveNote('');
      await loadSavedScenarios();
    } catch (e) {
      pushToast('err', `留存方案失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setSavingScenario(false);
    }
  };

  const handleDeleteScenario = async (scenarioId: string) => {
    try {
      await apiDelete(`/sandbox/scenarios/${encodeURIComponent(scenarioId)}`);
      pushToast('ok', '已删除该留痕方案');
      if (pkA === scenarioId) setPkA('');
      if (pkB === scenarioId) setPkB('');
      setPkResult(null);
      await loadSavedScenarios();
    } catch (e) {
      pushToast('err', `删除失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const handleRunPk = async () => {
    if (!pkA || !pkB || pkA === pkB) {
      pushToast('warn', '请选择两个不同的方案进行 PK 对比');
      return;
    }
    setPkBusy(true);
    try {
      const res = await apiGet<ScenarioCompareResp>(
        `/sandbox/scenarios/compare?a=${encodeURIComponent(pkA)}&b=${encodeURIComponent(pkB)}`,
      );
      setPkResult(res);
    } catch (e) {
      pushToast('err', `双方案 PK 失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setPkBusy(false);
    }
  };

  const data = sandbox.data;
  const basket: BasketItem[] = data?.basket || [];
  const enabledItems = basket.filter((it) => it.enabled !== false);
  const dirty = Boolean(data?.basket_dirty);
  const evaluated = Boolean(data?.basket_evaluated);
  const candidates = data?.candidates || [];
  const hasLegacyCandidates = candidates.length > 0 && !evaluated;
  const hasResultView = (evaluated || hasLegacyCandidates) && Boolean(data?.comparison);
  const opsCount = data?.ops_count ?? 0;
  const canCommit = evaluated && !dirty && opsCount > 0 && !sandbox.running;

  const metrics = useMemo(() => buildMetrics(data?.comparison), [data?.comparison]);
  const attribution = data?.attribution || [];
  const mainDrivers = data?.main_drivers || [];
  const woDiff = data?.wo_diff;
  const alerts = data?.conflict_alerts || [];
  const evaluationSummary = data?.evaluation_summary || data?.event_meta?.evaluation_summary || '';

  useEffect(() => {
    if (sandbox.active) setCollapsed(!sandbox.composerOpen);
  }, [sandbox.sessionId, sandbox.active, sandbox.composerOpen]);

  useEffect(() => {
    if (evaluated && !dirty) setCommitOpen(false);
  }, [evaluated, dirty]);

  const handleAdd = async () => {
    const raw = inputText.trim();
    if (!raw) {
      pushToast('warn', '请输入一条事件、消息或判断，例如：客户反馈主力产品订单预计上浮 30%');
      return;
    }
    if (basket.length >= 12) {
      pushToast('warn', '事件篮子最多容纳 12 条信号，请先删除不需要的条目');
      return;
    }
    setAdding(true);
    try {
      const res = await addBasketItem({ source_type: 'manual', raw_input: raw });
      if (res) setInputText('');
    } finally {
      setAdding(false);
    }
  };

  const handleUploadFile = async (file: File) => {
    if (basket.length >= 12) {
      pushToast('warn', '事件篮子最多容纳 12 条信号，请先删除不需要的条目');
      return;
    }
    setUploading(true);
    try {
      const res = await uploadBasketFile(file, inputText.trim());
      if (res) setInputText('');
    } finally {
      setUploading(false);
    }
  };

  const handleQuickSaveFromResult = async () => {
    const sid = sandbox.sessionId;
    if (!sid || !evaluated || dirty) {
      pushToast('warn', '请先点击「开始综合推演」后再留存对比方案');
      return;
    }
    const now = new Date();
    const autoName = `方案 ${savedScenarios.length + 1} (${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')})`;
    setSavingScenario(true);
    try {
      const saved = await apiPost<SavedScenarioItem>(`/sandbox/${encodeURIComponent(sid)}/scenarios`, {
        name: autoName,
        note: evaluationSummary || `综合推演 ${enabledItems.length} 条因子`,
        actor: '排程主管',
      });
      pushToast('ok', `已保存「${saved.name}」，可调整参数后再存一套进行多方案 PK`);
      await loadSavedScenarios();
    } catch (e) {
      pushToast('err', `留存方案失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setSavingScenario(false);
    }
  };

  const beginEdit = (it: BasketItem) => {
    setEditingId(it.id);
    setDraft(toDraft(it));
  };

  const handleSaveEdit = async (it: BasketItem) => {
    if (!draft) return;
    const paramsPatch: Record<string, unknown> = {};
    const ft = it.parsed?.factor_type || 'demand';
    if (draft.categories.trim()) {
      const cats = draft.categories
        .split(/[\/,，、\s]+/)
        .map((x) => x.trim())
        .filter(Boolean);
      if (cats.length > 0) paramsPatch.categories = cats;
    }
    if (draft.weeks_count !== '') {
      const n = parseNum(draft.weeks_count);
      if (n !== undefined) paramsPatch.weeks_count = Math.max(1, Math.round(n));
    }
    if (ft === 'cost') {
      const n = parseNum(draft.cost_shock_pct);
      if (n !== undefined) paramsPatch.cost_shock_pct = n;
    } else if (ft === 'capacity') {
      const n = parseNum(draft.hours);
      if (n !== undefined) paramsPatch.hours = n;
      if (draft.line_code.trim()) paramsPatch.line_code = draft.line_code.trim().toUpperCase();
    } else if (ft === 'supply') {
      const n = parseNum(draft.delay_days);
      if (n !== undefined) paramsPatch.delay_days = Math.round(n);
      if (draft.material_id.trim()) paramsPatch.material_id = draft.material_id.trim().toUpperCase();
    } else {
      const n = parseNum(draft.pct);
      if (n !== undefined) paramsPatch.pct = n;
    }
    const patch: BasketItemPatch = { params_patch: paramsPatch };
    if (it.source_type === 'manual' && draft.raw_input.trim() && draft.raw_input.trim() !== it.raw_input) {
      patch.raw_input = draft.raw_input.trim();
    }
    setSavingEdit(true);
    try {
      const res = await updateBasketItem(it.id, patch);
      if (res) {
        setEditingId(null);
        setDraft(null);
        pushToast('ok', `已更新 ${it.id}，请重新点击「开始综合推演」刷新结果`);
      }
    } finally {
      setSavingEdit(false);
    }
  };

  const handleQuickExample = async (ex: string) => {
    if (basket.length >= 12) {
      pushToast('warn', '事件篮子最多容纳 12 条信号，请先删除不需要的条目');
      return;
    }
    setAdding(true);
    try {
      const res = await addBasketItem({ source_type: 'manual', raw_input: ex });
      if (res) pushToast('ok', `已将示例「${ex}」加入事件篮子，点击「开始综合推演」即可查看影响`);
    } finally {
      setAdding(false);
    }
  };

  const handleEvaluate = async () => {
    setEditingId(null);
    if (enabledItems.length === 0 && inputText.trim()) {
      await handleAdd();
    }
    await evaluateBasket();
  };

  const handleConfirmCommit = async () => {
    const ok = await commitSandbox(commitNote.trim());
    if (ok) {
      setCommitOpen(false);
      setCommitNote('');
      setCollapsed(false);
    }
  };

  const handleRollback = async () => {
    setRollbackBusy(true);
    try {
      await rollbackLastCommit();
    } finally {
      setRollbackBusy(false);
    }
  };

  // ---------- 转正回执视图 ----------
  if (!sandbox.active && sandbox.lastCommitReceipt) {
    const receipt = sandbox.lastCommitReceipt;
    return (
      <div
        className="sim-banner v3-sandbox-banner v12-receipt-bar"
        role="status"
        data-sandbox-commit-receipt="1"
        style={{ background: '#ecfdf5', borderColor: '#6ee7b7' }}
      >
        <div className="sim-banner-main">
          <span className="sim-banner-tag" style={{ background: '#059669', color: '#fff', padding: '3px 8px', borderRadius: 6 }}>
            已转正生效
          </span>
          <div className="sim-banner-scenario" style={{ color: '#065f46' }}>
            <strong>
              多因子组合推演已落地正式计划：{receipt.applied_ops_count} 项调整生效
              {receipt.change_request_id ? ` · 变更单 ${receipt.change_request_id}` : ''}
            </strong>
            <span style={{ color: '#047857' }}>
              转正时间 {receipt.committed_at}
              {receipt.note ? ` · 备注：${receipt.note}` : ''}
              {receipt.rollback_snapshot_id ? ` · 回滚快照 ${receipt.rollback_snapshot_id}` : ''}
            </span>
          </div>
          <div className="sim-banner-actions">
            <button
              type="button"
              className="btn"
              data-sandbox-rollback-btn="1"
              disabled={rollbackBusy}
              onClick={() => void handleRollback()}
            >
              {rollbackBusy ? '回滚中…' : '一键回滚正式计划'}
            </button>
            <button type="button" className="btn" onClick={dismissCommitReceipt}>
              关闭回执
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (!sandbox.active) return null;

  return (
    <div
      className="sim-banner v3-sandbox-banner v12-sandbox"
      role="status"
      aria-live="polite"
      data-sandbox-active="1"
      style={{ padding: '8px 16px' }}
    >
      {/* 顶栏：状态与关键操作 */}
      <div className="sim-banner-main v12-sb-top">
        <span className="sim-banner-tag">
          <span className="sim-banner-dot" />
          多因子推演沙箱
        </span>
        <span className="v12-isolation-pill" title="所有组合推演均在隔离克隆库上执行，未点击「确认落地」前正式预测与排产零变化">
          试算隔离 · 不影响正式计划
        </span>
        <div className="sim-banner-scenario">
          <strong>
            {enabledItems.length}/{basket.length} 条事件启用
            {evaluated && !dirty ? ' · 已完成综合推演' : dirty ? ' · 有改动待重新推演' : ' · 等待综合推演'}
          </strong>
          <span>
            {data?.session_id} · {factory === 'all' ? '全部工厂' : factory} · {data?.actor || '计划员'}
            {evaluationSummary ? ` · ${evaluationSummary}` : ''}
          </span>
        </div>
        <div className="sim-banner-actions">
          <button
            type="button"
            className={`btn ${pkOpen ? 'btn-soft' : ''}`}
            data-sandbox-pk-btn="1"
            onClick={() => {
              const next = !pkOpen;
              setPkOpen(next);
              if (next) {
                setCollapsed(false);
                setSandboxComposerOpen(true);
                void loadSavedScenarios();
              }
            }}
            title="切换至方案留痕与双方案并排 PK 视图（不挤压主画布高度）"
          >
            {pkOpen ? '返回事件篮子' : `留痕与PK${savedScenarios.length > 0 ? ` (${savedScenarios.length})` : ''}`}
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => {
              const nextCollapsed = !collapsed;
              setCollapsed(nextCollapsed);
              setSandboxComposerOpen(!nextCollapsed);
            }}
            title={collapsed ? '展开多因子推演工作台' : '收起工作台，保留顶栏状态'}
          >
            {collapsed ? '展开工作台' : '收起工作台'}
          </button>
          <button
            type="button"
            className="btn"
            data-sandbox-undo-btn="1"
            disabled={opsCount <= 0 || sandbox.running}
            style={
              opsCount > 0 && !sandbox.running
                ? { background: '#f59e0b', color: '#0f172a', borderColor: '#d97706', fontWeight: 700 }
                : undefined
            }
            onClick={() => void undoSandboxOp()}
            title={opsCount > 0 ? `撤销沙箱内上一步调产（Ctrl+Z），剩余 ${opsCount} 步` : '沙箱内暂无可撤销操作'}
          >
            ↩ 撤销上一步 ({opsCount})
          </button>
          <button
            type="button"
            className="btn btn-primary v12-commit-btn"
            data-sandbox-commit-btn="1"
            disabled={!canCommit}
            title={
              !evaluated
                ? '请先点击「开始综合推演」生成结果'
                : dirty
                  ? '事件篮子已变化，请先重新点击「开始综合推演」'
                  : opsCount <= 0
                    ? '当前没有可落地的调整项'
                    : '确认后将把组合推演的调整应用到正式预测与排产计划'
            }
            onClick={() => setCommitOpen(true)}
          >
            确认落地正式计划
          </button>
          <button
            type="button"
            className="btn"
            data-sandbox-discard-btn="1"
            onClick={() => void discardSandbox()}
            title="放弃本次试算并从正式库重新加载，正式计划保持原样"
          >
            放弃并退出
          </button>
        </div>
      </div>

      {!collapsed && !pkOpen && (
        <div className="v12-sb-grid v132-sb-grid">
          {/* ============ 左栏：统一多模态事件篮子 ============ */}
          <GlobalSimBasketPanel
            basket={basket}
            enabledItems={enabledItems}
            running={sandbox.running}
            clearBasket={clearBasket}
            adding={adding}
            uploading={uploading}
            inputText={inputText}
            setInputText={setInputText}
            handleAdd={handleAdd}
            handleQuickExample={handleQuickExample}
            handleUploadFile={handleUploadFile}
            onVoiceUnsupported={() =>
              pushToast('warn', '当前浏览器不支持语音识别，请直接输入文字或上传截图/文件')
            }
            editingId={editingId}
            setEditingId={setEditingId}
            draft={draft}
            setDraft={setDraft}
            savingEdit={savingEdit}
            beginEdit={beginEdit}
            handleSaveEdit={handleSaveEdit}
            updateBasketItem={updateBasketItem}
            removeBasketItem={removeBasketItem}
            mttrLoadingId={mttrLoadingId}
            mttrMap={mttrMap}
            handleFetchMttr={handleFetchMttr}
            splittingId={splittingId}
            handleSplitCompound={handleSplitCompound}
            handleEvaluate={handleEvaluate}
          />

          {/* ============ 右栏：4层情景差异与决策可解释性工作台 ============ */}
          <section className="v12-sb-panel v12-result-panel" data-sandbox-result-panel="1">
            <div className="v12-panel-head">
              <div>
                <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  情景差异与决策可解释性工作台
                  <span className="pill pill-ok" data-sandbox-single-source="1" style={{ fontSize: 11, padding: '1px 6px', fontWeight: 500 }}>
                    同源快照
                  </span>
                </strong>
                <span>
                  {evaluated && !dirty
                    ? `已推演 ${enabledItems.length} 条启用因子${data?.event_meta?.evaluated_at ? ` · ${String(data.event_meta.evaluated_at).replace('T', ' ').slice(0, 16)}` : ''}`
                    : dirty && hasResultView
                      ? '事件篮子已改动，下方为上次结果（已过期）'
                      : dirty
                        ? '已加入事件，点击左下角「开始综合推演」查看 4 层差异解释'
                        : hasLegacyCandidates
                          ? '单事件参考预案（可切换候选或改用多因子综合推演）'
                          : '尚未综合推演'}
                </span>
              </div>
              {evaluated && !dirty && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <button
                    type="button"
                    className="btn btn-xs btn-soft"
                    data-quick-save-scenario="1"
                    disabled={savingScenario}
                    onClick={() => void handleQuickSaveFromResult()}
                    title="一键把本次推演结果存为对比方案，随后可改参数再存第二套做横向 PK"
                  >
                    {savingScenario ? '保存中…' : '💾 存为对比方案'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() => {
                      setPkOpen(true);
                      void loadSavedScenarios();
                    }}
                  >
                    多方案 PK ({savedScenarios.length})
                  </button>
                </div>
              )}
            </div>

            {dirty && hasResultView && basket.length > 0 && (
              <div className="v12-dirty-banner" data-basket-dirty="1">
                事件篮子已变化，当前对比结果已过期。请点击左下角「开始综合推演」刷新结果后再落地。
              </div>
            )}

            {hasLegacyCandidates && (
              <div className="v12-legacy-box">
                <div className="v12-sub-title">参考预案（3 套）</div>
                <div className="v12-legacy-btns">
                  {candidates.map((c) => (
                    <button
                      key={c.candidate_id}
                      type="button"
                      className={`v12-legacy-btn ${data?.active_candidate_id === c.candidate_id ? 'is-on' : ''}`}
                      disabled={sandbox.running}
                      onClick={() => void selectSandboxCandidate(c.candidate_id)}
                    >
                      <b>{c.title}</b>
                      {c.recommended && <em>推荐</em>}
                      <span>{c.subtitle || c.strategy_tag}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {!hasResultView && (
              <div className="v12-result-empty" data-sandbox-result-empty="1">
                <div className="v12-empty-title">还没有组合推演结果</div>
                <div>
                  左侧事件篮子已就绪。点击「开始综合推演」后，这里将按 <b>L1 净影响摘要</b> → <b>L2 对象级工单变更表</b> → <b>L3 连锁传导与归因</b> → <b>L4 决策依据与签核单</b> 分层展示完整推演依据。
                </div>
              </div>
            )}

            {hasResultView && (
              <SandboxExplainabilityPanel
                data={data}
                metrics={metrics}
                enabledItems={enabledItems}
                evaluated={evaluated}
                dirty={dirty}
                opsCount={opsCount}
                canCommit={canCommit}
                evaluationSummary={evaluationSummary}
                mainDrivers={mainDrivers}
                attribution={attribution}
                woDiff={woDiff}
                alerts={alerts}
                onOpenFinanceWb={() => setFinanceWbOpen(true)}
                onOpenCommit={() => setCommitOpen(true)}
              />
            )}
          </section>
        </div>
      )}

      {/* 三态方案留痕与双方案 PK 面板 */}
      {!collapsed && pkOpen && (
        <GlobalSimScenarioPkPanel
          saveName={saveName}
          setSaveName={setSaveName}
          saveNote={saveNote}
          setSaveNote={setSaveNote}
          savingScenario={savingScenario}
          evaluated={evaluated}
          dirty={dirty}
          handleSaveScenario={handleSaveScenario}
          onClose={() => setPkOpen(false)}
          pkLoading={pkLoading}
          savedScenarios={savedScenarios}
          pkA={pkA}
          setPkA={setPkA}
          pkB={pkB}
          setPkB={setPkB}
          pkBusy={pkBusy}
          handleRunPk={handleRunPk}
          pkResult={pkResult}
          handleDeleteScenario={handleDeleteScenario}
        />
      )}

      <GlobalSimModals
        financeWbOpen={financeWbOpen}
        onCloseFinanceWb={() => setFinanceWbOpen(false)}
        comparison={data?.comparison}
        commitOpen={commitOpen}
        onCloseCommit={() => setCommitOpen(false)}
        sandboxRunning={sandbox.running}
        opsCount={opsCount}
        enabledItemsCount={enabledItems.length}
        mainDrivers={mainDrivers}
        commitNote={commitNote}
        setCommitNote={setCommitNote}
        onConfirmCommit={() => void handleConfirmCommit()}
      />
    </div>
  );
}
