"""买前尽调 · 推荐引擎。

输入：品类 + 预算 + 「最在乎 / 最不在乎」维度
输出：定位卡、型号矩阵、行情卡、避雷卡、取舍推荐（首选 / 省钱选 / 加钱选）

实时行情：apply_live_prices() 把元宝搜索抽出的「线索价」反哺系统——
可信的价格带会修正打分用的基准价与预算判定，不可信的仅作展示。
"""
from __future__ import annotations

from statistics import median

from .catalog import CATEGORIES, DIMENSION_LABELS
from .price_extractor import _norm, extract_live_prices, summarize_clues


def detect_category(query: str) -> str | None:
    q = (query or "").lower()
    best_key, best_hits = None, 0
    for key, cat in CATEGORIES.items():
        hits = sum(1 for kw in cat["keywords"] if kw.lower() in q)
        if hits > best_hits:
            best_key, best_hits = key, hits
    return best_key


def _normalize(value: float, low: float, high: float) -> float:
    if high <= low:
        return 1.0
    return max(0.0, min(1.0, (value - low) / (high - low)))


def _money(value: float) -> str:
    return f"¥{int(round(value)):,}"


def _model_dict(model: dict, category: dict) -> dict:
    return {
        "id": model["id"],
        "name": model["name"],
        "aliases": list(model.get("aliases", [])),
        "price_used": list(model["price_used"]),
        "price_new": model["price_new"],
        "weight_g": model["weight_g"],
        "scores": dict(model["scores"]),
        "pros": list(model["pros"]),
        "cons": list(model["cons"]),
        "pitfalls": list(model["pitfalls"]),
        "dimensions": category["dimensions"],
    }


def _effective_range(model: dict) -> tuple[float, float]:
    """预算判定 / 展示用的有效价带：可信的实时线索优先，否则精选参考价。"""
    live = model.get("live_band")
    if live and live.get("reliable"):
        return float(live["low"]), float(live["high"])
    return float(model["price_used"][0]), float(model["price_used"][1])


def _score(models: list[dict], dims: list[str], care: list[str], ignore: list[str]) -> None:
    """归一化 + 加权打分（价格基准使用 mid_price，可能是实时线索价）。原地更新。"""
    mid_prices = [m["mid_price"] for m in models]
    weights_g = [m["weight_g"] for m in models]
    min_price, max_price = min(mid_prices), max(mid_prices)
    min_weight, max_weight = min(weights_g), max(weights_g)

    for model in models:
        model["attrs"] = {
            "price": 1 - _normalize(model["mid_price"], min_price, max_price),
            "portability": 1 - _normalize(model["weight_g"], min_weight, max_weight),
        }
        for key, value in model["scores"].items():
            model["attrs"][key] = value / 10.0

    base_weights = {d: 1.0 for d in dims}
    for d in care:
        if d in base_weights:
            base_weights[d] = 2.5
    for d in ignore:
        if d in base_weights:
            base_weights[d] = 0.15

    for model in models:
        total_w = sum(base_weights[d] for d in dims)
        score = sum(base_weights[d] * model["attrs"].get(d, 0.5) for d in dims) / max(total_w, 1e-9)
        model["score"] = round(score * 10, 1)


def _recommend(models: list[dict], dims: list[str], care: list[str], ignore: list[str]) -> tuple[list[dict], list[dict]]:
    ranked = sorted(models, key=lambda m: m["score"], reverse=True)
    primary = ranked[0]

    cheaper_pool = [
        m for m in ranked
        if m["mid_price"] < primary["mid_price"] - 100 and m["id"] != primary["id"]
    ]
    save = cheaper_pool[0] if cheaper_pool else None

    expensive_pool = [m for m in ranked if m["mid_price"] > primary["mid_price"]]
    if expensive_pool:
        upgrade = max(expensive_pool, key=lambda m: m["score"])
        upgrade_label = "加钱选"
    else:
        alternative = [m for m in ranked if m["id"] != primary["id"]]
        upgrade = max(alternative, key=lambda m: m["scores"].get("performance", 0)) if alternative else None
        upgrade_label = "进阶选"

    care_labels = [DIMENSION_LABELS[d] for d in care if d in dims]
    ignore_labels = [DIMENSION_LABELS[d] for d in ignore if d in dims]
    weight_text = (
        f"你在乎：{'、'.join(care_labels) or '无'}；"
        f"不在乎：{'、'.join(ignore_labels) or '无'}。"
    )

    def build_reason(model: dict, role: str) -> str:
        parts = [f"按你的权重计算，综合得分 {model['score']}/10。{weight_text}"]
        if role == "primary":
            parts.append(f"它在 {model['name']} 这一档里最贴合你的需求。")
        elif role == "save":
            diff = primary["mid_price"] - model["mid_price"]
            if diff > 0:
                parts.append(f"比首选便宜约 {_money(diff)}，适合把预算压到最低。")
            else:
                parts.append("是预算内更稳妥的选择。")
        else:
            diff = model["mid_price"] - primary["mid_price"]
            if diff > 0:
                parts.append(f"比首选贵约 {_money(diff)}，换来的是：{'、'.join(model['pros'][:2])}。")
            else:
                parts.append(f"它的强项是：{'、'.join(model['pros'][:2])}。")
            if model["score"] < primary["score"] - 0.3:
                parts.append(
                    f"但综合分 {model['score']} 低于首选 {primary['score']}——"
                    f"只有当你更看重这些强项、愿意牺牲其他维度时才值得考虑。"
                )
        return "".join(parts)

    recommendations = []
    used_ids: set[str] = set()
    for role, model in (("primary", primary), ("save", save), ("upgrade", upgrade)):
        if model is None or model["id"] in used_ids:
            continue
        used_ids.add(model["id"])
        label = {"primary": "首选", "save": "省钱选", "upgrade": upgrade_label}[role]
        recommendations.append({
            "role": role,
            "label": label,
            "model": model,
            "reason": build_reason(model, role),
        })

    why_not = []
    for model in ranked:
        if model["id"] == primary["id"]:
            continue
        diff = model["mid_price"] - primary["mid_price"]
        direction = f"贵约 {_money(diff)}" if diff > 0 else f"便宜约 {_money(-diff)}"
        why_not.append({
            "model": model["name"],
            "text": (
                f"{model['name']}：比首选{direction}，优势是「{'、'.join(model['pros'][:2])}」；"
                f"但短板「{'、'.join(model['cons'][:1])}」会把综合分拉下来，所以在你的权重下排在后面。"
            ),
        })
    return recommendations, why_not


def _select_by_budget(models: list[dict], budget_min: int | None,
                      budget_max: int | None) -> list[dict]:
    """按有效价带（可信实时线索优先）筛选预算内的机型。"""
    selected = []
    for model in models:
        low, high = _effective_range(model)
        if budget_max and low > budget_max:
            continue
        if budget_min and high < budget_min:
            continue
        selected.append(model)
    return selected


def _budget_note(selected_count: int, budget_min: int | None,
                 budget_max: int | None) -> str:
    if selected_count or not (budget_min or budget_max):
        return ""
    return "预算内没有完全匹配的机型，以下为相邻价位参考。"


def _positioning_note(selected_count: int, total: int, budget_min: int | None,
                      budget_max: int | None) -> str:
    """定位卡的预算标注：品类价带是固定文案，这里补一句本次预算的覆盖情况。"""
    if not (budget_min or budget_max):
        return ""
    if budget_min and budget_max:
        span = f"你设的预算 ¥{budget_min:,}–{budget_max:,}"
    elif budget_min:
        span = f"你设的预算下限 ¥{budget_min:,}"
    else:
        span = f"你设的预算上限 ¥{budget_max:,}"
    if selected_count:
        return f"{span}：本次 {selected_count}/{total} 款机型落在该区间。"
    return f"{span}：本档没有机型完全落在该区间，以下按相邻价位给参考。"


def _matrix_rows(models: list[dict], primary: dict) -> list[dict]:
    return [
        {
            "name": m["name"],
            "price_used": m["price_used"],
            # 展示用价带：与行情卡、预算判定同源（可信实时线索优先）
            "price_eff": [round(v) for v in _effective_range(m)],
            "price_source": m.get("price_source", "curated"),
            "weight_g": m["weight_g"],
            "score": m["score"],
            "cons": m["cons"][0],
            "pros": m["pros"][:2],
            "is_primary": m["id"] == primary["id"],
        }
        for m in models
    ]


def _market_rows(models: list[dict], budget_min: int | None, budget_max: int | None) -> list[dict]:
    rows = []
    for model in models:
        mid = model["mid_price"]
        eff_low, eff_high = _effective_range(model)
        live = model.get("live_band")
        # 折价率下限保护：实时二手价高于当年新品时，折价为 0 而不是负数
        depreciation = 0.0
        if model["price_new"]:
            depreciation = round(max(0.0, 1 - mid / model["price_new"]), 2)
        rows.append({
            "name": model["name"],
            "used_low": model["price_used"][0],
            "used_high": model["price_used"][1],
            "eff_low": eff_low,
            "eff_high": eff_high,
            "new_price": model["price_new"],
            "depreciation": depreciation,
            "budget_status": _budget_status([eff_low, eff_high], budget_min, budget_max),
            "price_source": model.get("price_source", "curated"),
            "live": live,
        })
    return rows


def advise(
    query: str,
    budget_min: int | None = None,
    budget_max: int | None = None,
    care: list[str] | None = None,
    ignore: list[str] | None = None,
) -> dict:
    care = [d for d in (care or []) if d in DIMENSION_LABELS]
    ignore = [d for d in (ignore or []) if d in DIMENSION_LABELS]

    category_key = detect_category(query)
    if not category_key:
        raise ValueError(
            f"暂时只支持：{' / '.join(c['name'] for c in CATEGORIES.values())}（其他品类可用「自由检索」模式）"
        )
    category = CATEGORIES[category_key]
    dims = category["dimensions"]

    models_all = [_model_dict(m, category) for m in category["models"]]
    total_models = len(models_all)
    for model in models_all:
        model["mid_price"] = (model["price_used"][0] + model["price_used"][1]) / 2
        model["price_source"] = "curated"

    # ---- 预算筛选（首轮：按精选价带；实时价修正后 apply_live_prices 会再筛一次）----
    # selected 里的元素与 models_all 共享同一批 dict 对象：后续实时价修正写回时，
    # 两边都能看到 live_band，前端从全量重筛时数据才是完整的。
    selected = _select_by_budget(models_all, budget_min, budget_max)
    selected_count = len(selected)
    if not selected:
        selected = list(models_all)
    models = selected

    _score(models, dims, care, ignore)
    ranked = sorted(models, key=lambda m: m["score"], reverse=True)
    recommendations, why_not = _recommend(models, dims, care, ignore)
    primary = ranked[0]

    return {
        "query": query,
        "category": {
            "key": category_key,
            "name": category["name"],
            "positioning": category["positioning"],
            "positioning_note": _positioning_note(
                selected_count, total_models, budget_min, budget_max
            ),
            "suitable": category["suitable"],
            "unsuitable": category["unsuitable"],
            "dimensions": [
                {"key": d, "label": DIMENSION_LABELS[d]} for d in dims
            ],
        },
        "budget": {
            "min": budget_min,
            "max": budget_max,
            "note": _budget_note(selected_count, budget_min, budget_max),
        },
        "models": models,
        # 全量机型：前端调整预算时据此重筛，避免「先窄后宽」丢机型
        "models_all": models_all,
        "matrix": _matrix_rows(models, primary),
        "market": _market_rows(models, budget_min, budget_max),
        "avoidance": {
            "items": [
                {"model": model["name"], "pitfalls": model["pitfalls"]}
                for model in models
            ],
            "inspection": category["inspection"],
            "market_note": category["market_note"],
        },
        "recommendations": recommendations,
        "why_not": why_not,
        "weights": {"care": care, "ignore": ignore},
        "meta": {
            "mock": True,
            "data_note": "演示数据：价格为示意，实际以实时检索与面交验机为准。",
            "total_models": total_models,
        },
    }


def apply_live_prices(result: dict, evidence: list[dict],
                      budget_min: int | None, budget_max: int | None) -> dict:
    """把实时线索价反哺进报告：可信价格带修正打分基准与预算判定。

    evidence 里可能带 snapshot_band（来自价格快照，未重新检索）：
    这类条目直接复用快照价格带，不再从 items 重新抽取。
    """
    category = CATEGORIES[result["category"]["key"]]
    dims = [d["key"] for d in result["category"]["dimensions"]]
    care = result["weights"]["care"]
    ignore = result["weights"]["ignore"]
    plausible = tuple(category["price_plausible"])

    evidence_by_model = {e["model"]: e for e in evidence or []}
    live_applied = 0
    from_snapshot = 0
    for model in result["models"]:
        entry = evidence_by_model.get(model["name"]) or {}
        # 快照命中：直接复用上次的价格带，省一次抽取与一次检索
        snap_band = entry.get("snapshot_band")
        if snap_band is not None:
            model["live_prices"] = []
            model["live_band"] = snap_band
            model["price_snapshot_age_hours"] = entry.get("cache_age_hours")
            model["price_sources"] = entry.get("snapshot_sources", [])
            if snap_band.get("reliable"):
                model["mid_price"] = float(snap_band["median"])
                model["price_source"] = "snapshot"
                live_applied += 1
                from_snapshot += 1
            else:
                model["price_source"] = model.get("price_source", "curated")
            continue

        # 跨型号隔离：其他所有型号（含发现池）的别名都视为「别人家」
        others = set()
        for m in category["models"]:
            if m["id"] == model["id"]:
                continue
            others.add(_norm(m["name"]))
            others.update(_norm(a) for a in m.get("aliases", []))
        for pooled in category.get("discover_pool", []):
            if pooled["name"] != model["name"]:
                others.add(_norm(pooled["name"]))
                others.update(_norm(a) for a in pooled.get("aliases", []))
        clues = extract_live_prices(
            model, entry.get("items", []), plausible, other_aliases=others
        )
        band = summarize_clues(clues)
        model["live_prices"] = clues
        model["live_band"] = band
        if band and band.get("reliable"):
            model["mid_price"] = float(band["median"])
            model["price_source"] = "live"
            live_applied += 1
        else:
            model["price_source"] = model.get("price_source", "curated")

    # 用修正后的基准价重新归一化、打分、重建推荐与行情
    _score(result["models"], dims, care, ignore)
    ranked = sorted(result["models"], key=lambda m: m["score"], reverse=True)
    result["recommendations"], result["why_not"] = _recommend(
        result["models"], dims, care, ignore
    )
    result["matrix"] = _matrix_rows(result["models"], ranked[0])
    result["market"] = _market_rows(result["models"], budget_min, budget_max)
    result["meta"]["live_market_applied"] = live_applied
    result["meta"]["from_snapshot"] = from_snapshot

    # 实时价修正后重新判定预算：修正后的价带可能落入/离开预算区间
    # （首轮筛选用的是精选价，若此处不重判，会出现「提示无匹配但实际有匹配」）
    total_models = len(CATEGORIES[result["category"]["key"]]["models"])
    rescored = _select_by_budget(result["models"], budget_min, budget_max)
    in_budget_count = len(rescored)
    result["budget"]["note"] = _budget_note(in_budget_count, budget_min, budget_max)
    result["category"]["positioning_note"] = _positioning_note(
        in_budget_count, total_models, budget_min, budget_max
    )
    return result


def _budget_status(price_range: list[float], budget_min: int | None, budget_max: int | None) -> str:
    low, high = price_range
    if budget_max and low > budget_max:
        return "略超预算"
    if budget_min and high < budget_min:
        return "低于预算"
    return "预算内"
