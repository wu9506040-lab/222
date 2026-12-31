import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

/**
 * 极简悬浮解释气泡组件：
 * 替代铺在标题/卡片/图表下面的长段解释与计算公式，让界面保持留白与高级感；
 * 鼠标移到小图标上时通过 Portal 弹出精炼解释卡片，绝不被容器 overflow 裁剪。
 */
export function InfoTip({
  text,
  title,
  maxWidth = 280,
}: {
  text: string;
  title?: string;
  maxWidth?: number;
}) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; left: number; placement: 'top' | 'bottom' }>({
    top: 0,
    left: 0,
    placement: 'top',
  });
  const btnRef = useRef<HTMLSpanElement | null>(null);

  const updatePos = () => {
    const el = btnRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const vw = window.innerWidth;
    const half = maxWidth / 2;
    let left = rect.left + rect.width / 2;
    if (left - half < 12) left = half + 12;
    if (left + half > vw - 12) left = vw - half - 12;
    const preferTop = rect.top > 110;
    setPos({
      top: preferTop ? rect.top - 8 : rect.bottom + 8,
      left,
      placement: preferTop ? 'top' : 'bottom',
    });
  };

  useEffect(() => {
    if (!open) return;
    updatePos();
    const onScroll = () => setOpen(false);
    window.addEventListener('scroll', onScroll, true);
    return () => window.removeEventListener('scroll', onScroll, true);
  }, [open]);

  if (!text) return null;

  return (
    <span
      ref={btnRef}
      tabIndex={0}
      role="button"
      aria-label={title || '指标说明'}
      onMouseEnter={() => {
        updatePos();
        setOpen(true);
      }}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => {
        updatePos();
        setOpen(true);
      }}
      onBlur={() => setOpen(false)}
      onMouseDown={(e) => e.stopPropagation()}
      onClick={(e) => {
        e.stopPropagation();
        e.preventDefault();
        updatePos();
        setOpen((v) => !v);
      }}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        width: 15,
        height: 15,
        borderRadius: '50%',
        border: '1px solid #cbd5e1',
        background: open ? '#eff6ff' : '#f8fafc',
        color: open ? '#2563eb' : '#64748b',
        fontSize: 10,
        fontWeight: 700,
        lineHeight: 1,
        cursor: 'help',
        marginLeft: 5,
        verticalAlign: 'middle',
        flexShrink: 0,
        transition: 'all 0.15s ease',
        userSelect: 'none',
      }}
    >
      ?
      {open &&
        createPortal(
          <div
            style={{
              position: 'fixed',
              top: pos.top,
              left: pos.left,
              transform: pos.placement === 'top' ? 'translate(-50%, -100%)' : 'translate(-50%, 0)',
              zIndex: 'var(--z-popover, 1200)',
              maxWidth,
              width: 'max-content',
              background: '#0f172a',
              color: '#f8fafc',
              borderRadius: 9,
              padding: '8px 11px',
              fontSize: 11.5,
              lineHeight: 1.55,
              boxShadow: '0 10px 28px rgba(15, 23, 42, 0.28)',
              pointerEvents: 'none',
              whiteSpace: 'normal',
              fontWeight: 400,
            }}
          >
            {title && (
              <div style={{ fontWeight: 700, fontSize: 12, color: '#ffffff', marginBottom: 3 }}>
                {title}
              </div>
            )}
            <div style={{ color: '#e2e8f0' }}>{text}</div>
          </div>,
          document.body
        )}
    </span>
  );
}
