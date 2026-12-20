"""Этап 1 (f3): цитаты-инструкции, линтер, промпты, картинка из источника, повтор getUpdates. Без сети."""
import os, sys, io, tempfile, unittest, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("AIDROP_STATE", os.path.join(tempfile.mkdtemp(), "state.json"))
from PIL import Image
from aidrop import pipeline as P, collect as CO, config as C, images as IM, telegram as TG

REAL_SOURCE_IMAGE = IM.source_image      # test_offline мог подменить заглушкой
try:
    import test_offline as _t
    REAL_SOURCE_IMAGE = _t._REAL_SOURCE_IMAGE
except Exception:
    pass

def item(cat="github", kind="github", url="https://github.com/acme/foo"):
    i = CO.mk("acme/foo", url, "GitHub", dt.datetime.now(dt.timezone.utc), "desc", 500, kind)
    return {**i, "score": 9, "category": cat}

def png(w=1000, h=600, mode="RGB"):
    buf = io.BytesIO(); Image.new(mode, (w, h), (40, 60, 90) if mode == "RGB" else (40, 60, 90, 0)).save(buf, "PNG"); return buf.getvalue()

class Resp:
    def __init__(self, status=200, ctype="text/html", text="", content=b""):
        self.status_code = status; self.headers = {"content-type": ctype}; self.text = text; self.content = content
    def close(self): pass

class FormatT(unittest.TestCase):
    def test_steps_become_blockquote(self):
        post = P.render({"headline": "H", "style": "инструкция", "body": "Как запустить:\n> 1. Первый шаг\n> 2. Второй шаг\nИтог без карты"}, item())
        self.assertIn("<blockquote>1. Первый шаг\n2. Второй шаг</blockquote>", post)
        self.assertNotIn("&gt;", post)
        self.assertEqual(P.visible_len(post) < 400, True)

    def test_node_js_not_flagged_and_not_code(self):
        f = {"headline": "H", "body": "Теперь всё работает на Node.js и Next.js без лишних настроек 🚀"}
        self.assertEqual(P.lint(f), [])
        self.assertNotIn("<code>", P.render(f, item()))

    def test_files_and_domains_still_protected(self):
        f = {"headline": "H", "body": "Смотри opengame-setup.md и Z.ai"}
        post = P.render(f, item())
        self.assertIn("<code>opengame-setup.md</code>", post); self.assertIn("<code>Z.ai</code>", post)
        self.assertTrue(any("имена файлов" in p for p in P.lint(f)))
        self.assertEqual(P.lint({"headline": "H", "body": "Попробуй Z.ai бесплатно 🚀"}), [])   # название сервиса — не проблема

    def test_body_limit_raised(self):
        blk = ("Короткая фраза про пользу. " * 8).strip()
        ok = {"headline": "H", "body": "\n\n".join([blk + " 🚀", blk, blk])}                                   # ~650 символов
        self.assertEqual(P.lint(ok), [])
        too_long = {"headline": "H", "body": "\n\n".join([blk] * 4)}                             # ~870
        self.assertTrue(any("слишком длинное" in p for p in P.lint(too_long)))

    def test_instruction_post_fits_caption(self):
        body = ("Агент сам проверяет и чинит код 🤖\n\n**Как запустить:**\n> 1. Установи пакет\n> 2. Подключи ключ\n> 3. Запусти команду\n\n"
                "Бесплатно до конца месяца, карта не нужна.")
        post = P.render({"headline": "Агент чинит код за тебя", "body": body}, item())
        self.assertLessEqual(P.visible_len(post), 1024)

class F4T(unittest.TestCase):
    def test_quote_only_in_instruction_style(self):
        body = "Условия:\n> Бесплатный план есть\nИтог"
        post = P.render({"headline": "H", "style": "молния", "body": body}, item())
        self.assertNotIn("<blockquote>", post); self.assertNotIn("&gt;", post); self.assertIn("Бесплатный план есть", post)
        self.assertNotIn("<blockquote>", P.render({"headline": "H", "body": body}, item()))     # старые черновики без style

    def test_list_style_needs_three_bullets(self):
        one = {"headline": "H", "style": "список", "body": "Крючок\n• Один пункт\nВывод"}
        three = {"headline": "H", "style": "список", "body": "Крючок 🔥\n• Один\n• Два\n• Три\nВывод"}
        self.assertTrue(any("список" in p for p in P.lint(one))); self.assertEqual(P.lint(three), [])
        labels = {"headline": "H", "style": "список", "body": "**Интеграция**: раз\n**Что делает**: два"}
        self.assertTrue(any("список" in p for p in P.lint(labels)))

    def test_instruction_style_needs_steps_or_bullets(self):
        self.assertTrue(any("инструкция" in p for p in P.lint({"headline": "H", "style": "инструкция", "body": "Просто текст"})))
        self.assertEqual(P.lint({"headline": "H", "style": "инструкция", "body": "Что даёт ✨\n> 1. Один\n> 2. Два"}), [])
        self.assertEqual(P.lint({"headline": "H", "style": "инструкция", "body": "Что даёт ✨\n• Один\n• Два"}), [])

    def test_quote_lines_outside_instruction_flagged(self):
        self.assertTrue(any("«> »" in p for p in P.lint({"headline": "H", "style": "молния", "body": "Текст\n> цитата"})))

    def test_bad_headlines_flagged_good_pass(self):
        for h in ("Muse подключается к Adobe, HubSpot и др", "Автоматизация бизнеса без усилий", "Muse автоматизирует бизнес-процессы",
                  "Новый инструмент позволяет писать код", "ИИ нового уровня"):
            self.assertTrue(any("заголовке" in p for p in P.lint({"headline": h, "body": "Нормальный текст 🚀"})), h)
        for h in ("Агент сам собирает отчёт из Slack и Jira", "Acme выпустила Foo 2.0", "GLM бесплатно: как подключить"):
            self.assertEqual(P.lint({"headline": h, "body": "Нормальный текст 🚀"}), [], h)

    def test_prompts_f4_rules(self):
        self.assertIn("и др.", P.WRITE_PROMPT); self.assertIn("ТОЛЬКО в формате «инструкция»", P.WRITE_PROMPT)
        self.assertIn("бесплатный, и платный", P.WRITE_PROMPT); self.assertIn("Бизнес-интеграции", P.SCORE_PROMPT)
        P.WRITE_PROMPT.format(style="молния", style_desc="x", title="T", text="X"); P.SCORE_PROMPT.format(lines="x")

    def test_preview_walks_pool_without_repeats_and_restarts(self):
        from aidrop import main as M
        pool = [{**item(), "id": f"i{i}", "score": 9 - i * 0.1} for i in range(3)] + [{**item(), "id": "low", "score": 5}]
        seen = []; order = []
        for _ in range(4):
            s = {"pool": list(pool)}; M._vary_preview(s, seen)
            order.append(s["pool"][0]["id"]); seen.append(s["pool"][0]["id"])
            self.assertEqual(len(s["pool"]), 4); self.assertEqual(s["pool"][-1]["id"], "low")
        self.assertEqual(order, ["i0", "i1", "i2", "i0"])      # три разных, потом новый круг

    def test_preview_persists_only_seen_ids(self):
        import json
        from aidrop import main as M, state as ST
        sent = []
        orig = (M.TG.api, M.build_post, M.images.make_image, M.CO.collect_all)
        os.environ.update({"TELEGRAM_BOT_TOKEN": "t", "ADMIN_CHAT_ID": "42"})
        pool = [{**item(url=f"https://x.dev/{i}"), "score": 9 - i, "added": ST.now_utc().isoformat()} for i in range(3)]
        ST.save({"published": [], "pool": pool, "runs": {}, "alerts": {}, "drafts": {}, "mode": "off", "offset": 7, "awaiting": None, "draft_seq": 0})
        M.TG.api = lambda token, m, p=None, files=None: (sent.append(m), [] if m == "getUpdates" else {"message_id": 1, "photo": [{"file_id": "F"}]})[1]
        M.build_post = lambda s, today, **k: {"cand": s["pool"][0], "fields": {"style": "молния"}, "text": "t", "post": "x", "lint_left": []}
        M.images.make_image = lambda b: b"\xff\xd8x"; M.CO.collect_all = lambda token=None: []
        ids = []
        try:
            for _ in range(3):
                M.run_preview(); ids.append(ST.load()["preview_seen"][-1])
        finally:
            M.TG.api, M.build_post, M.images.make_image, M.CO.collect_all = orig
        st = ST.load()
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual((len(st["pool"]), st["offset"], st["mode"]), (3, 7, "off"))     # остальное состояние не тронуто

class F5T(unittest.TestCase):
    def _build(self, answers):
        from aidrop import main as M
        calls = {"w": 0, "r": 0}
        def ask(p):
            if "фактчекер" in p: return {"supported": True}
            if "ПРОСЬБА ВЛАДЕЛЬЦА" in p: calls["r"] += 1; return answers.pop(0)
            calls["w"] += 1; return {"headline": "Foo автоматизирует работу", "body": "Агент делает мини-игру из шаблона 🎮", "angle": "x"}
        src = "Foo agent makes a mini game from a template in one request. " * 8
        s = {"published": [], "pool": [{**item("ai_news", "news"), "score": 9}], "runs": {}, "alerts": {}}
        b = M.build_post(s, "2026-01-01", ask=ask, fetch=lambda i: src, link_check=lambda u: True, cap=False)
        return b, calls

    def test_second_attempt_fixes_sticky_headline(self):
        bad = {"headline": "Foo автоматизирует игры", "body": "Агент делает мини-игру из шаблона 🎮"}
        good = {"headline": "Мини-игра из шаблона за один запрос", "body": "Агент делает мини-игру из шаблона 🎮"}
        b, calls = self._build([bad, good])
        self.assertEqual(calls["r"], 2); self.assertEqual(b["fields"]["headline"], "Мини-игра из шаблона за один запрос")
        self.assertEqual(b["lint_left"], [])

    def test_unfixed_problems_reported_not_hidden(self):
        bad = {"headline": "Foo автоматизирует игры", "body": "Агент делает мини-игру из шаблона 🎮"}
        b, calls = self._build([bad, bad])
        self.assertEqual(calls["r"], 2); self.assertTrue(any("заголовке" in p for p in b["lint_left"]))

class F7T(unittest.TestCase):
    SRC = "Foo agent makes a mini game from a template in one request. " * 8
    CLEAN = {"headline": "Мини-игра из шаблона за один запрос", "body": "Агент делает мини-игру из шаблона 🎮"}
    BAD = {"headline": "Foo автоматизирует игры", "body": "Агент делает мини-игру из шаблона 🎮"}

    def _s(self, *titles, published=()):
        pool = [{**item("ai_news", "news", f"https://x.dev/{i}"), "title": t, "score": 9 - i} for i, t in enumerate(titles)]
        return {"published": list(published), "pool": pool, "runs": {}, "alerts": {}}

    def test_same_story_from_other_site_is_skipped_and_remembered(self):
        from aidrop import main as M
        prompts = []
        def ask(p):
            if "МАТЕРИАЛ" in p and "УЖЕ ОПУБЛИКОВАНО" in p:
                prompts.append(p); return {"duplicate": "OpenAI launches" in p.split("НОВЫЙ МАТЕРИАЛ:")[1], "of": "Introducing GPT-6.3 Astra"}
            if "фактчекер" in p: return {"supported": True}
            return self.CLEAN
        s = self._s("OpenAI launches GPT-6.3 Astra", "Totally different thing",
                    published=[{"id": "z", "url": "https://openai.com/a", "title": "Introducing GPT-6.3 Astra"}])
        b = M.build_post(s, "2026-01-01", ask=ask, fetch=lambda i: self.SRC, link_check=lambda u: True, cap=False)
        self.assertEqual(b["cand"]["title"], "Totally different thing")
        self.assertIn("Introducing GPT-6.3 Astra", prompts[0])
        skipped = [p for p in s["published"] if p.get("status") == "skipped_duplicate"]
        self.assertEqual(len(skipped), 1); self.assertFalse(skipped[0]["counted"])
        from aidrop import state as ST
        self.assertEqual(ST.published_today(s, skipped[0]["ts"][:10]), 0)          # лимит дня не тратится
        self.assertTrue(P.is_duplicate({**item(url="https://x.dev/0"), "title": "OpenAI launches GPT-6.3 Astra", "id": skipped[0]["id"]}, s["published"]))

    def test_no_llm_call_when_nothing_published_and_garbage_answer_is_not_duplicate(self):
        calls = []
        self.assertIsNone(P.same_story(item(), [], lambda p: calls.append(1)))
        self.assertEqual(calls, [])
        for garbage in (None, [], {"duplicate": "yes"}, {"duplicate": False}, {"x": 1}):
            self.assertIsNone(P.same_story(item(), [{"title": "t"}], lambda p, g=garbage: g))

    def test_flawed_text_tries_next_candidate_and_returns_flawed_to_pool(self):
        from aidrop import main as M
        def ask(p):
            if "фактчекер" in p: return {"supported": True}
            if "ПРОСЬБА ВЛАДЕЛЬЦА" in p: return self.BAD
            return self.BAD if "Заголовок источника: Bad one" in p else self.CLEAN
        s = self._s("Bad one", "Good one")
        b = M.build_post(s, "2026-01-01", ask=ask, fetch=lambda i: self.SRC, link_check=lambda u: True, cap=False)
        self.assertEqual(b["cand"]["title"], "Good one"); self.assertEqual(b["lint_left"], [])
        self.assertEqual([p["title"] for p in s["pool"]], ["Bad one"])             # не потерян

    def test_all_flawed_returns_best_available_with_notes_and_stops_early(self):
        from aidrop import main as M
        writes = []
        def ask(p):
            if "фактчекер" in p: return {"supported": True}
            if "Заголовок источника" in p and "ПРОСЬБА ВЛАДЕЛЬЦА" not in p: writes.append(1)
            return self.BAD
        s = self._s("A one", "B two", "C three", "D four", "E five")
        b = M.build_post(s, "2026-01-01", ask=ask, fetch=lambda i: self.SRC, link_check=lambda u: True, cap=False)
        self.assertEqual(b["cand"]["title"], "A one"); self.assertTrue(b["lint_left"])
        self.assertEqual(len(writes), 3)                                           # не гоняем все пять
        self.assertEqual(len(s["pool"]), 4)

    def test_owner_gets_note_when_style_problems_remain(self):
        from aidrop import main as M
        ctx, api = _t.mkctx("full", pool=[{**_t.item(), "score": 9}])
        orig = M.build_post
        M.build_post = lambda *a, **k: {"cand": _t.item(), "fields": _t.GOOD, "text": _t.SRC, "post": P.render(_t.GOOD, _t.item()), "lint_left": ["формат «список»: нужно ровно 3 пункта"]}
        try: M._do_slot("publish", ctx.s, ctx, "2026-01-01", False, None)
        finally: M.build_post = orig
        msgs = [p["text"] for p in api.of("sendMessage")]
        self.assertEqual(len(msgs), 2); self.assertIn("Автопроверка стиля", msgs[1]); self.assertIn("список", msgs[1])

class PromptT(unittest.TestCase):
    def test_prompts_format_and_key_rules(self):
        self.assertIn("бесплатн", P.SCORE_PROMPT.lower()); self.assertIn("Низко", P.SCORE_PROMPT)
        P.SCORE_PROMPT.format(lines="x")
        for st, desc in P.STYLES.items():
            p = P.WRITE_PROMPT.format(style=st, style_desc=desc, title="T", text="X")
            self.assertIn("на «ты»", p); self.assertIn("700", p); self.assertIn("Плохо:", p)
        self.assertIn("«> »", P.STYLES["инструкция"])

    def test_every_category_has_instruction_or_fallback_variety(self):
        for cat, v in P.CATEGORY_STYLES.items():
            self.assertGreaterEqual(len(v), 5, cat)

    def test_github_min_stars_raised(self):
        self.assertGreaterEqual(C.GITHUB_MIN_STARS, 100)

class SourceImageT(unittest.TestCase):
    def setUp(self):
        self.orig = IM.requests.get; os.environ.pop("GITHUB_TOKEN", None)
    def tearDown(self):
        IM.requests.get = self.orig

    def test_github_readme_image_skips_badges_resolves_relative(self):
        md = "![build](https://img.shields.io/badge/x.svg)\n![logo](docs/logo.svg)\n![demo](docs/demo.png)\n"
        seen = []
        def get(url, **k):
            seen.append(url)
            if "api.github.com" in url: return Resp(200, "text/plain", md)
            if url == "https://raw.githubusercontent.com/acme/foo/HEAD/docs/demo.png": return Resp(200, "image/png", content=png())
            return Resp(404)
        IM.requests.get = get
        b = REAL_SOURCE_IMAGE(item())
        self.assertEqual(Image.open(io.BytesIO(b)).size, (1000, 600))
        self.assertFalse(any("badge" in u or "logo" in u for u in seen))

    def test_news_og_image(self):
        html = '<html><head><meta property="og:image" content="/img/cover.png"></head></html>'
        def get(url, **k):
            if url.endswith("/img/cover.png"): return Resp(200, "image/png", content=png(1200, 630))
            return Resp(200, "text/html", html)
        IM.requests.get = get
        b = REAL_SOURCE_IMAGE(item("ai_news", "news", "https://news.example.com/post"))
        self.assertIsNotNone(b); self.assertEqual(Image.open(io.BytesIO(b)).format, "JPEG")

    def test_rejects_small_transparent_wrong_type_and_extreme_ratio(self):
        for r in (Resp(200, "image/png", content=png(300, 200)), Resp(200, "image/png", content=png(800, 400, "RGBA")),
                  Resp(200, "text/html", content=b"x"), Resp(200, "image/png", content=png(2000, 400)), Resp(404)):
            IM.requests.get = lambda url, _r=r, **k: _r
            self.assertIsNone(IM._fetch_image("https://x.com/a.png"))

    def test_big_image_downscaled_to_1280(self):
        IM.requests.get = lambda url, **k: Resp(200, "image/png", content=png(2400, 1200))
        self.assertEqual(Image.open(io.BytesIO(IM._fetch_image("https://x.com/a.png"))).size, (1280, 640))

    def test_network_errors_give_none(self):
        import requests
        def boom(*a, **k): raise requests.ConnectionError("down")
        IM.requests.get = boom
        self.assertIsNone(REAL_SOURCE_IMAGE(item()))

class ChainT(unittest.TestCase):
    def test_source_image_first_and_gemini_not_called(self):
        og, os_, og2 = IM.source_image, IM.gemini_image, C.IMAGE_MODE
        IM.source_image = lambda cand: b"\xff\xd8SRC"
        def no(*a): raise AssertionError("Gemini не должен вызываться")
        IM.gemini_image = no
        built = {"fields": {"headline": "H", "body": "b", "image_prompt": "a glowing robot arm repairing a board"}, "cand": item()}
        try: b = IM.make_image(built)
        finally: IM.source_image, IM.gemini_image = og, os_
        self.assertEqual(b, b"\xff\xd8SRC"); self.assertEqual(built["image_source"], "Картинка из источника")

    def test_source_mode_skips_gemini_and_falls_to_card(self):
        og, os_ = IM.source_image, IM.gemini_image
        IM.source_image = lambda cand: None
        IM.gemini_image = lambda *a: (_ for _ in ()).throw(AssertionError("no"))
        C.IMAGE_MODE = "source"
        built = {"fields": {"headline": "Заголовок", "body": "b", "image_prompt": "a glowing robot arm repairing a board"}, "cand": item()}
        try: b = IM.make_image(built)
        finally: IM.source_image, IM.gemini_image = og, os_; C.IMAGE_MODE = "ai"
        self.assertEqual(b[:2], b"\xff\xd8"); self.assertIn("карточка", built["image_source"])

class TelegramRetryT(unittest.TestCase):
    def setUp(self):
        self.op, self.os = TG.requests.post, TG.time.sleep; TG.time.sleep = lambda s: None
    def tearDown(self):
        TG.requests.post, TG.time.sleep = self.op, self.os

    def test_getupdates_retries_then_succeeds(self):
        import requests
        n = []
        class R:
            def json(self): return {"ok": True, "result": [1]}
        def post(*a, **k):
            n.append(1)
            if len(n) < 3: raise requests.ConnectionError("reset")
            return R()
        TG.requests.post = post
        self.assertEqual(TG.api("t", "getUpdates", {}), [1]); self.assertEqual(len(n), 3)

    def test_getupdates_gives_tgerror_after_retries(self):
        import requests
        def post(*a, **k): raise requests.ConnectionError("reset")
        TG.requests.post = post
        with self.assertRaises(TG.TGError): TG.api("t", "getUpdates", {})

    def test_send_methods_not_retried_to_avoid_duplicates(self):
        import requests
        n = []
        def post(*a, **k): n.append(1); raise requests.ConnectionError("reset")
        TG.requests.post = post
        with self.assertRaises(requests.ConnectionError): TG.api("t", "sendPhoto", {"chat_id": 1})
        self.assertEqual(len(n), 1)

if __name__ == "__main__":
    unittest.main(verbosity=2)
