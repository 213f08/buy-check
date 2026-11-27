"""价格快照仓库的单元测试（离线）。"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from backend.app.price_store import PriceStore


class TestPriceStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "price_cache.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_put_and_get(self):
        s = PriceStore(self.path, ttl_hours=24)
        band = {"low": 4000, "high": 5000, "median": 4500, "count": 2, "reliable": True}
        s.put("eos-rp", band, [{"value": 4500, "site": "闲鱼"}], model_name="佳能 EOS RP")
        got = s.get("eos-rp")
        self.assertEqual(got["band"]["median"], 4500)
        self.assertEqual(got["model"], "佳能 EOS RP")
        self.assertIn("fetched_at", got)

    def test_persists_across_instances(self):
        s1 = PriceStore(self.path, ttl_hours=24)
        s1.put("x", {"median": 100}, [])
        s2 = PriceStore(self.path, ttl_hours=24)
        self.assertEqual(s2.get("x")["band"]["median"], 100)

    def test_fresh_within_ttl(self):
        s = PriceStore(self.path, ttl_hours=24)
        s.put("a", {"median": 1}, [])
        self.assertTrue(s.is_fresh("a"))
        self.assertEqual(s.fresh_ids(["a", "b"]), {"a"})
        self.assertEqual(s.stale_ids(["a", "b"]), ["b"])

    def test_stale_after_ttl(self):
        s = PriceStore(self.path, ttl_hours=24)
        s.put("a", {"median": 1}, [])
        # 手动把时间戳往前推 25 小时
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["a"]["fetched_ts"] = time.time() - 25 * 3600
        self.path.write_text(json.dumps(data), encoding="utf-8")
        s2 = PriceStore(self.path, ttl_hours=24)
        self.assertFalse(s2.is_fresh("a"))
        self.assertAlmostEqual(s2.age_hours("a"), 25.0, delta=0.2)

    def test_weekly_ttl(self):
        s = PriceStore(self.path, ttl_hours=168)
        s.put("a", {"median": 1}, [])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["a"]["fetched_ts"] = time.time() - 100 * 3600  # 100 小时 < 168
        self.path.write_text(json.dumps(data), encoding="utf-8")
        s2 = PriceStore(self.path, ttl_hours=168)
        self.assertTrue(s2.is_fresh("a"))

    def test_touch_failure_keeps_price(self):
        s = PriceStore(self.path, ttl_hours=24)
        s.put("a", {"median": 999}, [])
        s.touch_failure("a", "A", "timeout")
        got = s.get("a")
        self.assertEqual(got["band"]["median"], 999)  # 价格没被清掉
        self.assertEqual(got["last_error"], "timeout")

    def test_snapshot_summary(self):
        s = PriceStore(self.path, ttl_hours=24)
        s.put("a", {"median": 1}, [])
        info = s.snapshot(["a", "b"])
        self.assertEqual(info["cached"], 1)
        self.assertEqual(info["fresh"], 1)
        self.assertEqual(info["stale"], 1)
        self.assertEqual(info["ttl_hours"], 24.0)
        self.assertIsNotNone(info["newest_age_hours"])

    def test_corrupt_file_tolerated(self):
        self.path.write_text("{not json", encoding="utf-8")
        s = PriceStore(self.path, ttl_hours=24)
        self.assertIsNone(s.get("a"))
        s.put("a", {"median": 5}, [])
        self.assertEqual(s.get("a")["band"]["median"], 5)

    def test_clear(self):
        s = PriceStore(self.path, ttl_hours=24)
        s.put("a", {"median": 1}, [])
        s.clear()
        self.assertIsNone(s.get("a"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
