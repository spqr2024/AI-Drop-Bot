"""f19: подборка из нескольких источников («лучшие MCP-серверы», «топ-5 плагинов»). Без сети."""
import os, sys, unittest, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
from aidrop import pipeline as P, main as M, bot as B, collect as CO, images as IM, config as C, llm

NOW = dt.datetime.now(dt.timezone.utc)
def cand(name, cat="ai_tools", n=None):
    c = CO.mk(f"{name} server", f"https://github.com/acme/{name.lower()}", "GitHub", NOW, f"{name} connects agents to tools", 300, "github")
    return {**c, "category": cat, "score": 8}
CANDS = [cand("Alpha"), cand("Bravo"), cand("Charlie"), cand("Delta")]
TEXTS = [f"{c['title']} is an open-source MCP server with 3 tools for agents. " * 8 for c in CANDS]

def digest_json(ns=(1, 2, 3), headline="3 MCP-сервера для агентов", **kw):
    names = {1: "Alpha", 2: "Bravo", 3: "Charlie", 4: "Delta", 9: "Zulu"}
    return {"headline": headline, "intro": "Агентам нужны руки: вот три способа их дать 🔌",
            "items": [{"n": n, "name": names[n], "fact": "подключает агента к инструментам через MCP"} for n in ns],
            "card_text": "Три MCP-сервера", "image_prompt": "a glowing robot hand plugging cables into a rack, isometric", **kw}

class DetectT(unittest.TestCase):
    def test_wants_digest(self):
        for t in ("Лучшие плагины для Claude", "топ-5 MCP серверов", "подборка инструментов", "best MCP servers", "top 5 agents", "awesome claude list", "рейтинг IDE"):
            self.assertTrue(P.wants_digest(t), t)
        for t in ("агенты для кода", "MCP-серверы", "топливо для ИИ", "stop words", "новый Claude Code"): self.assertFalse(P.wants_digest(t), t)

class FormatT(unittest.TestCase):
    def test_links_become_anchors_and_domain_in_url_is_not_wrapped(self):
        body = "Вот список\n\n• [**itch.io tool**](https://itch.io/x?a=1&b=2) — делает игры\n• обычный [текст] в скобках и setup.md"
        html_ = P._fmt(body)
        self.assertIn('<a href="https://itch.io/x?a=1&amp;b=2"><b>itch.io tool</b></a> — делает игры', html_)
        self.assertIn("[текст]", html_); self.assertIn("<code>setup.md</code>", html_); self.assertNotIn("\x00", html_)

    def test_plain_hides_urls_from_checks(self):
        f = {"headline": "H", "body": "• [**Alpha**](https://github.com/acme/alpha) — тул"}
        self.assertEqual(P.plain(f), "H\n• Alpha — тул")
        self.assertEqual(P.link_urls(f["body"]), ["https://github.com/acme/alpha"])

class WriteDigestT(unittest.TestCase):
    def test_prompt_names_the_language(self):                          # регрессия (selfcheck): без этого подборка на английских материалах выходила по-английски
        self.assertIn("Пиши по-русски", P.DIGEST_PROMPT); self.assertIn("Write in English", P.DIGEST_PROMPT_EN)

    def test_builds_body_with_links_from_materials_only(self):
        fields, used = P.write_digest("MCP", CANDS, TEXTS, lambda p: digest_json((1, 3, 2)))
        self.assertEqual([u["url"] for u in used], [CANDS[0]["url"], CANDS[2]["url"], CANDS[1]["url"]])
        self.assertEqual(P.link_urls(fields["body"]), [u["url"] for u in used])
        self.assertEqual((fields["format"], fields["style"], fields["headline"]), ("digest", "подборка", "3 MCP-сервера для агентов"))
        self.assertEqual(fields["card_text"], "Три MCP-сервера")

    def test_bad_numbers_duplicates_and_too_few_are_dropped(self):
        d = digest_json((1, 1, 9, 2)); d["items"].append({"n": "x", "name": "a", "fact": "b"}); d["items"].append("junk")
        self.assertIsNone(P.write_digest("t", CANDS, TEXTS, lambda p: d))                       # осталось 2 пункта
        fields, used = P.write_digest("t", CANDS, TEXTS, lambda p: digest_json((1, 1, 2, 3, 9)))
        self.assertEqual(len(used), 3)
        self.assertIsNone(P.write_digest("t", CANDS, TEXTS, lambda p: {"skip": True}))
        self.assertIsNone(P.write_digest("t", CANDS, TEXTS, lambda p: {"headline": "x"}))

    def test_name_cannot_break_markup(self):
        d = digest_json(); d["items"][0]["name"] = "Al]pha(**)"
        fields, _ = P.write_digest("t", CANDS, TEXTS, lambda p: d)
        self.assertIn("[**Alpha**](https://github.com/acme/alpha)", fields["body"])

    def test_item_is_a_regular_candidate_with_urls(self):
        _, used = P.write_digest("MCP", CANDS, TEXTS, lambda p: digest_json())
        it = P.digest_item("MCP", used)
        self.assertEqual((it["kind"], it["source"], it["url"], len(it["urls"]), it["title"]), ("digest", "Подборка", used[0]["url"], 3, "Подборка: MCP"))
        self.assertEqual(it["id"], P.digest_item("MCP", list(reversed(used)))["id"])             # порядок пунктов на id не влияет

class LintAndRenderT(unittest.TestCase):
    def fields(self, **kw): return {**P.write_digest("t", CANDS, TEXTS, lambda p: digest_json())[0], **kw}
    def test_good_digest_is_clean_and_fits_caption(self):
        f = self.fields(); item = P.digest_item("t", CANDS[:3])
        self.assertEqual(P.lint(f), [])
        post = P.render(f, item)
        self.assertEqual(post.count("<a href="), 3); self.assertNotIn("Первоисточник", post); self.assertTrue(post.endswith("#AIDrop #AITools"))
        self.assertLess(P.visible_len(post), C.MAX_CAPTION)

    def test_problems_are_found(self):
        f = self.fields()
        self.assertTrue(any("пунктов" in x for x in P.lint({**f, "body": "intro\n\n• [**A**](https://a.dev) — x"})))
        self.assertTrue(any("ссылка" in x for x in P.lint({**f, "body": f["body"] + "\n• без ссылки — факт"})))
        self.assertTrue(any("длинный пункт" in x for x in P.lint({**f, "body": f["body"].replace("подключает", "подключает " + "очень " * 40, 1)})))
        self.assertTrue(any("число в заголовке" in x for x in P.lint({**f, "headline": "5 MCP-серверов для агентов"})))
        self.assertTrue(any("превосходные" in x for x in P.lint({**f, "headline": "Лучший в мире набор серверов"})))

class VerifyT(unittest.TestCase):
    def setUp(self):
        self.f, used = P.write_digest("MCP", CANDS, TEXTS, lambda p: digest_json()); self.item = P.digest_item("MCP", used)
        self.text = "\n".join(TEXTS)
    def test_quick_checks_pass_and_reject_foreign_link(self):
        self.assertEqual(P.quick_checks(self.f, self.item, self.text), [])
        bad = {**self.f, "body": self.f["body"].replace(CANDS[0]["url"], "https://evil.example/x")}
        self.assertTrue(any("ссылки не из найденных" in r for r in P.quick_checks(bad, self.item, self.text)))

    def test_lost_links_are_reported(self):
        edited = {**self.f, "body": "Агентам нужны руки\n\n• Alpha — тул\n• Bravo — тул\n• Charlie — тул"}        # владелец правил текст без ссылок
        self.assertTrue(any("нет ссылок" in r for r in P.quick_checks(edited, self.item, self.text)))
        kept = {**edited, "body_html": 'Агентам\n• <a href="https://github.com/acme/alpha">Alpha</a> — тул'}               # ссылки сохранились в HTML владельца
        self.assertFalse(any("нет ссылок" in r for r in P.quick_checks(kept, self.item, self.text)))

    def test_every_link_is_checked_and_dead_one_fails(self):
        seen = []
        ok, why = P.verify(self.f, self.item, self.text, lambda p: {"supported": True}, lambda u: seen.append(u) or u != CANDS[1]["url"])
        self.assertFalse(ok); self.assertIn(CANDS[1]["url"], why[0]); self.assertEqual(seen[:2], [CANDS[0]["url"], CANDS[1]["url"]])
        self.assertTrue(P.verify(self.f, self.item, self.text, lambda p: {"supported": True}, lambda u: True)[0])

    def test_prompts_keep_links(self):
        got = []
        P.rewrite(self.f, "короче", self.text, lambda p: got.append(p) or {"headline": "h", "body": "b"})
        P.translate(self.f, "en", lambda p: got.append(p) or {"headline": "h", "body": "b"})
        self.assertTrue(all("https://…" in p for p in got))

SINGLE = {"headline": "Alpha даёт агентам руки",      # три пункта подходят под любой формат поста, который выберет ротация стилей
          "body": "Агентам нужны руки 🔌\n\n• **Alpha** — open-source MCP-сервер\n• умеет 3 инструмента\n• подходит для агентов"}

class BuildT(unittest.TestCase):
    def setUp(self):
        self.s = {"published": [], "pool": [], "runs": {}, "alerts": {}, "lang": "ru"}
        self.texts = dict(zip([c["id"] for c in CANDS], TEXTS))
    def ask(self, verify=True, digest=None):
        def ask(p):
            if "Тема поста для Telegram-канала" in p: return {"queries": ["mcp server"]}
            if "Владелец просит пост на тему" in p: return {"items": [{"id": c["id"], "relevance": 9 - i, "category": "ai_tools"} for i, c in enumerate(CANDS)]}
            if "Составь ПОДБОРКУ" in p: return digest if digest is not None else digest_json()
            if "фактчекер" in p: return {"supported": verify, "issues": ["выдумка"]}
            return SINGLE                                                      # обычный пост: имена и числа взяты из тестовых источников
        return ask
    def build(self, topic, ask, cands=CANDS, report=None):
        fetch = lambda it: self.texts[it["id"]]
        return M.build_topic_post(self.s, "2026-01-01", topic, ask=ask, fetch=fetch, link_check=lambda u: True, search=lambda q, t=None: cands, report=report)

    def test_digest_end_to_end(self):
        rep = {}; b = self.build("Лучшие MCP серверы", self.ask(), report=rep)
        self.assertEqual((b["cand"]["kind"], len(b["cand"]["urls"]), b["post"].count("<a href=")), ("digest", 3, 3))
        self.assertEqual(b["lint_left"], []); self.assertNotIn("digest_note", rep)
        for c in CANDS[:3]: self.assertIn(c["url"], b["text"])

    def test_plain_topic_stays_a_single_post(self):
        b = self.build("MCP серверы", self.ask()); self.assertNotEqual(b["cand"].get("kind"), "digest")

    def test_too_few_materials_falls_back_with_reason(self):
        rep = {}; b = self.build("Лучшие MCP серверы", self.ask(), cands=CANDS[:2], report=rep)
        self.assertNotEqual(b["cand"].get("kind"), "digest"); self.assertIn("нашлось только 2", rep["digest_note"])

    def test_failed_fact_check_falls_back_with_reason(self):
        rep = {}; seen = []
        ask = self.ask()
        def ask2(p):
            if "фактчекер" in p and "подключает агента" in p: seen.append(1); return {"supported": False, "issues": ["выдумка"]}
            return ask(p)
        b = self.build("топ MCP серверов", ask2, report=rep)
        self.assertEqual(seen, [1]); self.assertIn("не прошла проверку фактов", rep["digest_note"]); self.assertNotEqual(b["cand"].get("kind"), "digest")

    def test_digest_urls_block_repeats(self):
        b = self.build("Лучшие MCP серверы", self.ask())
        self.s["published"].append({"id": b["cand"]["id"], "url": b["cand"]["url"], "title": b["cand"]["title"], "urls": b["cand"]["urls"]})
        self.assertTrue(P.is_duplicate(CANDS[1], self.s["published"])); self.assertFalse(P.is_duplicate(CANDS[3], self.s["published"]))

class BotDigestT(unittest.TestCase):
    def test_messages_and_draft_with_urls(self):
        ctx, api = T.mkctx("off"); rep_note = "нашлось только 2 материалов"
        _, used = P.write_digest("MCP", CANDS, TEXTS, lambda p: digest_json()); item = P.digest_item("MCP", used)
        fields = P.write_digest("MCP", CANDS, TEXTS, lambda p: digest_json())[0]
        built = {"cand": item, "fields": fields, "text": "\n".join(TEXTS), "post": P.render(fields, item), "lint_left": []}
        ctx.build_topic = lambda topic, report=None: (report.update(digest_note=rep_note), built)[1]
        B.handle_update(ctx, {**T.msg("Лучшие MCP серверы"), "np_topic": True})
        texts = [p.get("text", "") for p in api.of("sendMessage")]
        self.assertIn("Собираю подборку", texts[0]); self.assertTrue(any("делаю обычный пост" in t and rep_note in t for t in texts))
        did = list(ctx.s["drafts"])[-1]
        self.assertEqual(len(ctx.s["drafts"][did]["item"]["urls"]), 3); self.assertEqual(len(ctx.s["published"][-1]["urls"]), 3)
        self.assertEqual(ctx.s["published"][-1]["counted"], False)

    def test_regular_topic_says_regular_working_message(self):
        ctx, api = T.mkctx("off"); ctx.build_topic = lambda topic, report=None: None
        B.handle_update(ctx, {**T.msg("агенты для кода"), "np_topic": True})
        self.assertIn("Ищу материалы по теме", api.of("sendMessage")[0]["text"])

class ImageT(unittest.TestCase):
    def test_digest_does_not_use_source_image(self):
        _, used = P.write_digest("MCP", CANDS, TEXTS, lambda p: digest_json()); item = P.digest_item("MCP", used)
        fields = P.write_digest("MCP", CANDS, TEXTS, lambda p: digest_json())[0]
        orig = IM.source_image; IM.source_image = lambda c: (_ for _ in ()).throw(AssertionError("source_image must not be used"))
        mode = C.IMAGE_MODE; C.IMAGE_MODE = "source"
        try: b = IM.make_image({"fields": fields, "cand": item})
        finally: IM.source_image = orig; C.IMAGE_MODE = mode
        self.assertEqual(b[:2], b"\xff\xd8")

if __name__ == "__main__": unittest.main()
