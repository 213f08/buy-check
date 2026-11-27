"""自由检索模式：任意关键词 + 价格区间 → 整理后的链接清单。

设计原则：
- 不做品类限定、不做权重打分、不依赖精选目录——元宝搜到什么就整理什么；
- 只做三件事：搜索、从每条结果提取价格线索、按价格区间整理排序；
- 价格提取复用线索抽取器的子句规则（避免把「4500-5000元」「1.2万」读错）；
- 没有识别到价格的结果不丢弃，标记为「未识别价格」排在最后。

外币处理：
- 中文二手场景以人民币为主，外币（$ £ € 等）主要出现在英文导购站；
- 外币按固定参考汇率折算成人民币用于排序，但**单独分区展示**，且不参与
  「价格区间命中」判定——避免把美元价当成人民币价误导用户。
"""
from __future__ import annotations

import re

from .price_extractor import _values_in

# 自由模式没有品类上下文，用一个足够宽的通用区间过滤明显误读（如「10万次」）
GENERIC_PLAUSIBLE = (10, 1_000_000)

# 固定参考汇率（1 外币 = N 人民币）。写死近似值，仅用于排序与参考展示。
# 更新时机：演示前或发布前手工核对一次，不追求实时准确。
FX_TO_CNY = {
    "USD": 7.20,
    "GBP": 9.15,
    "EUR": 7.80,
    "CAD": 5.30,
    "AUD": 4.75,
    "HKD": 0.92,
    "JPY": 0.048,
}

# 币种前缀 → 标准币种码。长前缀必须排在短前缀之前（CA$ 先于 $）。
_CURRENCY_PREFIXES = [
    ("CA$", "CAD"), ("C$", "CAD"),
    ("A$", "AUD"),
    ("US$", "USD"),
    ("HK$", "HKD"), ("HKD", "HKD"),
    ("USD", "USD"), ("GBP", "GBP"), ("EUR", "EUR"), ("CAD", "CAD"),
    ("$", "USD"),
    ("£", "GBP"),
    ("€", "EUR"),
    ("¥", "CNY"), ("￥", "CNY"),
]

# 千分位数字：1,029 / 12,500 / 1.2
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,6}(?:\.\d+)?"

# 外币区间：$1,010 to $1,168 / $780 - $1,080
_FX_RANGE_RE = re.compile(
    r"(CA\$|C\$|A\$|US\$|HK\$|HKD|USD|GBP|EUR|CAD|\$|£|€)\s*(" + _NUM + r")"
    r"\s*(?:-|~|—|–|to|至)\s*"
    r"(?:(?:CA\$|C\$|A\$|US\$|HK\$|HKD|USD|GBP|EUR|CAD|\$|£|€)\s*)?(" + _NUM + r")",
    re.IGNORECASE,
)

# 外币单值：$1,029 / £1,015 / CA$1,500
_FX_SINGLE_RE = re.compile(
    r"(CA\$|C\$|A\$|US\$|HK\$|HKD|USD|GBP|EUR|CAD|\$|£|€)\s*(" + _NUM + r")",
    re.IGNORECASE,
)


def _to_float(raw: str) -> float:
    return float(raw.replace(",", ""))


def _cny(value: float, code: str) -> int:
    return int(round(value * FX_TO_CNY.get(code, 1.0)))


def extract_foreign_prices(text: str, max_prices: int = 4) -> list[dict]:
    """提取外币价格线索，返回 [{code, value, cny}]，按出现顺序。"""
    text = text or ""
    out: list[dict] = []
    seen: set[tuple] = set()

    def push(code: str, value: float) -> None:
        if code not in FX_TO_CNY or value <= 0:
            return
        key = (code, round(value, 2))
        if key in seen:
            return
        seen.add(key)
        out.append({"code": code, "value": value, "cny": _cny(value, code)})

    for m in _FX_RANGE_RE.finditer(text):
        code = _CURRENCY_PREFIXES and next(
            (c for p, c in _CURRENCY_PREFIXES if p.lower() == m.group(1).lower()), "USD"
        )
        push(code, _to_float(m.group(2)))
        push(code, _to_float(m.group(3)))
    for m in _FX_SINGLE_RE.finditer(text):
        code = next(
            (c for p, c in _CURRENCY_PREFIXES if p.lower() == m.group(1).lower()), "USD"
        )
        push(code, _to_float(m.group(2)))
    return out[:max_prices]


# 判断查询是否已经带上「找价格」的意图词
_PRICE_HINT_WORDS = ("价格", "行情", "多少钱", "价位", "报价", "成交", "元")
_SECONDHAND_HINTS = ("二手", "used", "回收", "闲鱼", "转转")


def build_search_query(raw: str) -> str:
    """把用户的自然语言查询改写成更可能命中价格页的检索词。

    只做保守补词：已有价格意图就不动，避免把查询搜窄。
    """
    q = (raw or "").strip()
    if not q:
        return q
    lowered = q.lower()
    extras: list[str] = []
    if not any(w in lowered for w in _PRICE_HINT_WORDS):
        extras.append("价格 行情")
    if not any(w in lowered for w in _SECONDHAND_HINTS):
        extras.append("二手")
    return f"{q} {' '.join(extras)}".strip() if extras else q


def extract_item_prices(text: str, max_prices: int = 4) -> list[int]:
    """从一条结果（标题+摘要）里提取人民币价格线索，升序去重。"""
    values = sorted({
        int(round(v)) for v in _values_in(text or "")
        if GENERIC_PLAUSIBLE[0] <= v <= GENERIC_PLAUSIBLE[1]
    })
    return values[:max_prices]


def organize_items(items: list[dict], price_min: int | None, price_max: int | None) -> list[dict]:
    """给每条结果标注价格线索与区间命中情况。

    price_hit: True=区间内 / False=识别到价格但区间外 / None=未识别到价格
    外币单独标注在 foreign 字段，不参与 price_hit 判定（口径不同，混用会误导）。
    """
    out: list[dict] = []
    for item in items:
        text = f"{item.get('title', '')}。{item.get('passage', '')}"
        prices = extract_item_prices(text)
        foreign = extract_foreign_prices(text)
        if price_min is None and price_max is None:
            hit = None
        elif not prices:
            hit = None
        else:
            hit = any(
                (price_min is None or v >= price_min) and (price_max is None or v <= price_max)
                for v in prices
            )
        out.append({**item, "prices": prices, "foreign": foreign, "price_hit": hit})
    return out


def sort_items(items: list[dict], mode: str) -> list[dict]:
    """排序：relevance 保持接口原序；price_asc / price_desc 把无价格者排最后。"""
    if mode not in ("price_asc", "price_desc"):
        return items

    def key(item: dict):
        if item["prices"]:
            return item["prices"][0]
        # 只有外币的条目，用折算后的人民币参与排序，但仍排在人民币之后
        if item.get("foreign"):
            return max(f["cny"] for f in item["foreign"])
        return None

    has_price = [it for it in items if key(it) is not None]
    no_price = [it for it in items if key(it) is None]
    has_price.sort(key=key, reverse=(mode == "price_desc"))
    return has_price + no_price
