"""价格快照仓库：把实时检索到的行情落盘，按天/周刷新。

为什么需要它：
- 原实现每次请求都对每个机型发一次搜索，额度消耗快（一次报告 3-7 次）；
- SearchCache 只在内存里，进程重启就丢，等于每次重启都要重新烧额度；
- 精选价是人工维护的静态数据，会随时间偏离真实行情。

设计：
- 以「机型 id」为键持久化到 data/price_cache.json；
- 每条记录带 fetched_at，超过 TTL 才算过期；
- 只有过期的机型才发搜索，未过期的直接读盘——额度按 TTL 摊销；
- 额度耗尽或检索失败时，**继续使用过期数据**并在报告里标注「数据日期」，
  而不是退回静态精选价（过期行情仍比人工预估更接近真实）。

TTL 由 PRICE_TTL_HOURS 控制：24 = 每天刷新，168 = 每周刷新。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Optional


class PriceStore:
    """机型价格的持久化快照，带 TTL 与来源信息。"""

    def __init__(self, path: Path, ttl_hours: float = 24.0) -> None:
        self.path = Path(path)
        self.ttl_seconds = float(ttl_hours) * 3600.0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict[str, dict] = self._load()

    # ---- 读写 ----
    def _load(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save(self) -> None:
        try:
            self.path.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass  # 落盘失败不影响本次报告

    # ---- 查询 ----
    def get(self, model_id: str) -> Optional[dict]:
        return self._data.get(model_id)

    def is_fresh(self, model_id: str) -> bool:
        entry = self._data.get(model_id)
        if not entry:
            return False
        fetched = entry.get("fetched_ts") or 0
        return (time.time() - fetched) < self.ttl_seconds

    def fresh_ids(self, model_ids: list[str]) -> set[str]:
        return {mid for mid in model_ids if self.is_fresh(mid)}

    def stale_ids(self, model_ids: list[str]) -> list[str]:
        return [mid for mid in model_ids if not self.is_fresh(mid)]

    def age_hours(self, model_id: str) -> Optional[float]:
        entry = self._data.get(model_id)
        if not entry or not entry.get("fetched_ts"):
            return None
        return round((time.time() - entry["fetched_ts"]) / 3600.0, 1)

    # ---- 写入 ----
    def put(self, model_id: str, band: Optional[dict], sources: list[dict],
            model_name: str = "") -> None:
        """记录一个机型的最新价格带。band 为 None 表示检索了但没抽到可信价。"""
        self._data[model_id] = {
            "model": model_name or model_id,
            "band": band,
            "sources": sources[:5],
            "fetched_ts": time.time(),
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        self._save()

    def touch_failure(self, model_id: str, model_name: str, error: str) -> None:
        """记录一次失败但不覆盖已有价格，供前端提示。"""
        entry = self._data.setdefault(model_id, {"model": model_name or model_id})
        entry["last_error"] = str(error)[:160]
        entry["last_error_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        self._save()

    # ---- 汇总 ----
    def snapshot(self, model_ids: list[str]) -> dict:
        """给报告用的缓存状态摘要。"""
        fresh = self.fresh_ids(model_ids)
        ages = [a for a in (self.age_hours(m) for m in model_ids) if a is not None]
        return {
            "ttl_hours": round(self.ttl_seconds / 3600.0, 1),
            "cached": len([m for m in model_ids if self.get(m)]),
            "fresh": len(fresh),
            "stale": len(model_ids) - len(fresh),
            "oldest_age_hours": max(ages) if ages else None,
            "newest_age_hours": min(ages) if ages else None,
        }

    def clear(self) -> None:
        self._data = {}
        self._save()
