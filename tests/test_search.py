import unittest

from coding_wand.search import (
    Hit,
    encode_channel,
    encode_hash_component,
    hit,
    is_search_traffic,
    message_link,
    topic_link,
    render,
    snippet,
    terms_of,
)


class EncodingTests(unittest.TestCase):

    def test_matches_the_servers_own_encoder(self) -> None:
        cases = {
            "项目讨论": ".E9.A1.B9.E7.9B.AE.E8.AE.A8.E8.AE.BA",
            "a.b": "a.2Eb",
            "v1.2.3": "v1.2E2.2E3",
            ".20": ".2E20",
            "图片 image.png": ".E5.9B.BE.E7.89.87.20image.2Epng",
            "a/b": "a.2Fb",
            "100%": "100.25",
            "a&b": "a.26b",
            "a(b)c": "a.28b.29c",
            "a!b": "a.21b",
            "a'b": "a.27b",
            "a~b": "a~b",
            "a_b-c": "a_b-c",
            "已完成？": ".E5.B7.B2.E5.AE.8C.E6.88.90.EF.BC.9F",
            "emoji 🎉": "emoji.20.F0.9F.8E.89",
            "a%2Fb": "a.252Fb",
        }
        for topic, expected in cases.items():
            with self.subTest(topic=topic):
                self.assertEqual(encode_hash_component(topic), expected)

    def test_channel_slug_dashes_spaces_before_encoding(self) -> None:
        self.assertEqual(encode_channel(9, "project-private"), "9-project-private")
        self.assertEqual(encode_channel(12, "two words"), "12-two-words")

    def test_link_has_the_shape_server_produces_for_a_message(self) -> None:
        self.assertEqual(
            message_link(stream_id=9, stream_name="project-private",
                         topic="项目讨论", message_id=100),
            "/#narrow/channel/9-project-private/topic/.E9.A1.B9.E7.9B.AE.E8.AE.A8.E8.AE.BA/near/100",
        )

    def test_topic_link_is_the_message_link_without_near(self) -> None:
        self.assertEqual(
            topic_link(stream_id=9, stream_name="项目 私有", topic="重构登录"),
            "/#narrow/channel/9-.E9.A1.B9.E7.9B.AE-.E7.A7.81.E6.9C.89/topic/.E9.87.8D.E6.9E.84.E7.99.BB.E5.BD.95",
        )


class MatchingTests(unittest.TestCase):
    def test_every_term_must_appear_and_ascii_case_is_ignored(self) -> None:
        self.assertTrue(hit("备份失败了", terms_of("备份 失败")))
        self.assertFalse(hit("备份成功了", terms_of("备份 失败")))
        self.assertTrue(hit("Restart Requested", terms_of("restart")))
        self.assertTrue(hit("这里说到游标是频道级的", terms_of("游标")))
        self.assertFalse(hit("anything", terms_of("")))

    def test_the_search_itself_is_not_a_hit(self) -> None:
        self.assertTrue(is_search_traffic("/find 示例内容"))
        self.assertTrue(is_search_traffic("\n/find 备份 失败"))
        self.assertTrue(is_search_traffic("/find"))
        self.assertTrue(is_search_traffic(render("示例内容", self.hits(1), scanned=1000)))
        self.assertTrue(is_search_traffic(render("示例内容", [], scanned=1000)))
        self.assertFalse(is_search_traffic("用 /find 示例内容 就能搜到"))
        self.assertFalse(is_search_traffic("/findings 示例内容"))
        self.assertFalse(is_search_traffic("在本频道里聊过示例内容"))

    @staticmethod
    def hits(count: int) -> list[Hit]:
        return [
            Hit(message_id=100 + index, stream_id=9, stream_name="project-private",
                topic="话题", sender="Alice", at="09-21 11:11", text=f"片段{index}")
            for index in range(count)
        ]

    def test_snippet_centres_on_the_match_and_collapses_newlines(self) -> None:
        body = "开头" * 60 + "关键词" + "结尾" * 60
        text = snippet(body, terms_of("关键词"), radius=10)
        self.assertIn("关键词", text)
        self.assertTrue(text.startswith("…") and text.endswith("…"))
        self.assertEqual(snippet("一行\n二行", terms_of("二行"), radius=10), "一行 二行")

    def test_snippet_falls_back_to_the_head_when_nothing_is_found(self) -> None:
        self.assertEqual(snippet("abcdef", terms_of("zz"), radius=2), "abcd…")


class RenderTests(unittest.TestCase):
    def make(self, count: int, topic: str = "话题一") -> list[Hit]:
        return [
            Hit(message_id=100 + index, stream_id=9, stream_name="project-private",
                topic=topic, sender="Alice", at="09-18 13:00", text=f"片段{index}")
            for index in range(count)
        ]

    def test_empty_says_where_it_could_not_look(self) -> None:
        text = render("备份", [], scanned=1200)
        self.assertIn("扫了本频道 1200 条", text)
        self.assertIn("只搜发出命令的这个频道", text)

    def test_hits_are_grouped_by_topic_and_linked(self) -> None:
        text = render("备份", self.make(2), scanned=1200)
        self.assertIn("在本频道 1200 条消息里找到 **2** 条含 「备份」", text)
        self.assertEqual(text.count("**话题一**"), 1)
        self.assertIn("/near/100)", text)
        self.assertNotIn("按时间倒序显示最近", text)

    def test_capping_says_so_and_keeps_the_newest(self) -> None:
        text = render("备份", self.make(40), scanned=1200, limit=15)
        self.assertIn("找到 **40** 条", text)
        self.assertIn("按时间倒序显示最近 15 条", text)
        self.assertIn("/near/100)", text)
        self.assertNotIn("/near/120)", text)

    def test_a_new_topic_starts_a_new_group(self) -> None:
        text = render("x", self.make(1, "话题一") + self.make(1, "话题二"), scanned=10)
        self.assertIn("**话题一**", text)
        self.assertIn("**话题二**", text)


if __name__ == "__main__":
    unittest.main()
