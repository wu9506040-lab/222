import React, { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';

const RAIL_STORAGE_KEY = 'smf_quickstart_rail_dismissed_v1';

/**
 * U18 (核心任务 ≤3 步) + U25 (新手主路径引导条)
 */
export const QuickStartRail: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const [dismissed, setDismissed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(RAIL_STORAGE_KEY) === '1';
    } catch {
      return false;
    }
  });

  if (dismissed || location.pathname === '/login') return null;

  const steps = [
    { path: '/demand', label: '① 核对需求与产销缺口', match: ['/demand', '/sop'] },
    { path: '/aps', label: '② 排程与齐套校验', match: ['/mps', '/aps', '/inventory'] },
    { path: '/decisions', label: '③ 异常闭环与发布', match: ['/decisions', '/review'] },
  ];

  const dismiss = () => {
    setDismissed(true);
    try {
      window.localStorage.setItem(RAIL_STORAGE_KEY, '1');
    } catch {
      // ignore
    }
  };

  return (
    <div className="ui-quickstart-rail" data-testid="quickstart-rail">
      <div className="ui-quickstart-steps">
        <strong style={{ fontSize: 12, color: '#1e40af' }}>3 步计划主路径：</strong>
        {steps.map((st) => {
          const isCur = st.match.includes(location.pathname);
          return (
            <button
              key={st.path}
              type="button"
              className={`ui-quickstart-step ${isCur ? 'is-current' : ''}`}
              onClick={() => navigate(st.path)}
            >
              {st.label}
            </button>
          );
        })}
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ fontSize: 11.5, color: '#64748b' }}>按 <kbd>Ctrl+K</kbd> 全局搜页面/配置 · 按 <kbd>?</kbd> 看快捷键</span>
        <button type="button" className="btn btn-xs btn-ghost" onClick={dismiss} aria-label="收起主路径引导">
          收起引导
        </button>
      </div>
    </div>
  );
};

/**
 * U23-U24: 全局快捷键与无障碍帮助弹窗（按 ? 键呼出，Esc 关闭）。
 */
export const ShortcutHelpModal: React.FC = () => {
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const inInput =
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable);
      if (e.key === '?' && !inInput && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        setOpen((v) => !v);
      } else if (e.key === 'Escape' && open) {
        setOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open]);

  if (!open) return null;

  const shortcuts = [
    { key: 'Ctrl + K / ⌘ + K', desc: '全局命令面板：秒搜全站页面、配置项、M1–M25 建模、SKU、产线与工单' },
    { key: 'Ctrl + Z / ⌘ + Z', desc: 'APS 排程与沙箱操作一键撤销（回退至上一步历史快照）' },
    { key: '?', desc: '打开 / 关闭本快捷键与术语速查面板' },
    { key: 'Esc', desc: '关闭当前抽屉、弹窗或全局搜索面板' },
    { key: 'Tab / Shift + Tab', desc: '键盘无障碍焦点切换（带高对比蓝色焦点环）' },
  ];

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="快捷键与无障碍操作说明"
      data-testid="shortcut-help-modal"
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(15, 23, 42, 0.55)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 1300,
        padding: 16,
      }}
      onClick={() => setOpen(false)}
    >
      <div
        style={{
          width: '100%',
          maxWidth: 520,
          background: '#fff',
          borderRadius: 12,
          padding: '18px 20px',
          boxShadow: '0 20px 48px rgba(15, 23, 42, 0.25)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <h3 style={{ margin: 0, fontSize: 15 }}>⌨ 快捷键与无障碍速查</h3>
          <button type="button" className="btn btn-xs btn-ghost" onClick={() => setOpen(false)}>关闭 (Esc)</button>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {shortcuts.map((s) => (
            <div
              key={s.key}
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 12,
                padding: '7px 10px',
                borderRadius: 8,
                background: '#f8fafc',
                border: '1px solid #e2e8f0',
                fontSize: 12.5,
              }}
            >
              <kbd style={{ padding: '2px 7px', borderRadius: 4, background: '#e2e8f0', fontWeight: 700, fontSize: 11.5, whiteSpace: 'nowrap' }}>
                {s.key}
              </kbd>
              <span style={{ color: '#334155', flex: 1 }}>{s.desc}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};

export interface UndoStackItem {
  id: string;
  label: string;
  timestamp: string;
}

/**
 * U27: 撤销栈可见徽标（展示最近操作历史并支持一键撤销）。
 */
export const UndoStackBadge: React.FC<{
  stack: UndoStackItem[];
  onUndo: () => void;
  disabled?: boolean;
}> = ({ stack, onUndo, disabled = false }) => {
  const [open, setOpen] = useState(false);
  return (
    <div className="ui-undo-badge" data-testid="undo-stack-badge">
      <button
        type="button"
        className="btn btn-xs btn-soft"
        disabled={disabled || stack.length === 0}
        onClick={onUndo}
        title={stack.length > 0 ? `撤销：${stack[0].label} (Ctrl+Z)` : '当前暂无可撤销操作'}
      >
        ↩ 撤销栈 ({stack.length})
      </button>
      {stack.length > 0 && (
        <button
          type="button"
          className="btn btn-xs btn-ghost"
          aria-label="查看撤销历史"
          onClick={() => setOpen((v) => !v)}
        >
          ▾
        </button>
      )}
      {open && stack.length > 0 && (
        <div className="ui-undo-popover">
          <div style={{ fontSize: 11.5, fontWeight: 700, color: '#334155', marginBottom: 6 }}>
            最近可撤销步骤（按 Ctrl+Z 逐级回退）
          </div>
          {stack.slice(0, 6).map((item, idx) => (
            <div
              key={item.id}
              style={{
                fontSize: 12,
                padding: '5px 6px',
                borderRadius: 6,
                background: idx === 0 ? '#eff6ff' : 'transparent',
                color: '#0f172a',
              }}
            >
              <div>{idx === 0 ? '▸ ' : ''}{item.label}</div>
              <div style={{ fontSize: 11, color: '#64748b' }}>{item.timestamp}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
