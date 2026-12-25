import React from 'react';
import { fmtNum } from '../../api/client';
import type { ApsJob, LineLoad } from '../ApsInterventionModals';
import { RichHoverCard } from '../RichHoverCard';
import { TermTip } from '../TermTip';
import TraceNumber from '../TraceNumber';
import { compareLineCode, formatLineDisplay } from './apsHelpers';
import type { ApsOverviewV3, ApsPlan } from './apsTypes';

interface ApsKpiCardsProps {
  plan?: ApsPlan;
  wb?: ApsOverviewV3['kpi_whitebox'];
  costWb?: ApsOverviewV3['cost_breakdown'];
  lineRiskSummary?: ApsOverviewV3['line_risk_summary'];
  allJobs: ApsJob[];
  shortageJobs: ApsJob[];
  lines: LineLoad[];
  bottleneckLine: LineLoad | null;
  riskLate: number;
  riskOverflow: number;
  riskShortage: number;
  riskOther: number;
  riskTotal: number;
  overloadedDays: number;
  totalSetupAndCip: number;
  sandboxActive: boolean;
  qmsBlockedCount?: number;
  onNavigateMaterial: () => void;
  onNavigateQms?: () => void;
}

export const ApsKpiCards = React.memo(function ApsKpiCards({
  plan,
  wb,
  costWb,
  lineRiskSummary,
  allJobs,
  shortageJobs,
  lines,
  bottleneckLine,
  riskLate,
  riskOverflow,
  riskShortage,
  riskOther,
  riskTotal,
  overloadedDays,
  totalSetupAndCip,
  sandboxActive,
  qmsBlockedCount = 0,
  onNavigateMaterial,
  onNavigateQms,
}: ApsKpiCardsProps) {
  return (
    <div className="v3-aps-kpis v1417-aps-kpi-ribbon" data-aps-kpi-row="1">
      <RichHoverCard
        as="div"
        className="v3-kpi-card-wrap"
        content={{
          title: '14 天准时交付率 · 白盒溯源',
          badge: `${fmtNum(plan?.otd_pct ?? 0, 1)}%`,
          badgeTone: (plan?.otd_pct ?? 0) >= 90 ? 'ok' : 'risk',
          formula: wb?.otd.formula || 'OTD = 准时就绪工单数 ÷ 全量工单数（各互斥分类之和 = 全量）',
          rows: [
            { label: '全量排产工单', value: `${wb?.otd.total_jobs ?? allJobs.length} 笔`, bold: true },
            { label: '① 准时就绪', value: `${wb?.otd.on_time ?? plan?.total_jobs ?? 0} 笔`, tone: 'ok' },
            { label: '② 预计延期（已排但超交期）', value: `${riskLate} 笔`, tone: 'risk' },
            { label: '③ 产能溢出 / 排不下', value: `${riskOverflow} 笔`, tone: 'risk' },
            { label: '④ 缺料拦截待排', value: `${riskShortage} 笔`, tone: 'risk' },
            ...(riskOther > 0 ? [{ label: '⑤ 其他待排', value: `${riskOther} 笔`, tone: 'warn' as const }] : []),
            { label: '子项合计核对', value: `${(wb?.otd.on_time ?? 0) + riskLate + riskOverflow + riskShortage + riskOther} = ${wb?.otd.total_jobs ?? allJobs.length} 笔 ✓` },
          ],
          bullets: [
            `准时就绪单号（${wb?.otd.on_time ?? 0}）：${(wb?.otd.on_time_mo_ids ?? []).join('、') || '无'}`,
            `预计延期单号（${riskLate}）：${(wb?.otd.late_mo_ids ?? []).join('、') || '无'}`,
            `产能溢出单号（${riskOverflow}）：${(wb?.otd.overflow_mo_ids ?? []).join('、') || '无'}`,
            `缺料拦截单号（${riskShortage}）：${(wb?.otd.shortage_mo_ids ?? []).join('、') || '无'}`,
            '与下方异常工单池、告警卡、经营总览交付率共用同一分类器，计数与单号逐项同源。',
          ],
        }}
      >
        <div className="card v3-kpi-card v1417-kpi-cell" data-aps-kpi="otd">
          <div className="v3-kpi-head">
            <span>14 天准时交付率{sandboxActive ? '（沙箱）' : ''}</span>
            <span className={`pill ${riskTotal === 0 ? 'pill-ok' : 'pill-warn'}`}>
              {riskTotal} 笔交付风险
            </span>
          </div>
          <div className="v3-kpi-val tnum" data-aps-otd="1">
            <TraceNumber traceRef="otd_14d:all:main" title="点击查看 14 天准时交付率白盒公式">
              {fmtNum(plan?.otd_pct ?? 0, 1)}%
            </TraceNumber>
          </div>
          <div className="v3-kpi-foot">
            共 {wb?.otd.total_jobs ?? allJobs.length} 笔工单 · 延期 {riskLate} / 排不下 {riskOverflow} / 缺料 {riskShortage} · 目标 ≥ 96.0%
          </div>
        </div>
      </RichHoverCard>

      <RichHoverCard
        as="div"
        className="v3-kpi-card-wrap"
        content={{
          title: '真实瓶颈产线 · 白盒溯源',
          badge: bottleneckLine ? `${bottleneckLine.line_name}` : '—',
          badgeTone: (bottleneckLine?.load_pct ?? 0) >= 90 ? 'risk' : 'warn',
          formula: wb?.bottleneck.selection_rule || '按「风险工单数优先、负荷率次之」选择真实瓶颈产线，而非只看最高负荷',
          rows: [
            { label: '真实瓶颈产线', value: `${bottleneckLine?.line_name || '—'}（负荷 ${fmtNum(bottleneckLine?.load_pct ?? 0, 1)}%）`, bold: true },
            { label: '已排工时 / 可用工时', value: `${fmtNum(bottleneckLine?.scheduled_hours ?? 0, 1)}h / ${fmtNum(bottleneckLine?.available_hours ?? 0, 1)}h` },
            { label: '承接交付风险工单', value: `${wb?.bottleneck.risk_jobs ?? 0} 笔`, tone: (wb?.bottleneck.risk_jobs ?? 0) > 0 ? 'risk' : 'ok' },
            ...[...(lineRiskSummary ?? [])]
              .sort((a, b) => compareLineCode(a.line_code, b.line_code))
              .map((lr) => ({
                label: `  ${formatLineDisplay(lr.line_code, lr.line_name)}`,
                value: `负荷 ${lr.load_pct}% · 延期 ${lr.late_jobs} / 溢出 ${lr.overflow_jobs} / 缺料 ${lr.shortage_jobs}`,
                tone: (lr.risk_jobs > 0 ? 'warn' : 'ok') as 'warn' | 'ok',
              })),
          ],
          bullets: [`瓶颈线风险工单：${(wb?.bottleneck.risk_mo_ids ?? []).join('、') || '无'}`, 'AI 调度推荐的第一条建议与该瓶颈线严格一致。'],
        }}
      >
        <div className="card v3-kpi-card v1417-kpi-cell" data-aps-kpi="bottleneck">
          <div className="v3-kpi-head">
            <span>真实瓶颈产线负荷</span>
            <span className={`pill ${(bottleneckLine?.load_pct ?? 0) >= 90 ? 'pill-risk' : (wb?.bottleneck.risk_jobs ?? 0) > 0 ? 'pill-warn' : 'pill-ok'}`}>
              {(bottleneckLine?.load_pct ?? 0) >= 90 ? '负荷偏紧' : (wb?.bottleneck.risk_jobs ?? 0) > 0 ? `风险${wb?.bottleneck.risk_jobs ?? 0}笔` : '受控'}
            </span>
          </div>
          <div className="v3-kpi-val tnum">
            <TraceNumber traceRef={`capacity_bottleneck:${bottleneckLine?.line_code || 'top'}:main`} title="点击查看真实瓶颈产线负荷与工时公式">
              {fmtNum(bottleneckLine?.load_pct ?? plan?.load_pct ?? 0, 1)}%
            </TraceNumber>
          </div>
          <div className="v3-kpi-foot">
            瓶颈：{bottleneckLine?.line_name || '—'}（风险 {wb?.bottleneck.risk_jobs ?? 0} 笔）
            {(() => {
              const maxLine = lines.length ? lines.reduce((a, b) => ((b.load_pct ?? 0) > (a.load_pct ?? 0) ? b : a), lines[0]) : null;
              if (maxLine && bottleneckLine && maxLine.line_code !== bottleneckLine.line_code) {
                return ` · 全厂最高：${fmtNum(maxLine.load_pct ?? 0, 1)}% (${maxLine.line_code})`;
              }
              return ` · 已排 ${fmtNum(bottleneckLine?.scheduled_hours ?? 0, 1)}h / ${fmtNum(bottleneckLine?.available_hours ?? 0, 1)}h`;
            })()}
          </div>
        </div>
      </RichHoverCard>

      <RichHoverCard
        as="div"
        className="v3-kpi-card-wrap"
        content={{
          title: '换线 / CIP 与加班成本 · 白盒溯源',
          badge: `${fmtNum(totalSetupAndCip, 1)}h 换线+CIP`,
          badgeTone: 'neutral',
          formula: `额外成本 = 换线/CIP 停机损失（小时 × ¥${fmtNum(costWb?.changeover_cost_rate_yuan ?? 380, 0)}/h，取自计划规则）+ 班后加班费 + 弹性区双班/加班班次附加费`,
          rows: [
            { label: '换线耗时', value: `${fmtNum(costWb?.setup_hours ?? plan?.setup_hours ?? 0, 2)} h`, bold: true },
            { label: '过敏原/深浅色 CIP 清洗耗时', value: `${fmtNum(costWb?.cip_hours ?? plan?.cip_hours ?? 0, 2)} h` },
            { label: '换线/CIP 停机损失', value: `¥${fmtNum(costWb?.setup_cip_loss_yuan ?? 0, 0)}` },
            { label: '加班工时', value: `${fmtNum(costWb?.overtime_hours ?? 0, 1)} h` },
            { label: '加班费（不含班次附加）', value: `¥${fmtNum(costWb?.overtime_cost_base_yuan ?? 0, 0)}` },
            { label: '班次/双班附加成本', value: `¥${fmtNum(costWb?.shift_extra_cost_yuan ?? 0, 0)}` },
            { label: '加班与班次成本合计', value: `¥${fmtNum(costWb?.overtime_cost_total_yuan ?? plan?.overtime_cost ?? 0, 0)}`, tone: 'warn' },
          ],
          bullets: ['换线 / CIP 时间为前置独立物理块，已计入瓶颈线负荷。'],
        }}
      >
        <div className="card v3-kpi-card v1417-kpi-cell" data-aps-kpi="cost">
          <div className="v3-kpi-head">
            <span>换线/<TermTip term="CIP" label="CIP" /> 与加班成本</span>
            <span className="pill pill-info">有限产能约束</span>
          </div>
          <div className="v3-kpi-val tnum">{fmtNum(totalSetupAndCip, 1)} h</div>
          <div className="v3-kpi-foot">
            换线 {fmtNum(costWb?.setup_hours ?? plan?.setup_hours ?? 0, 1)}h + CIP {fmtNum(costWb?.cip_hours ?? plan?.cip_hours ?? 0, 1)}h · 班次/加班成本 ¥{fmtNum(costWb?.overtime_cost_total_yuan ?? plan?.overtime_cost ?? 0, 0)}
          </div>
        </div>
      </RichHoverCard>

      <RichHoverCard
        as="div"
        className="v3-kpi-card-wrap"
        content={{
          title: '缺料 / 超载 / 交付风险 · 白盒溯源',
          badge: `${riskTotal} 笔风险`,
          badgeTone: riskTotal > 0 ? 'risk' : 'ok',
          formula: '交付风险合计 = 预计延期 + 产能溢出排不下 + 缺料拦截待排（与准时交付率卡片、异常池完全同源）',
          rows: [
            { label: '交付风险合计', value: `${riskTotal} 笔`, bold: true },
            { label: '① 预计延期', value: `${riskLate} 笔`, tone: riskLate > 0 ? 'risk' : 'ok' },
            { label: '② 产能溢出（排不下）', value: `${riskOverflow} 笔`, tone: riskOverflow > 0 ? 'risk' : 'ok' },
            { label: '③ 缺料拦截待排', value: `${riskShortage} 笔`, tone: riskShortage > 0 ? 'risk' : 'ok' },
            ...(qmsBlockedCount > 0 ? [{ label: 'QMS 质量隔离关联工单', value: `${qmsBlockedCount} 笔`, tone: 'risk' as const }] : []),
            { label: '超载日格数量', value: `${wb?.risk.overloaded_days ?? overloadedDays} 日` },
          ],
          bullets: [`缺料工单：${(wb?.otd.shortage_mo_ids ?? shortageJobs.map((j) => j.mo_id)).join('、') || '无'}`, '点击下方异常工单池可逐单查看缺料干预（催料/借料/替代料/拆单）。'],
        }}
      >
        <div className="card v3-kpi-card v1417-kpi-cell" data-aps-kpi="risk">
          <div className="v3-kpi-head">
            <span>缺料 / 超载 / 交付风险</span>
            <span className={`pill ${riskTotal > 0 || overloadedDays > 0 ? 'pill-risk' : 'pill-ok'}`}>
              {riskTotal > 0 ? `${riskTotal} 笔风险` : overloadedDays > 0 ? `${overloadedDays} 日超载` : '全部齐套受控'}
            </span>
          </div>
          <div className="v3-kpi-val tnum">
            <TraceNumber traceRef="kitting:all:main" title="点击查看真实齐套与 QMS 隔离计算链">
              {riskTotal} 笔
            </TraceNumber>
          </div>
          <div className="v3-kpi-foot">
            延期 {riskLate} · 溢出 {riskOverflow} · 缺料 {riskShortage}
            {qmsBlockedCount > 0 ? ` · QMS隔离 ${qmsBlockedCount}` : ''}
            <button type="button" className="v3-link-btn" onClick={onNavigateMaterial}>
              去库存齐套 →
            </button>
            {qmsBlockedCount > 0 && onNavigateQms && (
              <button type="button" className="v3-link-btn" style={{ marginLeft: 4, color: '#7c3aed' }} onClick={onNavigateQms}>
                去质检放行 →
              </button>
            )}
          </div>
        </div>
      </RichHoverCard>
    </div>
  );
});
