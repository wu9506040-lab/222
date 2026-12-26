"""纯数学本地语义向量与同义词分词原语（L2 core，零业务/数据库依赖）。"""

from __future__ import annotations

import hashlib
import math
import re

# 制造业同义词归并簇：解决“转产↔换线”“交叉污染↔过敏原”“卖断↔断货”等语义召回痛点
_SYNONYM_GROUPS: list[tuple[str, tuple[str, ...]]] = [
    ("换线", ("换线", "转产", "切换", "换产", "洗线", "清线", "cip", "CIP", "深度清洗")),
    ("过敏原", ("过敏原", "交叉污染", "坚果", "花生", "杏仁", "核桃", "乳制品", "奶")),
    ("断货", ("断货", "缺货", "卖断", "售罄", "断供", "缺料", "齐套")),
    ("加班", ("加班", "夜班", "扩能", "延时", "双班", "两班倒")),
    ("外协", ("外协", "代工", "委外", "外包")),
    ("冻结", ("冻结", "锁单", "锁定", "不可重排", "不重排")),
    ("礼盒", ("礼盒", "大红盒", "年货装", "送礼", "组合装")),
    ("退货", ("退货", "红冲", "拒收", "负销量", "逆向")),
    ("预测", ("预测", "基线", "销量", "wape", "fva", "误差", "准确")),
    ("产能", ("产能", "负荷", "节拍", "工时", "瓶颈", "排产", "排程")),
]

_SYNONYM_LOOKUP: dict[str, str] = {}
for _canon, _syns in _SYNONYM_GROUPS:
    for _s in _syns:
        _SYNONYM_LOOKUP[_s.lower()] = _canon


def _tokenize(text: str) -> list[str]:
    """中英混合分词（中文 2-gram + 制造领域同义词归一化 + 英文/数字词元），零外部依赖。"""
    raw = (text or "").strip().lower()
    if not raw:
        return []
    tokens: list[str] = []
    for syn, canon in _SYNONYM_LOOKUP.items():
        if syn in raw:
            tokens.append(f"__syn_{canon}")
    tokens.extend(re.findall(r"[a-z0-9][a-z0-9_-]{1,20}", raw))
    for seg in re.findall(r"[\u4e00-\u9fff]+", raw):
        if len(seg) == 1:
            tokens.append(seg)
        else:
            for i in range(len(seg) - 1):
                tokens.append(seg[i : i + 2])
    return tokens


def compute_local_embedding(text: str, *, dim: int = 64) -> list[float]:
    """确定性轻量语义向量（同义词概念锚点 + 特征哈希投影 + L2 归一化），SQLite/PG 离线可用。"""
    vec = [0.0] * dim
    toks = _tokenize(text)
    if not toks:
        return vec
    for tok in toks:
        weight = 2.5 if tok.startswith("__syn_") else 1.0
        h = int(hashlib.md5(tok.encode("utf-8")).hexdigest()[:8], 16)
        idx = h % dim
        sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 4) for v in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(sum(x * y for x, y in zip(a, b)))
