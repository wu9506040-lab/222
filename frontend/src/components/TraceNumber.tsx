import type { ReactNode } from 'react';
import { useTrace } from './TraceContext';

interface TraceNumberProps {
  traceRef: string;
  children: ReactNode;
  title?: string;
  className?: string;
}

/**
 * 可点击白盒公式链数字包装器：悬停提示、轻虚线强调，点击打开全局 TraceDrawer 钻取公式与约束。
 */
export default function TraceNumber({ traceRef, children, title, className }: TraceNumberProps) {
  const { openTrace } = useTrace();
  return (
    <button
      type="button"
      data-trace-ref={traceRef}
      title={title || '点击查看白盒公式链与上游依据'}
      className={className}
      onClick={(e) => {
        e.stopPropagation();
        openTrace(traceRef);
      }}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 3,
        padding: 0,
        margin: 0,
        background: 'transparent',
        border: 'none',
        borderBottom: '1px dashed rgba(37, 99, 235, 0.55)',
        color: 'inherit',
        font: 'inherit',
        cursor: 'pointer',
        textAlign: 'inherit',
      }}
    >
      {children}
    </button>
  );
}
