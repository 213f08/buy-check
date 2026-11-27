"""买前尽调 · 零依赖服务器（标准库实现，含在线加固）。

用法：
    python server.py            # http://127.0.0.1:8010
    python server.py 8080

内置在线加固（均可通过环境变量调整，见 .env.example）：
- 每 IP 滑动窗口限流（RATE_LIMIT_PER_MIN，默认 20 次/分，仅限 POST 接口）
- 请求体大小上限（MAX_BODY_BYTES，默认 64KB）
- 安全响应头（nosniff / DENY / Referrer-Policy）
- Gzip 响应压缩（>1KB 且客户端支持时）
"""
from __future__ import annotations

import gzip
import json
import os
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from backend.app.advisor import advise, apply_live_prices  # noqa: E402
from backend.app.catalog import CATEGORIES, DIMENSION_LABELS  # noqa: E402
from backend.app.discovery import build_discovery_report, discover_candidates  # noqa: E402
from backend.app.free_search import build_search_query, organize_items, sort_items  # noqa: E402
from backend.app.hardening import SlidingWindowRateLimiter  # noqa: E402
from backend.app.price_store import PriceStore  # noqa: E402
from backend.app.quota import DailyQuota  # noqa: E402
from backend.app.research import SearchCache, collect_price_evidence  # noqa: E402
from backend.app.yuanbao_client import YuanbaoSearchClient, snap_cnt  # noqa: E402

STATIC_DIR = ROOT / "backend" / "app" / "static"
SECURITY_HEADERS = [
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
]


def load_env_file(path: Path) -> None:
    """极简 .env 加载：不覆盖已存在的环境变量。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file(ROOT / ".env")
client = YuanbaoSearchClient.from_env()
quota = DailyQuota(
    ROOT / "data" / "daily_quota.json",
    limit=int(os.getenv("DAILY_LIMIT", "60")),
)
search_cache = SearchCache(ttl_seconds=int(os.getenv("CACHE_TTL", "3600")))
# 价格快照：落盘缓存，默认 24 小时刷新一次（PRICE_TTL_HOURS=168 即每周）
price_store = PriceStore(
    ROOT / "data" / "price_cache.json",
    ttl_hours=float(os.getenv("PRICE_TTL_HOURS", "24")),
)
rate_limiter = SlidingWindowRateLimiter(
    max_requests=int(os.getenv("RATE_LIMIT_PER_MIN", "20")),
    window_seconds=60.0,
)
MAX_BODY_BYTES = int(os.getenv("MAX_BODY_BYTES", "65536"))


def meta() -> dict:
    return {
        "categories": [
            {
                "key": key,
                "name": cat["name"],
                "keywords": cat["keywords"],
                "budget_default": cat.get("budget_default") or [],
                "dimensions": [
                    {"key": dim, "label": DIMENSION_LABELS[dim]}
                    for dim in cat["dimensions"]
                ],
            }
            for key, cat in CATEGORIES.items()
        ],
        "mode": client.mode,
    }


def run_advise(payload: dict) -> dict:
    query = str(payload.get("query", "")).strip()
    if not query:
        raise ValueError("query 不能为空")

    def to_int(value):
        try:
            return int(value) if value not in (None, "", 0) else None
        except (TypeError, ValueError):
            return None

    budget_min = to_int(payload.get("budget_min"))
    budget_max = to_int(payload.get("budget_max"))
    care = payload.get("care") or []
    ignore = payload.get("ignore") or []
    result = advise(
        query=query,
        budget_min=budget_min,
        budget_max=budget_max,
        care=care,
        ignore=ignore,
    )

    # ---- 实时行情证据（Live 模式）：快照优先 -> 只搜过期机型 -> 线索价反哺 ----
    searches = 0
    evidence: list[dict] = []
    quota_exceeded = False
    search_error = None
    snapshot_info: dict = {}
    if not client.mock:
        model_ids = [m.get("id") or m["name"] for m in result["models"]]
        # 先看快照：未过期的机型不用再搜，额度按 TTL 摊销
        stale_ids = price_store.stale_ids(model_ids)
        snapshot_info = price_store.snapshot(model_ids)
        needed = len(stale_ids)
        if needed == 0:
            # 全部命中快照，零额度消耗
            evidence, searches = collect_price_evidence(
                result["models"], client, cache=search_cache, store=price_store
            )
            apply_live_prices(result, evidence, budget_min, budget_max)
        elif quota.can_spend(needed):
            evidence, searches = collect_price_evidence(
                result["models"], client, cache=search_cache, store=price_store
            )
            quota.record(searches)
            has_items = any(e.get("items") for e in evidence)
            if searches > 0 and not has_items:
                search_error = "实时检索暂不可用（请检查密钥/网络），本报告基于已缓存行情生成。"
            # 先反哺（写入 live_band），再把可信价格写回快照
            apply_live_prices(result, evidence, budget_min, budget_max)
            _save_price_snapshot(result, evidence)
        else:
            # 额度不足：继续用过期快照，而不是退回静态精选价
            quota_exceeded = True
            if snapshot_info.get("cached"):
                evidence, searches = collect_price_evidence(
                    result["models"], client, cache=search_cache, store=price_store
                )
                apply_live_prices(result, evidence, budget_min, budget_max)
                search_error = "今日实时检索额度已用完，行情来自上次缓存（见下方数据日期）。"

    result["evidence"] = evidence
    result["meta"].update({
        "mode": client.mode,
        "auth": client.auth,
        "searches": searches,
        "quota_used": quota.used_today(),
        "quota_limit": quota.limit,
        "quota_exceeded": quota_exceeded,
        "search_error": search_error,
        "price_snapshot": snapshot_info,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    })

    # ---- 发现模式：精选库覆盖不到预算时，主动搜「这个价位能买到什么」----
    # 判定依据是后端重判后的预算内机型数（apply_live_prices 已更新 note）。
    if (not client.mock and result.get("budget", {}).get("note")
            and (budget_min or budget_max) and quota.can_spend(1)):
        try:
            discovered = run_discovery(
                query=query,
                category_key=result["category"]["key"],
                budget_min=budget_min,
                budget_max=budget_max,
                care=care,
                ignore=ignore,
            )
            if discovered and discovered.get("matrix"):
                discovered["meta"].update({
                    "mode": client.mode,
                    "auth": client.auth,
                    "searches": searches + 1,
                    "quota_used": quota.used_today(),
                    "quota_limit": quota.limit,
                    "generated_at": result["meta"]["generated_at"],
                })
                return discovered
        except Exception as exc:  # noqa: BLE001 - 发现失败不影响精选报告
            result["meta"]["discovery_error"] = str(exc)[:200]

    return result


def _save_price_snapshot(result: dict, evidence: list[dict]) -> None:
    """把本次检索到的可信价格带写进快照，供 TTL 内复用。

    只写入「本次真检索过、且抽到了价格带」的机型：
    - 快照命中的条目不再重复写（省一次覆盖）；
    - 抽不到价格的机型也不写，否则空结果会被当成新鲜缓存，TTL 内不再重试。
    """
    by_name = {e.get("model"): e for e in evidence or []}
    for model in result.get("models", []):
        entry = by_name.get(model["name"]) or {}
        if entry.get("snapshot_band") is not None or not entry.get("items"):
            continue  # 快照命中或本次没搜到内容，都不写
        band = model.get("live_band")
        if not band:
            continue  # 没抽到价格：不缓存，下次请求继续重试
        sources = [
            {
                "value": c.get("value"),
                "site": c.get("site", ""),
                "date": c.get("date", ""),
                "url": c.get("url", ""),
            }
            for c in (model.get("live_prices") or [])
        ]
        price_store.put(
            model.get("id") or model["name"],
            band,
            sources,
            model_name=model["name"],
        )


def run_discovery(query: str, category_key: str, budget_min: int | None,
                  budget_max: int | None, care: list, ignore: list) -> dict | None:
    """搜索发现：检索该品类 + 预算对应的真实机型与价格，组织成决策卡结构。"""
    category = CATEGORIES[category_key]
    # 检索词带上预算，让搜索聚焦到这个价位
    span = ""
    if budget_min and budget_max:
        span = f"{budget_min}-{budget_max}元"
    elif budget_max:
        span = f"{budget_max}元以内"
    elif budget_min:
        span = f"{budget_min}元以上"
    search_q = f"{span} {category['name']} 二手 推荐 价格".strip()

    key = SearchCache.key(f"discover::{search_q}")
    cached = search_cache.get(key)
    if cached is None:
        pages = client.search(search_q, cnt=10)
        search_cache.put(key, pages)
        quota.record(1)
    else:
        pages = cached

    items = [
        {
            "title": p.title, "url": p.url, "site": p.site,
            "date": p.date, "passage": p.passage[:600],
        }
        for p in pages
    ]
    candidates = discover_candidates(
        items, budget_min, budget_max,
        plausible=tuple(category["price_plausible"]),
    )
    if not candidates:
        return None
    return build_discovery_report(
        category_name=category["name"],
        category_key=category_key,
        query=query,
        candidates=candidates,
        price_min=budget_min,
        price_max=budget_max,
        care=care,
        ignore=ignore,
        dimension_labels=DIMENSION_LABELS,
    )


def run_search(payload: dict) -> dict:
    """自由检索模式：任意关键词 + 价格区间 → 整理后的链接清单。"""
    query = str(payload.get("query", "")).strip()
    if not query:
        raise ValueError("关键词不能为空")

    def to_int(value):
        try:
            return int(value) if value not in (None, "", 0) else None
        except (TypeError, ValueError):
            return None

    price_min = to_int(payload.get("price_min"))
    price_max = to_int(payload.get("price_max"))
    cnt = snap_cnt(int(payload.get("cnt") or 10))

    if client.mock:
        return {
            "query": query, "price_min": price_min, "price_max": price_max,
            "items": [], "total": 0, "hits": 0,
            "mock": True,
            "note": "MOCK 模式没有实时检索结果；配置 YUANBAO_API_KEY 后即可搜索任意关键词。",
            "usage": {"searches": 0, "quota_used": quota.used_today(), "quota_limit": quota.limit},
        }

    if not quota.can_spend(1):
        return {
            "query": query, "price_min": price_min, "price_max": price_max,
            "items": [], "total": 0, "hits": 0,
            "quota_exceeded": True,
            "note": "今日实时检索额度已用完，请明天再来或联系博主调整 DAILY_LIMIT。",
            "usage": {"searches": 0, "quota_used": quota.used_today(), "quota_limit": quota.limit},
        }

    key = f"free::{query}::{cnt}"
    cached = search_cache.get(search_cache.key(key))
    if cached is None:
        # 自动补价格意图词，提高命中行情页的比例；原查询照常回显给前端
        effective = build_search_query(query)
        pages = client.search(effective, cnt=cnt)
        searches = 1
        search_cache.put(search_cache.key(key), pages)
        quota.record(1)
    else:
        effective = query
        pages = cached
        searches = 0

    items = [
        {
            "title": p.title, "url": p.url, "site": p.site, "date": p.date,
            "score": p.score, "passage": p.passage[:300],
        }
        for p in pages
    ]
    organized = organize_items(items, price_min, price_max)
    hits = sum(1 for it in organized if it["price_hit"] is True)
    foreign_count = sum(1 for it in organized if it.get("foreign"))
    return {
        "query": query, "price_min": price_min, "price_max": price_max,
        "items": organized, "total": len(organized), "hits": hits,
        "foreign_count": foreign_count,
        "effective_query": effective if effective != query else None,
        "mock": False, "searches": searches, "cached": cached is not None,
        "usage": {"searches": searches, "quota_used": quota.used_today(), "quota_limit": quota.limit},
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"   # 所有响应都带 Content-Length，可安全长连接
    server_version = "BuyCheck/1.1"
    timeout = 30

    def log_message(self, fmt: str, *args) -> None:
        pass  # 静音访问日志；错误仍走 log_error 到 stderr（systemd journal 可见）

    # ---- 统一响应出口：安全头 + Gzip ----
    def _send(self, body: bytes, content_type: str, status: int = 200,
              extra: list[tuple[str, str]] | None = None) -> None:
        headers = list(SECURITY_HEADERS) + list(extra or [])
        accept = self.headers.get("Accept-Encoding", "")
        if len(body) > 1024 and "gzip" in accept.lower():
            body = gzip.compress(body, compresslevel=6)
            headers.append(("Content-Encoding", "gzip"))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict, status: int = 200,
              extra: list[tuple[str, str]] | None = None) -> None:
        self._send(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8", status, extra,
        )

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/", "/index.html"):
            self._send((STATIC_DIR / "index.html").read_bytes(),
                       "text/html; charset=utf-8")
            return
        if self.path == "/api/meta":
            self._json(meta())
            return
        if self.path == "/api/health":
            self._json({
                "ok": True,
                "mode": client.mode,
                "quota_used": quota.used_today(),
                "quota_limit": quota.limit,
            })
            return
        self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        if self.path not in ("/api/advise", "/api/search"):
            self._json({"error": "not found"}, 404)
            return

        # 每 IP 限流（在读取请求体之前拒绝，因此该响应必须关闭连接）
        ip = self.client_address[0]
        if not rate_limiter.allow(ip):
            wait = rate_limiter.retry_after(ip)
            self._json(
                {"error": f"请求太频繁，请 {wait} 秒后再试"},
                429, extra=[("Retry-After", str(wait)), ("Connection", "close")],
            )
            self.close_connection = True
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > MAX_BODY_BYTES:
                self._json({"error": "请求体过大"}, 413,
                           extra=[("Connection", "close")])
                self.close_connection = True
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if self.path == "/api/search":
                self._json(run_search(payload))
            else:
                self._json(run_advise(payload))
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            stamp = datetime.now().strftime("%H:%M:%S")
            print(f"[{stamp}] {self.path} 处理失败: {exc}", file=sys.stderr)
            self._json({"error": f"生成失败：{exc}"}, 500)


class Server(ThreadingHTTPServer):
    daemon_threads = True


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8010
    host = os.getenv("HOST", "127.0.0.1")
    print(
        f"买前尽调 running: http://{host}:{port}  (mode={client.mode}, "
        f"rate_limit={rate_limiter.max_requests}/min, max_body={MAX_BODY_BYTES}B)"
    )
    Server((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
