"""搜索发现模式的单元测试（离线，不依赖网络）。"""
import unittest

from backend.app.discovery import (
    build_discovery_report,
    discover_candidates,
    summarize_candidates,
)


def item(title, passage, site="s", url="u", date=""):
    return {"title": title, "passage": passage, "site": site, "url": url, "date": date}


class TestDiscoverCandidates(unittest.TestCase):
    def test_model_with_price_same_clause(self):
        items = [item("行情", "漫步者 W280NB Pro ¥148 官翻机")]
        out = discover_candidates(items, 100, 300)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["model"], "漫步者 W280NB Pro")
        self.assertEqual(out[0]["price"], 148)

    def test_price_attributed_to_nearest_model(self):
        """「索尼 WI-C100 ¥83.9 ... 华为 FreeLace Pro 2 ¥219」不能把 219 配给索尼。"""
        items = [item("t", "索尼 WI-C100 ¥83.9 八五成新，华为 FreeLace Pro 2 ¥219 九九成新")]
        out = discover_candidates(items, 10, 1000)
        pairs = {(c["model"], c["price"]) for c in out}
        self.assertIn(("华为 FreeLace Pro 2", 219), pairs)
        self.assertNotIn(("索尼 WI-C100", 219), pairs)

    def test_model_not_glued_across_brands(self):
        """「漫步者 W280NB Pro Beats Flex」不能合成一个型号。"""
        items = [item("t", "漫步者 W280NB Pro Beats Flex ¥209 99成新")]
        out = discover_candidates(items, 10, 1000)
        names = {c["model"] for c in out}
        self.assertNotIn("漫步者 W280NB Pro Beats Flex", names)
        self.assertIn("Beats Flex", names)

    def test_budget_filter(self):
        items = [item("t", "华为 FreeBuds 5i 二手250元左右")]
        self.assertTrue(discover_candidates(items, 100, 300))
        self.assertFalse(discover_candidates(items, 100, 200))

    def test_no_price_no_candidate(self):
        items = [item("t", "漫步者 W280NB Pro 音质不错，佩戴舒适")]
        self.assertEqual(discover_candidates(items, 100, 300), [])

    def test_plausible_range_blocks_noise(self):
        items = [item("t", "漫步者 W280NB Pro 编号 999999 元")]
        out = discover_candidates(items, None, None, plausible=(10, 5000))
        self.assertEqual(out, [])


class TestSummarize(unittest.TestCase):
    def test_group_by_model(self):
        cands = [
            {"model": "A", "price": 300, "site": "s1", "date": "", "url": "u1", "snippet": ""},
            {"model": "A", "price": 200, "site": "s2", "date": "", "url": "u2", "snippet": ""},
            {"model": "B", "price": 250, "site": "s3", "date": "", "url": "u3", "snippet": ""},
        ]
        s = summarize_candidates(cands)
        self.assertEqual(s["count"], 2)
        a = next(m for m in s["models"] if m["model"] == "A")
        self.assertEqual((a["low"], a["high"], a["count"]), (200, 300, 2))
        # 按最低价升序
        self.assertEqual([m["model"] for m in s["models"]], ["A", "B"])


class TestBuildReport(unittest.TestCase):
    def setUp(self):
        self.cands = [
            {"model": "漫步者 W280NB Pro", "price": 148, "site": "京东", "date": "", "url": "u1", "snippet": ""},
            {"model": "Beats Flex", "price": 209, "site": "京东", "date": "", "url": "u2", "snippet": ""},
            {"model": "华为 FreeBuds 5i", "price": 250, "site": "值得买", "date": "", "url": "u3", "snippet": ""},
        ]
        self.report = build_discovery_report(
            category_name="二手耳机", category_key="headphone", query="二手耳机",
            candidates=self.cands, price_min=100, price_max=300,
            care=["sound"], ignore=["build"],
            dimension_labels={"sound": "音质/降噪", "build": "做工/售后"},
        )

    def test_marks_discovery(self):
        self.assertTrue(self.report["discovery"])
        self.assertTrue(self.report["meta"]["discovered"])

    def test_no_scoring(self):
        """发现模式不打分：matrix 的 score 必须为 None，recommendations 为空。"""
        for m in self.report["matrix"]:
            self.assertIsNone(m["score"])
        self.assertEqual(self.report["recommendations"], [])
        self.assertEqual(self.report["why_not"], [])

    def test_five_cards_present(self):
        self.assertIn("positioning", self.report["category"])
        self.assertEqual(len(self.report["matrix"]), 3)
        self.assertEqual(len(self.report["market"]), 3)
        self.assertGreaterEqual(len(self.report["avoidance"]["inspection"]), 6)
        self.assertTrue(self.report["buckets"])

    def test_buckets_cover_all_models(self):
        in_buckets = [m for b in self.report["buckets"] for m in b["models"]]
        self.assertEqual(len(in_buckets), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
