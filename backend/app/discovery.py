"""搜索发现：预算超出精选机型库时，主动检索「这个价位能买到什么」。

与决策卡模式的分工：
- 决策卡：精选机型库（人工校对）→ 规则打分 → 综合推荐，稳定可复现；
- 搜索发现：直接搜真实行情页，抽出「型号 + 价格」候选，**只列价格不打分**。

为什么不打分：机型来自搜索，缺重量、评分、通病等参数；用模型补参数会让
「同一输入今天明天算出不同分数」，违反项目「打分用规则，不用模型」的原则。
所以发现结果只做价格与来源的陈列，把判断权交回用户。

价格抽取沿用句级归因思路：价格必须与型号名在同一子句里才认领，避免把
「页面里别人的价格」错配给当前型号。
"""
from __future__ import annotations

import re
from typing import Optional

# 型号名的粗粒度识别：品牌词 + 后续型号串（字母数字与常见型号符号）
_BRAND_WORDS = [
    "索尼", "Sony", "SONY", "华为", "HUAWEI", "华为", "小米", "Xiaomi", "红米", "Redmi",
    "漫步者", "Edifier", "Bose", "BOSE", "森海塞尔", "Sennheiser", "铁三角", "Audio-Technica",
    "AKG", "拜雅", "Beyerdynamic", "苹果", "Apple", "AirPods", "Beats", "三星", "Samsung",
    "飞利浦", "Philips", "JBL", "倍思", "Baseus", "水月雨", "籁特易耳", "瓷音未来",
    "声阔", "Anker", "Soundcore", "OPPO", "vivo", "realme", "荣耀", "HONOR",
    "佳能", "Canon", "尼康", "Nikon", "富士", "Fujifilm", "松下", "Panasonic",
    "联想", "Lenovo", "戴尔", "Dell", "惠普", "HP", "华硕", "ASUS", "宏碁", "Acer",
    "ThinkPad", "MacBook", "iPad", "iPhone", "Galaxy", "MatePad", "Mate", "Pura",
]

# 型号主体：字母数字组合，允许 - 和 空格（如 WI-C100、FreeLace Pro 2、WH-1000XM5）
_MODEL_CORE = r"[A-Za-z0-9][A-Za-z0-9\-\+\s]{1,24}"

_CLAUSE_SPLIT_RE = re.compile(r"[，,。！？!?；;\n、|]")
_CNY_SYMBOL_RE = re.compile(r"[¥￥]\s*(\d{1,3}(?:,\d{3})*|\d{1,6})(?:\.\d+)?")
_CNY_UNIT_RE = re.compile(r"(\d{1,3}(?:,\d{3})*|\d{1,6}(?:\.\d+)?)\s*(?:元|块)")

# 明显不是型号的词，避免抽出「二手」「推荐」之类
_STOP_TOKENS = {
    "二手", "推荐", "全新", "价格", "参考价", "行情", "京东", "淘宝", "闲鱼", "包邮",
    "蓝牙", "耳机", "降噪", "无线", "有线", "入耳", "头戴", "挂脖", "骨传导",
    "预算", "价位", "成色", "九成新", "95新", "99新", "8成新", "国行", "港版",
}


def _clauses(text: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT_RE.split(text or "") if c.strip()]


def _extract_cny(clause: str) -> list[int]:
    """从单个子句提取人民币价格，向下取整到元。"""
    out: list[int] = []
    for m in _CNY_SYMBOL_RE.finditer(clause):
        out.append(int(float(m.group(1).replace(",", ""))))
    for m in _CNY_UNIT_RE.finditer(clause):
        out.append(int(float(m.group(1).replace(",", ""))))
    return out


def _find_models(clause: str) -> list[tuple[str, int]]:
    """在一个子句里找「品牌 + 型号」候选，返回 [(名称, 起始位置)]。

    位置用于价格归因：取型号之后最近的价格，避免把前一个型号的价格配给后一个。
    """
    found: list[tuple[str, int]] = []
    for brand in _BRAND_WORDS:
        start = 0
        while True:
            idx = clause.find(brand, start)
            if idx < 0:
                break
            start = idx + len(brand)
            tail = clause[idx + len(brand):]
            m = re.match(r"\s*(" + _MODEL_CORE + r")", tail)
            if not m:
                continue
            core = m.group(1).strip()
            # 遇到下一个品牌词就截断，避免「W280NB Pro Beats Flex」这种粘连
            cut = len(core)
            for other in _BRAND_WORDS:
                pos = core.find(other)
                if 0 < pos < cut:
                    cut = pos
            core = core[:cut].strip()
            # 再按明显的中文/标点边界截断
            core = re.split(r"[，,。！？!?；;、|（(）)\[\]【】]", core)[0].strip()
            core = re.split(r"\s{2,}", core)[0].strip()
            core = core.strip("的了个和与及")
            if not core or core in _STOP_TOKENS:
                continue
            if len(core) > 26:
                continue
            # 纯中文且很短（如「耳机」）不算型号
            if re.fullmatch(r"[\u4e00-\u9fa5]{1,2}", core):
                continue
            name = f"{brand} {core}".replace("  ", " ").strip()
            if name not in [f[0] for f in found]:
                found.append((name, idx))
    found.sort(key=lambda x: x[1])
    return found


def _extract_cny_with_pos(clause: str) -> list[tuple[int, int]]:
    """从单个子句提取人民币价格，返回 [(价格, 起始位置)]，按位置排序。"""
    out: list[tuple[int, int]] = []
    for m in _CNY_SYMBOL_RE.finditer(clause):
        out.append((int(float(m.group(1).replace(",", ""))), m.start()))
    for m in _CNY_UNIT_RE.finditer(clause):
        out.append((int(float(m.group(1).replace(",", ""))), m.start()))
    out.sort(key=lambda x: x[1])
    return out


def discover_candidates(
    items: list[dict],
    price_min: int | None,
    price_max: int | None,
    plausible: tuple[float, float] = (10, 100_000),
    max_candidates: int = 12,
) -> list[dict]:
    """从搜索结果里抽出「型号 + 价格」候选，按预算过滤。

    归因规则：取该型号之后、下一个型号之前最近的那个价格。
    「索尼 WI-C100 ¥83.9 ... 华为 FreeLace Pro 2 ¥219」不会把 219 配给索尼。
    返回 [{model, price, site, date, url, snippet}]。
    """
    candidates: list[dict] = []
    seen: set[tuple[str, int]] = set()

    for item in items or []:
        text = f"{item.get('title', '')}。{item.get('passage', '')}"
        for clause in _clauses(text):
            priced = [
                (p, pos) for p, pos in _extract_cny_with_pos(clause)
                if plausible[0] <= p <= plausible[1]
            ]
            if not priced:
                continue
            models = _find_models(clause)
            if not models:
                continue
            for i, (model, mpos) in enumerate(models):
                next_pos = models[i + 1][1] if i + 1 < len(models) else len(clause) + 1
                own = [p for p, pos in priced if mpos <= pos < next_pos]
                if not own:
                    continue
                price = own[0]
                if price_max is not None and price > price_max:
                    continue
                if price_min is not None and price < price_min:
                    continue
                key = (model, price)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append({
                    "model": model,
                    "price": price,
                    "site": item.get("site", ""),
                    "date": item.get("date", ""),
                    "url": item.get("url", ""),
                    "snippet": clause.strip()[:120],
                })
                if len(candidates) >= max_candidates:
                    return candidates
    return candidates


def summarize_candidates(candidates: list[dict]) -> dict:
    """按型号聚合：同一型号多条价格时给出区间与来源数。"""
    grouped: dict[str, list[dict]] = {}
    for c in candidates:
        grouped.setdefault(c["model"], []).append(c)

    rows = []
    for model, items in grouped.items():
        prices = sorted(i["price"] for i in items)
        rows.append({
            "model": model,
            "low": prices[0],
            "high": prices[-1],
            "median": prices[len(prices) // 2],
            "count": len(prices),
            "sources": [
                {
                    "price": i["price"],
                    "site": i["site"],
                    "date": i["date"],
                    "url": i["url"],
                    "snippet": i["snippet"],
                }
                for i in items
            ],
        })
    rows.sort(key=lambda r: r["low"])
    return {
        "count": len(rows),
        "models": rows,
        "note": (
            "以下机型来自实时搜索，只有价格与来源，未参与综合评分"
            "（缺重量/评分/通病等参数，且参数一旦由模型补全会破坏可复现性）。"
        ),
    }


def _budget_label(low: int, high: int, price_min: int | None, price_max: int | None) -> str:
    if price_max is not None and low > price_max:
        return "略超预算"
    if price_min is not None and high < price_min:
        return "低于预算"
    return "预算内"


def build_discovery_report(
    category_name: str,
    category_key: str,
    query: str,
    candidates: list[dict],
    price_min: int | None,
    price_max: int | None,
    care: list[str],
    ignore: list[str],
    dimension_labels: dict[str, str],
) -> dict:
    """把搜索发现的结果组织成与决策卡同构的报告（五张卡）。

    与精选决策卡的关键差别：这里**不打综合分**，所以「取舍推荐」卡改成
    「价格分布与选法」——按价格分档给出每组候选，把取舍交给用户。
    """
    summary = summarize_candidates(candidates)
    rows = summary["models"]

    # 02 / 型号矩阵：型号 + 价格带 + 来源数（无重量/评分，如实留空）
    matrix = [
        {
            "name": r["model"],
            "price_eff": [r["low"], r["high"]],
            "price_used": [r["low"], r["high"]],
            "price_source": "discovered",
            "weight_g": None,
            "score": None,
            "cons": "",
            "pros": [],
            "is_primary": False,
            "source_count": r["count"],
        }
        for r in rows
    ]

    # 03 / 行情：每款的来源明细
    market = [
        {
            "name": r["model"],
            "used_low": r["low"],
            "used_high": r["high"],
            "eff_low": r["low"],
            "eff_high": r["high"],
            "new_price": None,
            "depreciation": 0.0,
            "budget_status": _budget_label(r["low"], r["high"], price_min, price_max),
            "price_source": "discovered",
            "live": {
                "low": r["low"], "high": r["high"], "median": r["median"],
                "count": r["count"], "reliable": False,
            },
        }
        for r in rows
    ]

    # 05 / 价格分档：把候选按价位切成三档，给出选法而不是排名
    buckets = []
    if rows:
        lo = min(r["low"] for r in rows)
        hi = max(r["high"] for r in rows)
        span = max(1, hi - lo)
        cuts = [(lo, lo + span / 3), (lo + span / 3, lo + 2 * span / 3), (lo + 2 * span / 3, hi + 1)]
        names = ["低价档", "中价档", "高价档"]
        for (b_lo, b_hi), bname in zip(cuts, names):
            picked = [r for r in rows if b_lo <= r["low"] < b_hi]
            if not picked:
                continue
            buckets.append({
                "label": bname,
                "range": [int(b_lo), int(min(b_hi, hi))],
                "models": [p["model"] for p in picked],
            })

    return {
        "discovery": True,
        "query": query,
        "category": {
            "key": category_key,
            "name": category_name,
            "positioning": (
                f"{category_name}：精选机型库没有覆盖你设的价位，"
                f"以下 {summary['count']} 款来自实时搜索，只提供价格与来源，不做综合评分。"
            ),
            "positioning_note": summary["note"],
            "suitable": "想先看清这个价位到底有哪些真实机型在流通的人。",
            "unsuitable": "需要一份权威结论、或希望工具替你拍板的人。",
            "dimensions": [
                {"key": k, "label": dimension_labels[k]}
                for k in care + ignore if k in dimension_labels
            ],
        },
        "budget": {
            "min": price_min,
            "max": price_max,
            "note": "" if rows else "没有从搜索结果里提取到符合该预算的机型价格。",
        },
        "models": [],
        "matrix": matrix,
        "market": market,
        "avoidance": {
            "items": [],
            "inspection": [
                "搜索来的价格是行情参考，不是当前在售价，下单前务必核对链接原文",
                "同一型号价差大时优先看来源日期，越新越可靠",
                "没有参数对比，形态/佩戴/接口需自己确认",
                "二手耳机注意耳塞卫生、电池衰减、降噪是否失效",
                "优先选能提供购买凭证、支持验货的个人卖家",
                "警惕远低于行情价的链接，多为翻新、缺件或骗局",
            ],
            "market_note": (
                "本页数据来自公开网页搜索，价格随成色、配件、平台波动；"
                "工具不做评分，请结合链接原文自行判断。"
            ),
        },
        "buckets": buckets,
        "recommendations": [],
        "why_not": [],
        "weights": {"care": care, "ignore": ignore},
        "meta": {
            "mock": False,
            "data_note": "发现模式：机型与价格来自实时搜索，未经人工校对，不参与综合评分。",
            "total_models": summary["count"],
            "discovered": True,
        },
    }
