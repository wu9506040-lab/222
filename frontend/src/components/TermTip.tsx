import { useCallback, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

export interface TermGlossaryEntry {
  term: string;
  zhName: string;
  plain: string;
  formula?: string;
}

export const TERM_GLOSSARY: Record<string, TermGlossaryEntry> = {
  WAPE: {
    term: 'WAPE',
    zhName: '加权绝对百分比误差',
    plain: '衡量销售预测整体准不准，数值越小越准；预测准确度 = 100% − WAPE。',
    formula: 'WAPE = ∑|实际销量 − 预测销量| ÷ ∑实际销量',
  },
  FVA: {
    term: 'FVA',
    zhName: '预测价值增值',
    plain: '对比人工调数与系统统计基线的误差变化：正值说明人工调准了，负值说明越调越偏。',
    formula: 'FVA = 基线误差 WAPE − 人工调整后 WAPE',
  },
  OTIF: {
    term: 'OTIF',
    zhName: '准时足量交付率',
    plain: '既按承诺交期、又按完整数量交付给客户的订单占比，是衡量履约口碑的核心北极星指标。',
    formula: 'OTIF = 准时且足量交付订单数 ÷ 总到期订单数',
  },
  DOS: {
    term: 'DOS',
    zhName: '库存可售天数',
    plain: '当前仓库现货按最近日均出货速度还能卖多少天；过低易断货，过高会压资金或临期。',
    formula: 'DOS = 当前可用现货 ÷ 日均预测需求',
  },
  MOQ: {
    term: 'MOQ',
    zhName: '最小起订 / 起产量',
    plain: '单次开线生产或向供应商采购的最小批量门槛，避免碎单导致频繁换模清洗与开机损耗。',
  },
  ATP: {
    term: 'ATP',
    zhName: '可承诺交付量',
    plain: '扣除安全库存和已被已有实单占用的数量后，当前能立刻承诺给新客户发货的可用量。',
    formula: 'ATP = 可用现货 + 在排计划产出 − 已承诺订单 − 安全库存',
  },
  'CP-SAT': {
    term: 'CP-SAT',
    zhName: '约束规划精确求解器',
    plain: 'Google OR-Tools 工业级数学优化引擎，同时统筹交期、产线产能、共享模具与换线清洗约束，自动找出最优排程。',
  },
  MTTR: {
    term: 'MTTR',
    zhName: '平均故障修复时间',
    plain: '设备突发停机后，从现场报修到恢复正常开机平均需要的维修时长，用于停机分级推演。',
  },
  Pegging: {
    term: 'Pegging',
    zhName: '供需追溯绑定',
    plain: '将每一张车间生产工单与背后的客户实单或预测需求一一对应，一眼看清“这张单为谁而产”。',
  },
  RCCP: {
    term: 'RCCP',
    zhName: '粗能力计划',
    plain: '按周或按月汇总未来总需求与各车间有效产能，提前识别瓶颈产线并决策是否加班或委外。',
  },
  WIP: {
    term: 'WIP',
    zhName: '在制品',
    plain: '已经领料上线、正在车间生产或待检放行、尚未转为可发成品现货的半成品与在制工单。',
  },
  CIP: {
    term: 'CIP',
    zhName: '原位深度清洗',
    plain: '同产线切换过敏原、口味或颜色时，无需拆机执行的强制管道/设备清洗时间窗，保障食品安全与质量合规。',
  },
  QMS: {
    term: 'QMS',
    zhName: '质量管理系统',
    plain: '负责来料检验、成品微生物/老化放行门禁及不合格批次的质量隔离管控，未放行批次不可发货。',
  },
};

export interface TermTipProps {
  term: keyof typeof TERM_GLOSSARY | string;
  label?: string;
  className?: string;
}

export function TermTip({ term, label, className = '' }: TermTipProps) {
  const key = String(term || '').trim();
  const entry =
    TERM_GLOSSARY[key] ||
    TERM_GLOSSARY[key.toUpperCase()] ||
    Object.values(TERM_GLOSSARY).find((e) => e.term.toLowerCase() === key.toLowerCase());

  const triggerRef = useRef<HTMLSpanElement | null>(null);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ left: number; top: number; placeBelow: boolean }>({
    left: 0,
    top: 0,
    placeBelow: false,
  });

  const handleOpen = useCallback(() => {
    const el = triggerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const popW = 264;
    const vw = typeof window !== 'undefined' ? window.innerWidth : 1280;
    const centerLeft = rect.left + rect.width / 2 - popW / 2;
    const clampedLeft = Math.max(12, Math.min(vw - popW - 12, centerLeft));
    const placeBelow = rect.top < 140;
    setPos({
      left: Math.round(clampedLeft),
      top: Math.round(placeBelow ? rect.bottom + 8 : rect.top - 8),
      placeBelow,
    });
    setOpen(true);
  }, []);

  const handleClose = useCallback(() => setOpen(false), []);

  const display = label ?? key;
  if (!entry) {
    return <span className={className}>{display}</span>;
  }

  return (
    <span
      ref={triggerRef}
      className={`term-tip ${className}`.trim()}
      tabIndex={0}
      role="note"
      aria-label={`${entry.term}（${entry.zhName}）：${entry.plain}`}
      data-term-tip={entry.term}
      onMouseEnter={handleOpen}
      onMouseLeave={handleClose}
      onFocus={handleOpen}
      onBlur={handleClose}
      onMouseDown={(e) => e.stopPropagation()}
      onClick={(e) => {
        e.stopPropagation();
        e.preventDefault();
        if (open) handleClose();
        else handleOpen();
      }}
    >
      <span className="term-tip-label">{display}</span>
      <span
        className="term-tip-q"
        aria-hidden="true"
        onMouseDown={(e) => e.stopPropagation()}
        onClick={(e) => {
          e.stopPropagation();
          e.preventDefault();
          if (open) handleClose();
          else handleOpen();
        }}
      >?</span>
      {open && typeof document !== 'undefined' && createPortal(
        <span
          className={`term-tip-popover is-portal ${pos.placeBelow ? 'is-below' : 'is-above'}`}
          role="tooltip"
          style={{
            left: `${pos.left}px`,
            top: `${pos.top}px`,
          }}
        >
          <strong className="term-tip-title">
            {entry.term} · {entry.zhName}
          </strong>
          <span className="term-tip-plain">{entry.plain}</span>
          {entry.formula && <span className="term-tip-formula">口径：{entry.formula}</span>}
        </span>,
        document.body,
      )}
    </span>
  );
}

export default TermTip;
