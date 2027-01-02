import React, { useState } from 'react';
import type { V2DictionaryTerm } from '../../utils/v2Api';

export function dictTipEntry(dictionary: V2DictionaryTerm[], termCode: string): V2DictionaryTerm | undefined {
  return dictionary.find((t) => t.term_code === termCode);
}

/**
 * 统一业务数据字典 ? 悬停提示：读取 /v2/dictionary/display 当前生效版本。
 * 主界面只展示白话定义；公式与生效版本仅在悬停浮层出现，避免灰色小字堆在主屏。
 */
export function V2DictTip({
  termCode,
  dictionary,
  label,
  children,
}: {
  termCode: string;
  dictionary: V2DictionaryTerm[];
  label?: string;
  children?: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const term = dictTipEntry(dictionary, termCode);
  const tipId = `v2-unified-tip-${termCode}`;
  const title = term?.display_name_zh || label || termCode;
  return (
    <span
      className="v2-dict-tip-wrap v2u-dict-wrap"
      tabIndex={0}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      onBlur={() => setOpen(false)}
      onClick={() => setOpen(true)}
      aria-describedby={open ? tipId : undefined}
      data-testid={`v2-dict-tip-trigger-${termCode}`}
    >
      {children ?? <span className="v2u-dict-label">{title}</span>}
      <span className="v2-dict-tip-mark" aria-hidden="true">?</span>
      {open && (
        <span className="v2-dict-tip v2u-dict-pop" role="tooltip" id={tipId} data-testid="v2-dict-tip">
          <strong>{title}</strong>
          <span>{term?.plain_explanation_zh || '业务数据字典暂未配置该词条白话解释，请到配置中心维护。'}</span>
          {term?.formula_expression ? <span className="v2u-dict-formula">口径：{term.formula_expression}</span> : null}
          {term?.version_no != null ? <span className="v2u-dict-version">当前生效 v{term.version_no}{term.effective_from ? ` · ${term.effective_from}` : ''}</span> : null}
        </span>
      )}
    </span>
  );
}
