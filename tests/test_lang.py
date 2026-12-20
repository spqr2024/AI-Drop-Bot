"""Этап 4: /lang (русский и английский), английские промпты и проверки, кнопка перевода. Без сети."""
import os, re, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
from aidrop import bot as B, pipeline as P, i18n as I, config as C, state as ST, main as M

SRC_EN = ("Foo CLI 2.0 is an open-source command line agent for Python projects. When a test fails the agent reads the traceback, "
          "finds the likely cause and proposes a fix right in the terminal. Version 2.0 supports 12 test frameworks and Python 3.12. "
          "It is free to use under the MIT license. Install it with pip, open your project and run foo fix to start. " * 2)
GOOD_EN = {"headline": "Foo CLI fixes failing tests in your terminal",
           "body": "Tests failed and you do not feel like digging? 🛠️\n\n**Foo CLI 2.0** reads the error and proposes a fix without leaving the console.\n\nOpen source and free."}

def en_ctx(mode="full", **kw):
    ctx, api = T.mkctx(mode, **kw); ctx.s["lang"] = "en"; return ctx, api

class I18nT(unittest.TestCase):
    def test_both_languages_have_same_keys_and_placeholders(self):
        ru, en = I.STR["ru"], I.STR["en"]
        self.assertEqual(set(ru), set(en))
        for k in ru: self.assertEqual(set(re.findall(r"\{(\w+)\}", ru[k])), set(re.findall(r"\{(\w+)\}", en[k])), k)

    def test_t_falls_back_and_formats_only_with_args(self):
        self.assertEqual(I.t("xx", "restored"), I.t("ru", "restored"))
        self.assertIn("{", I.STR["ru"]["publish_fail"]); self.assertEqual(I.t("en", "publish_fail", err="X"), "❌ Could not publish: X")
        self.assertEqual([m["command"] for m in I.menu("en")][-1], "lang")

    def test_state_defaults_to_russian(self):
        self.assertEqual(ST.load()["lang"], "ru")

class LangCommandT(unittest.TestCase):
    def test_parse_lang(self):
        for text, want in (("/lang", "pick"), ("/lang en", "en"), ("/lang_en", "en"), ("/lang@my_bot English", "en"), ("/LANG RU", "ru"),
                           ("/lang русский", "ru"), ("/lang xx", "pick"), ("lang en", None), ("/language", None), ("/status", None), ("", None)):
            self.assertEqual(B.parse_lang(text), want, text)

    def test_switch_updates_menu_and_confirms_in_new_language(self):
        ctx, api = T.mkctx("off")
        B.handle_update(ctx, T.msg("/lang en"))
        self.assertEqual(ctx.s["lang"], "en"); self.assertEqual(ctx.s["menu_sig"], B.menu_signature("en"))
        cmds = api.of("setMyCommands")[-1]["commands"]
        self.assertEqual(cmds[0]["description"], "Post now: your topic or the bot's pick")
        self.assertIn("Language: English", api.of("sendMessage")[-1]["text"])
        B.handle_update(ctx, T.msg("/lang en"))
        self.assertIn("already English", api.of("sendMessage")[-1]["text"])
        B.handle_update(ctx, T.msg("/lang ru"))
        self.assertEqual(ctx.s["lang"], "ru"); self.assertIn("русском", api.of("sendMessage")[-1]["text"])

    def test_picker_buttons_mark_current_and_switch(self):
        ctx, api = T.mkctx("off")
        B.handle_update(ctx, T.msg("/lang"))
        kb = api.of("sendMessage")[-1]["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([b["callback_data"] for b in kb], ["lang:ru", "lang:en"]); self.assertTrue(kb[0]["text"].startswith("✅"))
        B.handle_update(ctx, T.cbq("lang:en"))
        self.assertEqual(ctx.s["lang"], "en")
        B.handle_update(ctx, T.cbq("lang:zz")); self.assertEqual(ctx.s["lang"], "en")          # неизвестный код игнорируется
        B.handle_update(ctx, T.cbq("lang:en", uid=777)); B.handle_update(ctx, T.msg("/lang ru", chat=777))
        self.assertEqual(ctx.s["lang"], "en")                                                  # чужие нажатия и команды не работают

    def test_interface_is_english_after_switch(self):
        ctx, api = en_ctx("off")
        for text, want in (("/help", "Commands:"), ("/status", "Mode: autoposts are off"), ("/stop_auto_post", "Autoposts were not on anyway"),
                           ("/auto_post", "Autoposts are on"), ("hello there", "I did not understand")):
            B.handle_update(ctx, T.msg(text)); self.assertIn(want, api.of("sendMessage")[-1]["text"], text)
        self.assertEqual(ctx.s["mode"], "full")

    def test_poll_refreshes_menu_when_language_changed(self):
        ctx, api = en_ctx("off"); ctx.s["menu_set"] = True; ctx.s["menu_sig"] = B.menu_signature("ru")
        orig = api.__class__.__call__
        def call(self, method, payload=None, files=None):
            if method == "getUpdates": self.calls.append((method, payload)); return []
            return orig(self, method, payload, files)
        api.__class__.__call__ = call
        try: B.poll(ctx)
        finally: api.__class__.__call__ = orig
        self.assertEqual(api.of("setMyCommands")[-1]["commands"][0]["description"], "Post now: your topic or the bot's pick")

class MenuAndPreviewT(unittest.TestCase):
    def _poll_calls(self, ctx, api):
        orig = api.__class__.__call__
        def call(self, method, payload=None, files=None):
            if method == "getUpdates": self.calls.append((method, payload)); return []
            return orig(self, method, payload, files)
        api.__class__.__call__ = call
        try: B.poll(ctx)
        finally: api.__class__.__call__ = orig

    def test_menu_refreshed_when_texts_change_and_not_otherwise(self):
        ctx, api = T.mkctx("off"); ctx.s["menu_set"] = True                   # старое состояние: флаг есть, отпечатка нет
        self._poll_calls(ctx, api)
        self.assertEqual(len(api.of("setMyCommands")), 1); self.assertIn("lang", [c["command"] for c in api.of("setMyCommands")[0]["commands"]])
        api.calls.clear(); self._poll_calls(ctx, api)
        self.assertEqual(api.of("setMyCommands"), [])                          # без изменений меню не трогаем
        ctx.s["menu_sig"] = "устаревшее меню"; self._poll_calls(ctx, api)
        self.assertEqual(len(api.of("setMyCommands")), 1)

    def test_preview_reads_owner_commands_first_and_answers_in_new_language(self):
        from aidrop import main as M
        sent, pending = [], [[{"update_id": 50, "message": {"chat": {"id": 42}, "text": "/lang en"}}]]
        orig = (M.TG.api, M.build_post, M.images.make_image, M.CO.collect_all)
        os.environ.update({"TELEGRAM_BOT_TOKEN": "t", "ADMIN_CHAT_ID": "42"})
        pool = [{**T.item(url=f"https://x.dev/{i}"), "score": 9 - i, "added": ST.now_utc().isoformat()} for i in range(3)]
        ST.save({"published": [], "pool": pool, "runs": {}, "alerts": {}, "drafts": {}, "mode": "off", "offset": 7, "awaiting": None, "draft_seq": 0})
        def api(token, m, p=None, files=None):
            sent.append((m, p))
            if m == "getUpdates": return pending.pop() if pending else []
            return {"message_id": 1, "photo": [{"file_id": "F"}]}
        M.TG.api = api
        M.build_post = lambda s, today, **k: {"cand": s["pool"][0], "fields": {"style": "молния", "lang": s.get("lang", "ru")}, "text": "t", "post": "x", "lint_left": []}
        M.images.make_image = lambda b: b"\xff\xd8x"; M.CO.collect_all = lambda token=None: []
        try: M.run_preview()
        finally: M.TG.api, M.build_post, M.images.make_image, M.CO.collect_all = orig
        st = ST.load()
        self.assertEqual((st["lang"], st["offset"]), ("en", 51))                  # /lang обработан и сохранён
        texts = [p["text"] for m, p in sent if m == "sendMessage"]
        self.assertIn("Language: English", texts[0]); self.assertTrue(texts[-1].startswith("👀 Preview")); self.assertIn("Pool 3", texts[-1])
        self.assertTrue(st["preview_seen"])

class EnglishPipelineT(unittest.TestCase):
    def test_write_uses_english_prompt_and_marks_language(self):
        got = {}
        def ask(p): got["p"] = p; return GOOD_EN
        f = P.write(T.item(cat="vibe_coding"), SRC_EN, ask, published=[], lang="en", style="молния")
        self.assertEqual(f["lang"], "en"); self.assertIn("POST FORMAT", got["p"]); self.assertIn("in a world where", got["p"])
        self.assertIn("A short news item", got["p"]); self.assertIn("700", got["p"]); self.assertNotIn("ФОРМАТ ПОСТА", got["p"])
        self.assertEqual(P.write(T.item(), SRC_EN, lambda p: GOOD_EN, lang="ru")["lang"], "ru")
        for st in P.STYLES: self.assertIn(st, P.STYLES_EN)

    def test_render_english_footer_and_hashtags(self):
        post = P.render({**GOOD_EN, "lang": "en"}, T.item(cat="vibe_coding"))
        self.assertIn("#VibeCoding", post); self.assertNotIn("#Вайбкодинг", post)
        self.assertTrue(any(l in post for l in P.LINK_LABELS_EN)); self.assertFalse(any(l in post for l in P.LINK_LABELS))
        ru = P.render({**T.GOOD}, T.item(cat="vibe_coding"))
        self.assertIn("#Вайбкодинг", ru)

    def test_english_lint(self):
        self.assertEqual(P.lint({**GOOD_EN, "lang": "en"}), [])
        bad_heads = ("Foo CLI automates your tests", "Fix tests effortlessly", "Foo CLI, Bar and more", "Next-level testing", "A unique tool for tests")
        for h in bad_heads:
            self.assertTrue(P.lint({"headline": h, "body": "Fine body text 🚀", "lang": "en"}), h)
        probs = P.lint({"headline": "H", "style": "список", "body": "Hook\n• One\nEnd", "lang": "en"})
        self.assertTrue(any("list" in p for p in probs)); self.assertFalse(any("список" in p for p in probs))
        self.assertTrue(any("file names" in p for p in P.lint({"headline": "H", "body": "See setup.md now", "lang": "en"})))
        self.assertEqual(P.lint({"headline": "H", "body": "Runs on Node.js 🚀", "lang": "en"}), [])
        self.assertTrue(any("too long" in p for p in P.lint({"headline": "H", "body": "word " * 200, "lang": "en"})))

    def test_check_names_en(self):
        src = "Foo CLI 2.0 reads the traceback. GitHub Actions is supported. Version 3.12 of Python."
        self.assertEqual(P.check_names_en("Foo CLI 2.0 works with GitHub Actions and Python 3.12.", src), [])
        self.assertEqual(P.check_names_en("It reads errors and proposes a fix. Tests fail. Open source and free.", src), [])     # обычные слова не флагуются
        self.assertEqual(P.check_names_en("Works with BarPro and the Zeta engine.", src), ["BarPro", "Zeta"])
        self.assertEqual(P.check_names_en("Uses OpenGL for rendering", src), ["OpenGL"])
        self.assertEqual(P.check_names_en("Pairs with Foo CLI.\n• Zorp is included", src), [])        # начало предложения и строки — не имена
        # регрессия (selfcheck): первое слово строки после эмодзи, «• » и тире — тоже начало, даже если строка выше кончилась не точкой
        self.assertEqual(P.check_names_en("Foo CLI is out 🚀\n• Tired of broken builds?\n— Open the docs\n💡 Simple setup", src), [])
        self.assertEqual(P.check_names_en("Foo CLI is out and Tired builds", src), ["Tired"])             # а посреди предложения заглавное чужое слово по-прежнему флагуется
        self.assertEqual(P.check_names("Работает в FooBar", src, "ru"), ["FooBar"])

    def test_verify_english(self):
        ok, why = P.verify({**GOOD_EN, "lang": "en"}, T.item(), SRC_EN, lambda p: {"supported": True}, lambda u: True)
        self.assertTrue(ok, why)
        ok, why = P.verify({"headline": "Foo CLI чинит тесты", "body": "Агент делает патч для Foo CLI 2.0 в терминале", "lang": "en"},
                           T.item(), SRC_EN, lambda p: {"supported": True}, lambda u: True)
        self.assertFalse(ok); self.assertTrue(any("not in English" in w for w in why))
        bad = {**GOOD_EN, "lang": "en", "body": "It is 10 times faster than BarPro."}
        ok, why = P.verify(bad, T.item(), SRC_EN, lambda p: {"supported": True}, lambda u: True)
        self.assertFalse(ok); self.assertTrue(any("numbers" in w for w in why) and any("names" in w for w in why))
        prompts = []
        P.verify({**GOOD_EN, "lang": "en"}, T.item(), SRC_EN, lambda p: prompts.append(p) or {"supported": False, "issues": ["x"]}, lambda u: True)
        self.assertIn("fact-checker", prompts[0])

    def test_build_post_follows_state_language(self):
        seen = []
        def ask(p):
            seen.append(p)
            if "fact-checker" in p: return {"supported": True}
            return GOOD_EN
        s = {"published": [], "pool": [{**T.item(cat="github"), "score": 9}], "runs": {}, "alerts": {}, "lang": "en"}
        b = M.build_post(s, "2026-01-01", ask=ask, fetch=lambda i: SRC_EN, link_check=lambda u: True, cap=False)
        self.assertEqual(b["fields"]["lang"], "en"); self.assertIn("#GitHub", b["post"]); self.assertTrue(any("POST FORMAT" in p for p in seen))

    def test_rewrite_and_wants_new_post_english(self):
        got = {}
        new = P.rewrite({**GOOD_EN, "lang": "en"}, "make it shorter", SRC_EN, lambda p: got.update(p=p) or {"headline": "H", "body": "B"})
        self.assertEqual(new["headline"], "H"); self.assertIn("OWNER REQUEST", got["p"])
        self.assertEqual(P.emojis(new["body"]), P.emojis(GOOD_EN["body"])[:1])               # эмодзи не пропали после правки
        gone = P.rewrite({**GOOD_EN, "lang": "en"}, "remove the emoji", SRC_EN, lambda p: {"headline": "H", "body": "B"})
        self.assertEqual(gone["body"], "B")                                                  # а если владелец просит убрать — убираем
        for t in ("all", "everything", "from scratch", "write a new post", "redo all"): self.assertTrue(P.wants_new_post(t), t)
        for t in ("make it shorter", "add an emoji", "remove the last paragraph"): self.assertFalse(P.wants_new_post(t), t)

    def test_tighten_uses_english_instruction(self):
        got = {}
        P.tighten({**GOOD_EN, "lang": "en"}, ["problem"], SRC_EN, lambda p: got.update(p=p) or {"headline": "H", "body": "B"})
        self.assertIn("Rewrite the post to remove these problems", got["p"])

class TranslateT(unittest.TestCase):
    def _ask(self, result=None, log=None):
        def ask(p):
            if log is not None: log.append(p)
            if "TRANSLATE POST" in p: return result if result is not None else {"headline": "Foo 2.0 fixes failing tests", "body": "Tests failed? **Foo 2.0** proposes a fix in the terminal 🛠️", "card_text": "Foo 2.0 fixes tests"}
            if "OWNER REQUEST" in p: return {"headline": "Short", "body": "Short body about Foo 2.0 🛠️"}
            return {"supported": True} if "фактчекер" in p or "fact-checker" in p else T.GOOD
        return ask

    def _draft(self, ctx, img_source=None):
        built = {"cand": T.item(), "fields": {**T.GOOD, "style": "молния", "lang": "ru", "card_text": "Foo без облака"}, "text": T.SRC,
                 "post": P.render({**T.GOOD, "lang": "ru"}, T.item()), "image_source": img_source}
        return B.deliver_draft(ctx, built)

    def test_buttons_offer_the_other_language(self):
        ru = B.keyboard("d1", "ru", "ru")["inline_keyboard"][1]; self.assertEqual((ru[1]["callback_data"], ru[1]["text"]), ("tr:d1", "🌐 На английский"))
        self.assertEqual(B.keyboard("d1", "ru", "en")["inline_keyboard"][1][1]["text"], "🌐 На русский")
        self.assertEqual(B.keyboard("d1", "en", "ru")["inline_keyboard"][1][1]["text"], "🌐 To English")
        self.assertEqual(B.keyboard("d1", "en", "en")["inline_keyboard"][1][1]["text"], "🌐 To Russian")
        self.assertEqual(B.keyboard("d1")["inline_keyboard"][1][0]["callback_data"], "edit:d1")

    def test_translate_creates_new_draft_in_other_language_with_same_photo(self):
        log = []
        ctx, api = T.mkctx("full", ask=self._ask(log=log), image=lambda b: b"\xff\xd8J")
        did = self._draft(ctx); api.calls.clear()
        B.handle_update(ctx, T.cbq(f"tr:{did}"))
        old, new_id = ctx.s["drafts"][did], f"d{ctx.s['draft_seq']}"; new = ctx.s["drafts"][new_id]
        self.assertEqual((old["status"], new["status"], new["fields"]["lang"]), ("replaced", "pending", "en"))
        photos = api.of("sendPhoto"); self.assertEqual(len(photos), 1); self.assertEqual(photos[0]["photo"], "FID")          # та же картинка
        cap = photos[0]["caption"]; self.assertIn("#GitHub", cap); self.assertIn("<b>Foo 2.0</b>", cap); self.assertTrue(any(l in cap for l in P.LINK_LABELS_EN))
        self.assertTrue(any("TRANSLATE POST" in p and "Russian" in p and "English" in p for p in log))
        self.assertEqual(photos[0]["reply_markup"]["inline_keyboard"][1][1]["text"], "🌐 На русский")                       # обратная кнопка
        self.assertEqual(len(ctx.s["published"]), 1)                                                                          # история не дублируется
        self.assertFalse([p for p in api.of("sendMessage") if "⚠️" in p.get("text", "")])                                      # предупреждений нет

    def test_generated_card_is_rebuilt_with_translated_text(self):
        made = []
        def img(b): made.append(b["fields"].get("card_text")); b["image_source"] = "карточка (режим card)"; return b"\xff\xd8J"
        ctx, api = T.mkctx("full", ask=self._ask(), image=img)
        did = self._draft(ctx, "карточка (режим card)"); made.clear(); api.calls.clear()
        B.handle_update(ctx, T.cbq(f"tr:{did}"))
        self.assertEqual(made, ["Foo 2.0 fixes tests"])                                       # обложка пересоздана с английской фразой
        self.assertTrue(api.of("sendPhoto")[0]["_files"])                                      # загружена новая картинка, не прежний file_id

    def test_translate_there_and_back_and_stale_button(self):
        ctx, api = T.mkctx("full", ask=self._ask(), image=lambda b: b"\xff\xd8J")
        did = self._draft(ctx)
        B.handle_update(ctx, T.cbq(f"tr:{did}")); en_id = f"d{ctx.s['draft_seq']}"
        ctx.ask = self._ask({"headline": "Foo 2.0 чинит тесты", "body": "Тесты упали? **Foo 2.0** предлагает исправление в терминале 🛠️"})
        B.handle_update(ctx, T.cbq(f"tr:{en_id}")); ru_id = f"d{ctx.s['draft_seq']}"
        self.assertEqual([ctx.s["drafts"][k]["status"] for k in (did, en_id, ru_id)], ["replaced", "replaced", "pending"])
        self.assertEqual([ctx.s["drafts"][k]["fields"]["lang"] for k in (did, en_id, ru_id)], ["ru", "en", "ru"])
        self.assertEqual(len(ctx.s["published"]), 1)
        B.handle_update(ctx, T.cbq(f"tr:{did}"))                                               # кнопка уже заменённого черновика
        self.assertIn("уже обработан", api.of("sendMessage")[-1]["text"])

    def test_rewrite_of_english_draft_uses_english_prompt(self):
        log = []
        ctx, api = T.mkctx("full", ask=self._ask(log=log), image=lambda b: b"\xff\xd8J")
        did = self._draft(ctx)
        B.handle_update(ctx, T.cbq(f"tr:{did}")); en_id = f"d{ctx.s['draft_seq']}"
        B.handle_update(ctx, T.cbq(f"redo:{en_id}")); B.handle_update(ctx, T.msg("сделай короче"))
        self.assertTrue(any("OWNER REQUEST" in p and "сделай короче" in p for p in log))
        self.assertEqual(ctx.s["drafts"][f"d{ctx.s['draft_seq']}"]["fields"]["lang"], "en")

    def test_invented_numbers_and_failures_are_reported(self):
        ctx, api = T.mkctx("full", ask=self._ask({"headline": "Foo is 50 times faster", "body": "Runs 50 times faster than BarPro 🚀"}), image=lambda b: b"\xff\xd8J")
        did = self._draft(ctx); api.calls.clear()
        B.handle_update(ctx, T.cbq(f"tr:{did}"))
        warn = [p["text"] for p in api.of("sendMessage") if "Проверь перевод" in p.get("text", "")]
        self.assertEqual(len(warn), 1); self.assertIn("50", warn[0]); self.assertEqual(len(api.of("sendPhoto")), 1)
        from aidrop import llm
        ctx2, api2 = T.mkctx("full", ask=self._ask({"headline": "", "body": ""}), image=lambda b: b"\xff\xd8J")
        d2 = self._draft(ctx2); api2.calls.clear(); B.handle_update(ctx2, T.cbq(f"tr:{d2}"))
        self.assertIn("Не получилось перевести", api2.of("sendMessage")[-1]["text"]); self.assertEqual(ctx2.s["drafts"][d2]["status"], "pending")
        def boom(p): raise llm.LLMError("429")
        ctx3, api3 = en_ctx("full", ask=boom, image=lambda b: b"\xff\xd8J")
        d3 = self._draft(ctx3); api3.calls.clear(); B.handle_update(ctx3, T.cbq(f"tr:{d3}"))
        self.assertIn("unavailable", api3.of("sendMessage")[-1]["text"]); self.assertEqual(ctx3.s["drafts"][d3]["status"], "pending")

    def test_translation_that_overflows_caption_is_shortened(self):
        long = {"headline": "Foo 2.0 fixes failing tests", "body": "Foo 2.0 proposes a fix. " * 60}
        log = []
        ctx, api = T.mkctx("full", ask=self._ask(long, log), image=lambda b: b"\xff\xd8J")
        did = self._draft(ctx); api.calls.clear()
        B.handle_update(ctx, T.cbq(f"tr:{did}"))
        self.assertTrue(any("Shorten it so that the whole post" in p for p in log))
        photos = api.of("sendPhoto"); self.assertEqual(len(photos), 1); self.assertIn("caption", photos[0])

class EnglishInterfaceFlowsT(unittest.TestCase):
    def test_edit_flow_messages_in_english(self):
        ctx, api = en_ctx("full", image=lambda b: b"\xff\xd8J")
        built = {"cand": T.item(), "fields": {**GOOD_EN, "lang": "en", "style": "молния"}, "text": SRC_EN, "post": P.render({**GOOD_EN, "lang": "en"}, T.item())}
        did = B.deliver_draft(ctx, built); api.calls.clear()
        B.handle_update(ctx, T.cbq(f"edit:{did}"))
        first = api.of("sendMessage")[0]
        self.assertIn("Telegram limit", first["text"]); self.assertEqual(first["reply_markup"]["inline_keyboard"][0][0]["text"], "↩️ Cancel")
        api.calls.clear(); B.handle_update(ctx, T.msg("Headline\n" + "word " * 300))
        msg = api.of("sendMessage")[-1]["text"]; self.assertIn("over the limit", msg); self.assertIn("1024", msg)
        api.calls.clear(); B.handle_update(ctx, T.msg("Headline only"))
        self.assertIn("headline (first line) and a text", api.of("sendMessage")[-1]["text"])
        api.calls.clear(); B.handle_update(ctx, T.msg("Headline\nWorks 77 times faster with BarPro"))
        warn = [p["text"] for p in api.of("sendMessage") if "⚠️" in p.get("text", "")]
        self.assertEqual(len(warn), 1); self.assertIn("numbers", warn[0]); self.assertIn("BarPro", warn[0])
        B.handle_update(ctx, T.cbq(f"cancel:d{ctx.s['draft_seq']}")); self.assertIn("Nothing to cancel", api.of("sendMessage")[-1]["text"])

    def test_publish_and_buttons_in_english(self):
        ctx, api = en_ctx("full")
        built = {"cand": T.item(), "fields": {**GOOD_EN, "lang": "en"}, "text": SRC_EN, "post": P.render({**GOOD_EN, "lang": "en"}, T.item())}
        did = B.deliver_draft(ctx, built)
        kb = api.of("sendMessage")[0]["reply_markup"]["inline_keyboard"]
        self.assertEqual([b["text"] for b in kb[0]], ["✅ Publish", "🔄 Rewrite"]); self.assertEqual(kb[1][0]["text"], "✏️ Edit")
        B.handle_update(ctx, T.cbq(f"pub:{did}"))
        self.assertIn("Published to the channel", api.of("sendMessage")[-1]["text"])
        B.handle_update(ctx, T.cbq(f"pub:{did}")); self.assertIn("already been handled", api.of("sendMessage")[-1]["text"])

    def test_lint_note_to_owner_in_english(self):
        ctx, api = en_ctx("full", pool=[{**T.item(), "score": 9}])
        orig = M.build_post
        M.build_post = lambda *a, **k: {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": P.render(T.GOOD, T.item()), "lint_left": ["x problem"]}
        try: M._do_slot("publish", ctx.s, ctx, "2026-01-01", False, None)
        finally: M.build_post = orig
        self.assertIn("style check found issues", api.of("sendMessage")[-1]["text"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
