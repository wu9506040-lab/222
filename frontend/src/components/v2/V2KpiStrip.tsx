import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet } from '../../api/client';
import { useV2Dictionary, useV2Scope } from '../../hooks/useV2Scope';
import { fmtInt, fmtNum, fmtPct, type V2ContextData } from '../../utils/v2Api';
import { V2DictTip } from './V2DictTip';
import { aggregateUnit } from './v2UiShared';

/** 经营总览顶部标准计划四大核心指标：只读 v2 真实上下文（Doris/local 双模），不编造任何兜底数字。 */
export function V2KpiStrip() {
  const navigate = useNavigate();
  const { scope, loading: scopeLoading, error: scopeError } = useV2Scope();
  const { dictionary } = useV2Dictionary(scope?.tenantId);
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!scope) {
      setCtx(null);
      return;
    }
    const ctrl = new AbortController();
    setLoading(true);
    setError('');
    apiGet<V2ContextData>(
      '/v2/planning/context',
      { tenant_id: scope.tenantId, factory_code: scope.factoryCode },
      { noCache: true, signal: ctrl.signal },
    )
      .then((data) => {
        if (!ctrl.signal.aborted) setCtx(data);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setCtx(null);
        setError(err instanceof Error ? err.message : '标准计划核心指标加载失败');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [scope]);

  const unit = aggregateUnit(ctx);
  const k = ctx?.baseline_kpi || null;
  const dos = k ? (k.inventory_dos_total ?? k.inventory_dos_days_total) : undefined;
  const hasFacts = Boolean(k) && ctx?.data_available !== false;
  const scopeLabel = scope ? `${scope.tenantId} · ${scope.factoryCode}` : '未选择账套/工厂';

  return (
    <section className="v2u-strip" data-testid="v2-unified-kpi-strip" aria-label="标准计划核心指标">
      <div className="v2u-strip-head">
        <div className="v2u-strip-title">
          <span className="v2-eyebrow">经营总览 · 标准计划核心指标</span>
          <strong>同一套数智仓事实，驱动经营与排程</strong>
          <span className="v2u-scope-chip" data-testid="v2-kpi-scope">{scopeLabel}</span>
        </div>
        <div className="v2u-strip-actions">
          <button type="button" className="v2-btn v2-btn-ghost" onClick={() => navigate('/aps')} data-testid="v2-kpi-open-aps">
            一键进入标准排产
          </button>
          <button type="button" className="v2-btn v2-btn-primary" onClick={() => navigate('/decisions')} data-testid="v2-kpi-open-decisions">
            一键进入异常处理
          </button>
        </div>
      </div>
      {scopeError ? <div className="v2u-inline-alert" data-testid="v2-kpi-error">范围加载失败：{scopeError}</div> : null}
      {!scope && !scopeLoading ? <div className="v2u-inline-alert" data-testid="v2-kpi-empty">当前账号暂无可用的账套/工厂范围，请确认平台种子或管理员配置。</div> : null}
      {error ? <div className="v2u-inline-alert" data-testid="v2-kpi-error">加载失败：{error}</div> : null}
      {loading && !ctx ? <div className="v2u-inline-loading">正在读取数智仓核心指标…</div> : null}
      {ctx && !hasFacts ? (
        <div className="v2u-inline-alert" data-testid="v2-kpi-empty">当前账套暂无可用计划基线数据，指标不展示推算数字；请先完成主数据与基线排程。</div>
      ) : null}
      {hasFacts && k ? (
        <div className="v2u-kpi-grid">
          <div className="v2u-kpi-card" data-testid="v2-kpi-otif">
            <div className="v2u-kpi-label">
              <V2DictTip termCode="otif_rate" dictionary={dictionary} label="订单满足率 OTIF" />
            </div>
            <strong>{fmtPct(k.otif_rate)}</strong>
            <span>按交期与数量加权的订单满足率</span>
          </div>
          <div className="v2u-kpi-card" data-testid="v2-kpi-dos">
            <div className="v2u-kpi-label">
              <V2DictTip termCode="inventory_dos_days" dictionary={dictionary} label="库存周转天数 DOS" />
            </div>
            <strong>{fmtNum(dos, 2)} 天</strong>
            <span>基线口径 · 期末有效库存健康度</span>
          </div>
          <div className="v2u-kpi-card" data-testid="v2-kpi-changeover">
            <div className="v2u-kpi-label">
              <V2DictTip termCode="changeover_standard" dictionary={dictionary} label="换型次数 / 耗时" />
            </div>
            <strong>{fmtInt(k.changeover_count)} 次 / {fmtInt(k.changeover_minutes)} 分</strong>
            <span>基线工单切换频次与标准换型耗时</span>
          </div>
          <div className="v2u-kpi-card" data-testid="v2-kpi-ending">
            <div className="v2u-kpi-label">
              <V2DictTip termCode="usable_available_qty" dictionary={dictionary} label="期末有效库存" />
            </div>
            <strong>{fmtInt(k.ending_fg_inventory)} {unit}</strong>
            <span>已扣除冻结/不合格与过期批次影响</span>
          </div>
        </div>
      ) : null}
    </section>
  );
}
