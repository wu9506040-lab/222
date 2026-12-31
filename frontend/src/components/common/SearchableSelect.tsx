import React, { useMemo, useState } from 'react';

export interface SelectOptionItem {
  value: string;
  label: string;
  keywords?: string;
}

export interface SearchableSelectProps {
  options: SelectOptionItem[];
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  ariaLabel?: string;
  width?: number | string;
}

/**
 * U22 长下拉可搜索组件（支持关键词过滤、清空与键盘无障碍操作）。
 */
export const SearchableSelect: React.FC<SearchableSelectProps> = ({
  options,
  value,
  onChange,
  placeholder = '搜索或选择…',
  ariaLabel = '可搜索下拉选择',
  width = 200,
}) => {
  const [open, setOpen] = useState(false);
  const [kw, setKw] = useState('');

  const selectedLabel = useMemo(
    () => options.find((o) => o.value === value)?.label || '',
    [options, value],
  );

  const filtered = useMemo(() => {
    const q = kw.trim().toLowerCase();
    if (!q) return options.slice(0, 60);
    return options
      .filter((o) => `${o.value} ${o.label} ${o.keywords || ''}`.toLowerCase().includes(q))
      .slice(0, 60);
  }, [options, kw]);

  return (
    <div style={{ position: 'relative', width }} data-searchable-select="1">
      <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
        <input
          type="text"
          role="combobox"
          aria-expanded={open}
          aria-label={ariaLabel}
          value={open ? kw : selectedLabel}
          placeholder={placeholder}
          onFocus={() => { setOpen(true); setKw(''); }}
          onBlur={() => window.setTimeout(() => setOpen(false), 160)}
          onChange={(e) => { setKw(e.target.value); setOpen(true); }}
          style={{
            width: '100%',
            padding: '4px 8px',
            fontSize: 12.5,
            borderRadius: 6,
            border: '1px solid #cbd5e1',
            background: '#fff',
          }}
        />
        {value && (
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            aria-label="清空选择"
            onClick={() => { onChange(''); setKw(''); }}
          >
            ×
          </button>
        )}
      </div>
      {open && (
        <div
          role="listbox"
          style={{
            position: 'absolute',
            top: 'calc(100% + 4px)',
            left: 0,
            right: 0,
            maxHeight: 240,
            overflowY: 'auto',
            background: '#fff',
            border: '1px solid #cbd5e1',
            borderRadius: 8,
            boxShadow: '0 10px 24px rgba(15,23,42,0.14)',
            zIndex: 1200,
          }}
        >
          {filtered.map((opt) => (
            <button
              key={opt.value}
              type="button"
              role="option"
              aria-selected={opt.value === value}
              onMouseDown={(e) => {
                e.preventDefault();
                onChange(opt.value);
                setOpen(false);
                setKw('');
              }}
              style={{
                display: 'block',
                width: '100%',
                textAlign: 'left',
                padding: '7px 10px',
                border: 'none',
                background: opt.value === value ? '#eff6ff' : '#fff',
                color: opt.value === value ? '#1d4ed8' : '#0f172a',
                fontSize: 12.5,
                cursor: 'pointer',
              }}
            >
              {opt.label}
            </button>
          ))}
          {filtered.length === 0 && (
            <div style={{ padding: '10px', fontSize: 12, color: '#64748b', textAlign: 'center' }}>
              无匹配选项
            </div>
          )}
        </div>
      )}
    </div>
  );
};
