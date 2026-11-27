"""行情证据采集：为每个候选机型发起元宝搜索，抓取「二手价格/行情」线索。

设计要点：
- Mock 模式下返回空列表（报告由 catalog 精选数据生成）；
- Live 模式下每条线索带 URL / 站点 / 日期 / 抓取时间，前端可点回原文；
- 查询结果带 TTL 缓存（相同机型 1 小时内不重复扣额度）；
- 单个机型检索失败只标记该机型，不拖垮整份报告（降级策略）。
"""
from __future__ import annotations

import hashlib
import time
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from .yuanbao_client import SearchPage, YuanbaoSearchClient

if TYPE_CHECKING:
    from .price_store import PriceStore


class SearchCache:
    """极简 TTL 缓存：key = query 的 sha256。"""

    def __init__(self, ttl_seconds: int = 3600) -> None:
        self.ttl = ttl_seconds
        self._data: dict[str, tuple[float, list[SearchPage]]] = {}

    @staticmethod
    def key(query: str) -> str:
        return hashlib.sha256(query.strip().encode("utf-8")).hexdigest()

    def get(self, key: str) -> Optional[list[SearchPage]]:
        item = self._data.get(key)
        if not item:
            return None
        expires_at, pages = item
        if time.time() > expires_at:
            self._data.pop(key, None)
            return None
        return pages

    def put(self, key: str, pages: list[SearchPage]) -> None:
        self._data[key] = (time.time() + self.ttl, pages)


def build_price_query(model_name: str) -> str:
    """构造行情检索词。

    实测差异很大：
    - 「{机型} 二手 价格 行情」→ 常命中典当行/回收站的泛化档位表，
      价格是「旗舰头戴 900-3220」这种品类区间，不是该机型的真实价；
    - 「{机型} 二手 闲鱼 价格」/「{机型} 二手 转手 价格 元」→ 更容易命中
      真实成交帖与行情文。
    所以优先带平台词与口语词。
    """
    return f"{model_name} 二手 闲鱼 转手 价格 元"


def collect_price_evidence(
    models: list[dict],
    client: YuanbaoSearchClient,
    cache: Optional[SearchCache] = None,
    store: Optional["PriceStore"] = None,
) -> tuple[list[dict], int]:
    """为每个机型采集行情证据。返回 (evidence, 实际发起的搜索次数)。

    传入 store 时按 TTL 摊销：只检索过期的机型，未过期的直接用快照里的价格带，
    这样「每天/每周刷新一次」只需付一次额度，而不是每次请求都全量搜。
    """
    if client.mock:
        return [], 0

    evidence: list[dict] = []
    searches = 0
    for model in models:
        model_id = model.get("id") or model["name"]
        entry: dict = {
            "model": model["name"],
            "model_id": model_id,
            "query": build_price_query(model["name"]),
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "items": [],
        }

        # ---- 快照命中：直接复用上次检索到的价格带，不消耗额度 ----
        if store is not None and store.is_fresh(model_id):
            snap = store.get(model_id) or {}
            band = snap.get("band")
            entry["cached"] = True
            entry["cache_age_hours"] = store.age_hours(model_id)
            entry["snapshot_band"] = band
            entry["snapshot_sources"] = snap.get("sources", [])
            if band:
                entry["band_reused"] = True
            evidence.append(entry)
            continue

        # ---- 过期或未缓存：发一次真实检索 ----
        query = entry["query"]
        key = SearchCache.key(query)
        cached_pages = cache.get(key) if cache else None
        try:
            if cached_pages is None:
                pages = client.search(query, cnt=10)
                searches += 1
                if cache is not None:
                    cache.put(key, pages)
            else:
                pages = cached_pages
                entry["cached"] = True
            entry["items"] = [
                {
                    "title": page.title,
                    "url": page.url,
                    "site": page.site,
                    "date": page.date,
                    "passage": page.passage[:600],
                    "score": page.score,
                    "authority_level": page.authority_level,
                }
                for page in pages[:3]
            ]
        except Exception as exc:  # noqa: BLE001 - 单机型失败不影响整份报告
            entry["error"] = str(exc)[:200]
            if store is not None:
                store.touch_failure(model_id, model["name"], str(exc))
        evidence.append(entry)
    return evidence, searches
