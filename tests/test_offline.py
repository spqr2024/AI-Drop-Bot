import os, sys, tempfile, unittest, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["AIDROP_STATE"] = os.path.join(tempfile.mkdtemp(), "state.json")
from aidrop import pipeline as P, main as M, state as ST, collect as CO, config as C

SRC = ("Acme released Foo 2.0, an open-source coding agent that runs locally. " * 8 +
       "The release adds 3 new commands and supports Python and Rust. " * 3)

def item(title="Acme releases Foo 2.0", url="https://acme.dev/foo?utm_source=x", cat="github"):
    i = CO.mk(title, url, "t", dt.datetime.now(dt.timezone.utc), "desc", 100, "news")
    return {**i, "score": 9, "category": cat}

GOOD = {"headline": "Acme выпустила Foo 2.0",
        "body": "Вышел **Foo 2.0** — локальный open-source агент для кода. Работает без облака 🔒\n\nМожно попробовать на Python и Rust, добавлено 3 команды."}

class T(unittest.TestCase):
    def test_normalize_and_dup(self):
        a = item()
        self.assertEqual(a["url"], "https://acme.dev/foo")
        self.assertTrue(P.is_duplicate(a, [{"id": "z", "url": "https://acme.dev/foo", "title": ""}]))
        self.assertTrue(P.is_duplicate(a, [{"id": "z", "url": "https://other", "title": "Acme releases Foo 2.0 today"}]))
        self.assertFalse(P.is_duplicate(a, [{"id": "z", "url": "https://other", "title": "Totally different thing here"}]))

    def test_verify_ok(self):
        ok, r = P.verify(GOOD, item(), SRC, lambda p: {"supported": True}, lambda u: True)
        self.assertTrue(ok, r)

    def test_verify_rejects_invented_number_and_name(self):
        bad = {**GOOD, "body": "Ускоряет работу в 10 раз, как в Bar Pro."}
        ok, r = P.verify(bad, item(), SRC, lambda p: {"supported": True}, lambda u: True)
        self.assertFalse(ok); self.assertTrue(any("числа" in x for x in r) and any("названия" in x for x in r))

    def test_verify_rejects_dead_link_and_llm_no(self):
        self.assertFalse(P.verify(GOOD, item(), SRC, lambda p: {"supported": True}, lambda u: False)[0])
        self.assertFalse(P.verify(GOOD, item(), SRC, lambda p: {"supported": False, "issues": ["x"]}, lambda u: True)[0])

    def test_render_escapes_html(self):
        f = {**GOOD, "body": "a <b> & c"}
        self.assertIn("a &lt;b&gt; &amp; c", P.render(f, item()))

    def test_slots_dst(self):
        # лето: 09:10 UTC = 12:10 Киев; зима: 10:10 UTC = 12:10 Киев
        self.assertEqual(M.current_slot(dt.datetime(2026, 7, 1, 9, 10, tzinfo=dt.timezone.utc))[2], "publish")
        self.assertEqual(M.current_slot(dt.datetime(2026, 12, 1, 10, 10, tzinfo=dt.timezone.utc))[2], "publish")
        self.assertIsNone(M.current_slot(dt.datetime(2026, 12, 1, 4, 10, tzinfo=dt.timezone.utc))[2])  # 06:10 Киев

    def test_full_flow_and_no_repeat(self):
        s = {"published": [], "pool": [], "runs": {}, "alerts": {}, "drafts": {}, "mode": "off", "offset": 0, "awaiting": None, "draft_seq": 0}
        items = [item(), item("Other thing about Baz", "https://baz.dev/x", "ai_tools")]
        def ask(prompt):
            if "Оцени каждого кандидата" in prompt:
                return {"items": [{"id": i["id"], "score": 8, "category": "ai_news"} for i in items]}
            if "фактчекер" in prompt: return {"supported": True}
            return GOOD
        M.do_collect(s, ask=ask, items=items)
        self.assertEqual(len(s["pool"]), 2)
        sent = []
        today = ST.now_utc().strftime("%Y-%m-%d")
        post = M.do_publish(s, today, ask=ask, fetch=lambda i: SRC, link_check=lambda u: True,
                            sender=lambda t: sent.append(t) or 42)
        self.assertIsNotNone(post); self.assertEqual(len(sent), 1)
        self.assertEqual(s["published"][0]["message_id"], 42)
        # повторный сбор тех же материалов не вернёт опубликованное
        M.do_collect(s, ask=ask, items=items[:1])
        self.assertTrue(all(p["id"] != s["published"][0]["id"] for p in s["pool"]))

    def test_skip_when_nothing_good(self):
        s = {"published": [], "pool": [{**item(), "score": 5}], "runs": {}, "alerts": {}}
        r = M.do_publish(s, "2026-01-01", ask=lambda p: {}, fetch=lambda i: SRC, sender=lambda t: 1)
        self.assertIsNone(r)

    def test_daily_cap(self):
        today = ST.now_utc().strftime("%Y-%m-%d")
        s = {"published": [{"ts": today + "T10:00:00"}] * 2, "pool": [item()], "runs": {}, "alerts": {}}
        self.assertIsNone(M.do_publish(s, today, ask=lambda p: {}, fetch=lambda i: SRC, sender=lambda t: 1))


class LLMT(unittest.TestCase):
    def test_error_reports_status_and_skips_retry_on_4xx(self):
        from aidrop import llm
        llm._down.clear()
        class R:  # имитация ответа 404
            status_code = 404; text = '{"error":"model not found"}'
        calls = []
        orig = llm._gemini
        llm._gemini = lambda p, k: (calls.append(1), R())[1]
        os.environ["GEMINI_API_KEY"] = " k \n"; os.environ.pop("GROQ_API_KEY", None)
        try:
            with self.assertRaises(llm.LLMError) as cm:
                llm.ask_json("x")
        finally:
            llm._gemini = orig
        self.assertIn("HTTP 404", str(cm.exception)); self.assertEqual(len(calls), 1)


class FallbackT(unittest.TestCase):
    def test_rss_text_used_when_page_blocked(self):
        import requests
        orig = CO.fetch_source_text
        def blocked(it, token=None): raise requests.HTTPError("403")
        CO.fetch_source_text = blocked
        try:
            it = {**item(), "text": SRC}
            self.assertEqual(CO.get_source_text(it).count("Acme"), SRC.count("Acme") + it["summary"].count("Acme"))
            with self.assertRaises(RuntimeError):
                CO.get_source_text({**item(), "text": "коротко"})
        finally:
            CO.fetch_source_text = orig

    def test_blocked_domain_skipped_after_failure(self):
        a = {**item("A thing one", "https://blocked.com/1"), "score": 9}
        b = {**item("B thing two", "https://blocked.com/2"), "score": 9}
        c = {**item("C other news", "https://ok.com/3"), "score": 8}
        s = {"published": [], "pool": [a, b, c], "runs": {}, "alerts": {}}
        seen = []
        def fetch(it):
            seen.append(it["url"])
            if "blocked.com" in it["url"]: raise RuntimeError("403")
            return SRC
        def ask(p): return {"supported": True} if "фактчекер" in p else GOOD
        M.do_publish(s, "2026-01-01", ask=ask, fetch=fetch, link_check=lambda u: True, sender=lambda t: 7)
        self.assertEqual(seen, ["https://blocked.com/1", "https://ok.com/3"])


class BreakerT(unittest.TestCase):
    def test_overloaded_provider_skipped_after_first_failure(self):
        from aidrop import llm
        llm._down.clear()
        class R503: status_code = 503; text = "busy"
        class OK:
            status_code = 200
            def json(self): return {"choices": [{"message": {"content": '{"a": 1}'}}]}
        g = []
        og, oq, sl = llm._gemini, llm._groq, llm.time.sleep
        llm._gemini = lambda p, k: (g.append(1), R503())[1]
        llm._groq = lambda p, k: OK()
        llm.time.sleep = lambda s: None
        os.environ["GEMINI_API_KEY"] = "k"; os.environ["GROQ_API_KEY"] = "k"; os.environ["LLM_ORDER"] = "gemini,groq"
        try:
            self.assertEqual(llm.ask_json("x"), {"a": 1})
            self.assertEqual(llm.ask_json("y"), {"a": 1})
        finally:
            llm._gemini, llm._groq, llm.time.sleep = og, oq, sl
            llm._down.clear(); os.environ.pop("LLM_ORDER", None)
        self.assertEqual(len(g), 3)   # только 3 попытки первого вызова, второй вызов Gemini не трогает



class RegressionT(unittest.TestCase):
    def test_decimal_comma_and_trailing_dot(self):
        src = "Latency dropped by 2.9 percent, memory 1.5 GB. The Tool Retrieval feature is in preview."
        self.assertEqual(P.check_numbers("Задержка упала на 2,9%, память 1,5 ГБ", src), [])
        self.assertEqual(P.check_numbers("Рост на 7,3%", src), ["7,3"])
        self.assertEqual(P.check_latin_names("Функция Tool Retrieval.", src), [])
        self.assertEqual(P.check_latin_names("Работает в FooBar.", src), ["FooBar"])

    def test_retry_after_parsing(self):
        from aidrop import llm
        class R: text = "Please try again in 14.114999999s. Need more"; headers = {}
        self.assertAlmostEqual(llm._retry_after(R), 15.115, places=2)
        class R2: text = "try again in 1m2.5s"; headers = {}
        self.assertAlmostEqual(llm._retry_after(R2), 63.5, places=1)

    def test_llm_outage_returns_candidate_to_pool(self):
        from aidrop import llm
        s = {"published": [], "pool": [{**item(), "score": 9}], "runs": {}, "alerts": {}}
        def boom(p): raise llm.LLMError("429")
        M.do_publish(s, "2026-01-01", ask=boom, fetch=lambda i: SRC, sender=lambda t: 1)
        self.assertEqual(len(s["pool"]), 1)



# ======== интерактивные режимы ========
from aidrop import bot as B

class FakeTG:
    def __init__(self): self.calls = []; self.n = 100
    def __call__(self, method, payload=None, files=None):
        self.calls.append((method, {**(payload or {}), **({"_files": True} if files else {})}))
        if method == "sendMessage": self.n += 1; return {"message_id": self.n}
        if method == "sendPhoto": self.n += 1; return {"message_id": self.n, "photo": [{"file_id": "S"}, {"file_id": "FID"}]}
        if method == "copyMessage": return {"message_id": 900}
        return {}
    def to(self, chat):
        return [p for m in ("sendMessage", "sendPhoto") for p in self.of(m) if p.get("chat_id") == chat]
    def of(self, m): return [p for (x, p) in self.calls if x == m]

def mkctx(mode="full", pool=None, ask=None, image=None):
    s = {"published": [], "pool": pool or [], "runs": {}, "alerts": {}, "drafts": {}, "mode": mode,
         "offset": 0, "awaiting": None, "draft_seq": 0}
    api = FakeTG()
    ask = ask or (lambda p: {"supported": True} if "фактчекер" in p else GOOD)
    ctx = B.Ctx(s=s, api=api, channel="@chan", owner="42", ask=ask, link_check=lambda u: True, fetch=lambda i: SRC, image=image,
                build=lambda: M.build_post(s, "2026-01-01", ask=ask, fetch=lambda i: SRC, link_check=lambda u: True, cap=False))
    return ctx, api

def msg(text, chat=42): return {"update_id": 1, "message": {"chat": {"id": chat}, "text": text}}
def cbq(data, uid=42): return {"update_id": 2, "callback_query": {"id": "q", "from": {"id": uid}, "data": data}}

class BotT(unittest.TestCase):
    def test_commands_and_mode_switch(self):
        ctx, api = mkctx("off")
        for text, mode in (("/auto_post", "full"), ("/stop_auto_post", "off"), ("/auto post", "full"), ("stop auto post", "off"),
                           ("/auto_post@example_bot", "full"), ("/stop_auto_post", "off"),
                           ("/make_full_post", "full"), ("/stop_full_post", "off"), ("/create_post", "full"), ("stop create post", "off")):   # старые имена работают
            B.handle_update(ctx, msg(text)); self.assertEqual(ctx.s["mode"], mode, text)
        B.handle_update(ctx, msg("/stop_auto_post"))            # уже выключен — не падает
        self.assertIn("не были включены", api.of("sendMessage")[-1]["text"])

    def test_foreign_chat_ignored(self):
        ctx, api = mkctx("off")
        B.handle_update(ctx, msg("/make_full_post", chat=777))
        B.handle_update(ctx, cbq("pub:d1", uid=777))
        self.assertEqual(ctx.s["mode"], "off"); self.assertEqual(api.calls, [])

    def _draft(self, ctx):
        built = {"cand": item(), "fields": GOOD, "text": SRC, "post": P.render(GOOD, item())}
        return B.deliver_draft(ctx, built)

    def test_full_mode_buttons_and_publish_once(self):
        ctx, api = mkctx("full"); did = self._draft(ctx)
        sent = api.of("sendMessage")[0]
        self.assertEqual([b["callback_data"] for b in sent["reply_markup"]["inline_keyboard"][0]], [f"pub:{did}", f"redo:{did}"])
        B.handle_update(ctx, cbq(f"pub:{did}"))
        ch = api.to("@chan"); self.assertEqual(len(ch), 1)
        self.assertEqual(ch[0]["link_preview_options"], {"is_disabled": True})     # ссылка без предпросмотра
        self.assertEqual(ctx.s["drafts"][did]["status"], "published")
        B.handle_update(ctx, cbq(f"pub:{did}"))                  # повторное нажатие
        self.assertEqual(len(api.to("@chan")), 1)

    def test_rewrite_keeps_all_buttons(self):
        ctx, api = mkctx("full"); did = self._draft(ctx)
        B.handle_update(ctx, cbq(f"redo:{did}")); B.handle_update(ctx, msg("сделай короче"))
        last = api.of("sendMessage")[-1]
        self.assertEqual([b["callback_data"][:4] for b in last["reply_markup"]["inline_keyboard"][0]], ["pub:", "redo"])
        self.assertEqual(ctx.s["drafts"][did]["status"], "replaced")

    def test_old_draft_mode_in_state_becomes_full(self):
        import json
        ST.save({**ST.load(), "mode": "draft"})
        self.assertEqual(ST.load()["mode"], "full")

    def test_redo_with_instruction_rewrites_same_item(self):
        new = {**GOOD, "headline": "Короче: Foo 2.0"}
        def ask(p):
            if "фактчекер" in p: return {"supported": True}
            if "ПРОСЬБА ВЛАДЕЛЬЦА" in p: return new
            return GOOD
        ctx, api = mkctx("full", ask=ask); did = self._draft(ctx)
        B.handle_update(ctx, cbq(f"redo:{did}"))
        self.assertEqual(ctx.s["awaiting"], {"draft": did}); self.assertEqual(ctx.s["drafts"][did]["status"], "rework")
        B.handle_update(ctx, msg("сделай заголовок короче"))
        self.assertIsNone(ctx.s["awaiting"]); self.assertEqual(ctx.s["drafts"][did]["status"], "replaced")
        last = api.of("sendMessage")[-1]
        self.assertIn("Короче: Foo 2.0", last["text"]); self.assertIn("reply_markup", last)
        self.assertEqual(len(ctx.s["published"]), 1)             # история не дублируется

    def test_redo_all_builds_new_post(self):
        other = {**item("Brand new gadget Baz", "https://baz.dev/z"), "score": 9}
        ctx, api = mkctx("full", pool=[other]); did = self._draft(ctx)
        B.handle_update(ctx, cbq(f"redo:{did}")); B.handle_update(ctx, msg("всё"))
        self.assertEqual(ctx.s["drafts"][did]["status"], "replaced")
        self.assertEqual(len(ctx.s["drafts"]), 2); self.assertEqual(ctx.s["published"][-1]["counted"], False)

    def test_wants_new_post(self):
        for t in ("всё", "Все", "переделай всё", "с нуля", "напиши новый пост"): self.assertTrue(P.wants_new_post(t), t)
        for t in ("сделай всё короче", "добавь эмодзи", "убери последний абзац"): self.assertFalse(P.wants_new_post(t), t)

    def test_rewrite_keeps_owner_facts_allowed(self):
        # число из правки владельца допустимо, выдуманное моделью — нет
        f = {**GOOD, "body": "Попробуйте уже сегодня, цена 99 долларов."}
        ok, _ = P.verify(f, item(), SRC + "\nПравки владельца: цена 99 долларов", lambda p: {"supported": True}, lambda u: True)
        self.assertTrue(ok)
        ok, _ = P.verify(f, item(), SRC, lambda p: {"supported": True}, lambda u: True)
        self.assertFalse(ok)

    def test_poll_advances_offset_and_survives_bad_update(self):
        ctx, api = mkctx("off")
        ups = [{"update_id": 10, "message": {"chat": {"id": 42}, "text": "/make_full_post"}}, {"update_id": 11, "bogus": 1},
               {"update_id": 12, "message": {"chat": {"id": 42}, "text": "/stop_full_post"}}]
        orig = api.__class__.__call__
        def call(self, method, payload=None, files=None):
            if method == "getUpdates": self.calls.append((method, payload)); return ups
            return orig(self, method, payload, files)
        api.__class__.__call__ = call
        try: n = B.poll(ctx)
        finally: api.__class__.__call__ = orig
        self.assertEqual((n, ctx.s["offset"], ctx.s["mode"]), (3, 13, "off"))

    def test_slot_delivers_draft_only_when_mode_on(self):
        ctx, api = mkctx("off", pool=[{**item(), "score": 9}])
        s = ctx.s
        M._do_slot("publish", s, ctx, "2026-01-01", False, None)
        self.assertEqual(api.of("sendMessage"), [])              # режим off — молчим
        s["mode"] = "full"
        M._do_slot("publish", s, ctx, "2026-01-01", False, None)
        self.assertEqual(len(api.of("sendMessage")), 1)

class ListenT(unittest.TestCase):
    def _fake_updates(self, api, batches):
        it = iter(batches); orig = api.__class__.__call__
        def call(self, method, payload=None, files=None):
            if method == "getUpdates":
                self.calls.append((method, payload)); return next(it, [])
            return orig(self, method, payload, files)
        api.__class__.__call__ = call
        return orig

    def test_window_ends_early_after_publish(self):
        ctx, api = mkctx("full")
        did = BotT._draft(None, ctx)
        orig = self._fake_updates(api, [[], [{"update_id": 5, "callback_query": {"id": "q", "from": {"id": 42}, "data": f"pub:{did}"}}]])
        t = [0.0]
        try: B.listen(ctx, clock=lambda: (t.__setitem__(0, t[0] + 10), t[0])[1], sleep=lambda s: None)
        finally: api.__class__.__call__ = orig
        self.assertEqual(len(api.to("@chan")), 1)
        self.assertEqual(len(api.of("getUpdates")), 2)                 # остановились сразу после публикации
        self.assertTrue(all("окно" not in p.get("text", "").lower() for p in api.of("sendMessage")))

    def test_window_expires_with_notice(self):
        ctx, api = mkctx("full"); BotT._draft(None, ctx)
        orig = self._fake_updates(api, [])
        t = [0.0]
        try: B.listen(ctx, clock=lambda: (t.__setitem__(0, t[0] + 600), t[0])[1], sleep=lambda s: None)
        finally: api.__class__.__call__ = orig
        self.assertIn("Окно ожидания закончилось", api.of("sendMessage")[-1]["text"])

    def test_old_draft_does_not_hold_window(self):
        ctx, api = mkctx("full"); did = BotT._draft(None, ctx)
        ctx.s["drafts"][did]["ts"] = "2020-01-01T00:00:00+00:00"
        self.assertFalse(B.open_drafts(ctx.s, ST.now_utc()))

class ManualRunT(unittest.TestCase):
    def test_cap_only_for_scheduled(self):
        today = ST.now_utc().strftime("%Y-%m-%d")
        ctx, api = mkctx("full", pool=[{**item(), "score": 9}])
        ctx.s["published"] = [{"ts": today + "T10:00:00", "id": "x", "url": "u1", "title": "t1"},
                              {"ts": today + "T11:00:00", "id": "y", "url": "u2", "title": "t2"}]
        M._do_slot("publish", ctx.s, ctx, today, False, None, cap=True)
        self.assertEqual(api.of("sendMessage"), [])                       # расписание: лимит достигнут
        M._do_slot("publish", ctx.s, ctx, today, False, None, cap=False)
        self.assertEqual(len(api.of("sendMessage")), 1)                   # ручной запуск: лимит не мешает

    def test_missing_draft_message(self):
        ctx, api = mkctx("full")
        B.handle_update(ctx, cbq("pub:d99"))
        self.assertIn("Не нашёл этот пост", api.of("sendMessage")[-1]["text"])

class CatchupT(unittest.TestCase):
    def kyiv(self, y, m, d, h, mi=0):   # зима: Киев = UTC+2
        return dt.datetime(y, m, d, h - 2, mi, tzinfo=dt.timezone.utc)

    def test_late_runs_still_hit_slots(self):
        for hh, want in ((15, ["publish"]), (22, ["publish"]), (17, ["collect"]), (9, ["collect"]), (12, ["publish"]),
                         (13, ["publish"]), (23, []), (7, []), (4, [])):
            _, due = M.due_slots(self.kyiv(2026, 11, 22, hh, 16), {})
            self.assertEqual([m for _, m, _ in due], want, f"{hh}:16")

    def test_done_slot_not_repeated_and_off_mode_not_consumed(self):
        t = self.kyiv(2026, 11, 22, 14)
        _, due = M.due_slots(t, {})
        key = due[0][2]
        self.assertEqual(M.due_slots(t, {key: "x"})[1], [])
        ctx, api = mkctx("off", pool=[{**item(), "score": 9}])
        self.assertFalse(M._do_slot("publish", ctx.s, ctx, "2026-01-01", False, None))   # off: не помечаем выполненным
        ctx.s["mode"] = "full"
        self.assertTrue(M._do_slot("publish", ctx.s, ctx, "2026-01-01", False, None))    # включили — слот догоняется

# ======== качество текста, картинки, ссылки без превью ========
from aidrop import images as IM
_REAL_SOURCE_IMAGE = IM.source_image
IM.source_image = lambda cand: None        # в тестах без сети: картинки из источника нет (отдельные тесты в test_stage1.py)

class QualityT(unittest.TestCase):
    def test_styles_rotate_and_fit_category(self):
        hist, seen = [], []
        for i in range(12):
            it = {**item(f"t{i}", f"https://x.dev/{i}"), "id": f"{i * 7919:08x}", "category": "ai_news"}
            st = P.pick_style(it, hist); seen.append(st)
            self.assertIn(st, P.CATEGORY_STYLES["ai_news"]); hist.append({"style": st})
        self.assertTrue(all(seen[i] != seen[i + 1] for i in range(len(seen) - 1)))
        self.assertGreaterEqual(len(set(seen)), 3)

    def test_prompt_contains_style_and_bans(self):
        got = {}
        def ask(p): got["p"] = p; return GOOD
        f = P.write(item(), SRC, ask, published=[])
        self.assertIn(f["style"], got["p"]); self.assertIn("«в мире, где»", got["p"]); self.assertIn("image_prompt", got["p"])

    def test_render_bold_and_escape(self):
        post = P.render({**GOOD, "body": "Это **важно** & <ok>"}, item())
        self.assertIn("<b>важно</b>", post); self.assertIn("&amp; &lt;ok&gt;", post); self.assertNotIn("**", post)

    def test_caption_limit_in_verify(self):
        long = {**GOOD, "body": "Слово " * 400}
        ok, why = P.verify(long, item(), SRC, lambda p: {"supported": True}, lambda u: True)
        self.assertFalse(ok); self.assertTrue(any("длиннее" in w for w in why))

class ImageT(unittest.TestCase):
    def test_card_is_valid_jpeg_with_cyrillic(self):
        from PIL import Image; import io
        b = IM.card("Claude Ship: ИИ-агенты сами проверяют и чинят код в pull request", "ai_news", 1)
        im = Image.open(io.BytesIO(b)); self.assertEqual(im.size, (1280, 720)); self.assertEqual(im.format, "JPEG")

    def test_ai_failure_falls_back_to_card(self):
        import requests
        orig = IM.requests.get
        def boom(*a, **k): raise requests.ConnectionError("down")
        IM.requests.get = boom
        try: b = IM.make_image({"fields": {**GOOD, "image_prompt": "a robot repairing code, isometric"}, "cand": item()})
        finally: IM.requests.get = orig
        self.assertTrue(b and b[:2] == b"\xff\xd8")

    def test_mode_off_gives_no_image(self):
        C.IMAGE_MODE = "off"
        try: self.assertIsNone(IM.make_image({"fields": GOOD, "cand": item()}))
        finally: C.IMAGE_MODE = "ai"

class PhotoFlowT(unittest.TestCase):
    def test_draft_with_photo_then_publish_reuses_file_id(self):
        ctx, api = mkctx("full", image=lambda built: b"\xff\xd8JPEG")
        built = {"cand": item(), "fields": GOOD, "text": SRC, "post": P.render(GOOD, item())}
        did = B.deliver_draft(ctx, built)
        ph = api.of("sendPhoto")[0]
        self.assertTrue(ph["_files"]); self.assertEqual(ph["chat_id"], "42"); self.assertIn("reply_markup", ph); self.assertIn("caption", ph)
        self.assertEqual(ctx.s["drafts"][did]["photo"], "FID")
        B.handle_update(ctx, cbq(f"pub:{did}"))
        ch = api.to("@chan"); self.assertEqual(len(ch), 1)
        self.assertEqual(ch[0]["photo"], "FID"); self.assertNotIn("_files", ch[0])    # без повторной загрузки

    def test_rewrite_keeps_same_photo(self):
        new = {**GOOD, "headline": "Другой заголовок"}
        ask = lambda p: {"supported": True} if "фактчекер" in p else (new if "ПРОСЬБА ВЛАДЕЛЬЦА" in p else GOOD)
        ctx, api = mkctx("full", ask=ask, image=lambda built: b"\xff\xd8JPEG")
        built = {"cand": item(), "fields": GOOD, "text": SRC, "post": P.render(GOOD, item())}
        did = B.deliver_draft(ctx, built)
        B.handle_update(ctx, cbq(f"redo:{did}")); B.handle_update(ctx, msg("поменяй заголовок"))
        self.assertEqual(len(api.of("sendPhoto")), 2)
        self.assertEqual(api.of("sendPhoto")[1]["photo"], "FID")                     # та же картинка, не новая загрузка

    def test_long_post_sends_photo_and_text_separately(self):
        ctx, api = mkctx("full", image=lambda built: b"\xff\xd8JPEG")
        long_fields = {**GOOD, "body": "Слово " * 300}
        built = {"cand": item(), "fields": long_fields, "text": SRC, "post": P.render(long_fields, item())}
        B.deliver_draft(ctx, built)
        self.assertNotIn("caption", api.of("sendPhoto")[0]); self.assertEqual(len(api.of("sendMessage")), 1)
        self.assertIn("reply_markup", api.of("sendMessage")[0])

    def test_image_failure_does_not_block_post(self):
        def bad(built): raise RuntimeError("no image")
        ctx, api = mkctx("full", image=bad)
        built = {"cand": item(), "fields": GOOD, "text": SRC, "post": P.render(GOOD, item())}
        B.deliver_draft(ctx, built)
        self.assertEqual(len(api.of("sendMessage")), 1); self.assertEqual(api.of("sendPhoto"), [])
        self.assertEqual(api.of("sendMessage")[0]["link_preview_options"], {"is_disabled": True})

# ======== этап 1: качество текста и картинок ========
BAD_WALL = {"headline": "OpenGame — AI-студия", "style": "молния",
            "body": ("OpenGame — первый открытый Super Game Agent, который превращает локального агента в студию, "
                     "с публикацией на TapTap, CrazyGames, WeChat, Douyin, QQ, Xiaohongshu, Telegram, itch.io и в сетях.\n\n"
                     "Запустите агента и следуйте инструкции из opengame-setup.md. " * 3)}

class LintT(unittest.TestCase):
    def test_lint_flags_wall_domains_superlatives(self):
        probs = " | ".join(P.lint(BAD_WALL))
        for key in ("слишком длинное", "адреса сайтов", "превосходные"): self.assertIn(key, probs)
        self.assertEqual(P.lint(GOOD), [])

    def test_domains_wrapped_in_code_so_telegram_does_not_autolink(self):
        post = P.render({**GOOD, "body": "Публикация на itch.io и инструкция в setup.md"}, item())
        self.assertIn("<code>itch.io</code>", post); self.assertIn("<code>setup.md</code>", post)

    def test_tighten_pass_runs_once_and_is_used(self):
        short = {"headline": "OpenGame: игры по клику", "body": "Агент делает мини-игру из шаблона за один запрос 🎮"}
        calls = {"w": 0, "r": 0}
        def ask(p):
            if "фактчекер" in p: return {"supported": True}
            if "ПРОСЬБА ВЛАДЕЛЬЦА" in p: calls["r"] += 1; return short
            calls["w"] += 1; return BAD_WALL
        src = SRC + " OpenGame TapTap CrazyGames WeChat Douyin QQ Xiaohongshu Telegram itch.io AppLovin setup agent opengame-setup.md first Super Game Agent."
        s = {"published": [], "pool": [{**item(), "score": 9}], "runs": {}, "alerts": {}}
        b = M.build_post(s, "2026-01-01", ask=ask, fetch=lambda i: src * 2, link_check=lambda u: True, cap=False)
        self.assertEqual((calls["w"], calls["r"]), (1, 1))
        self.assertEqual(b["fields"]["headline"], "OpenGame: игры по клику")

class WriteFieldsT(unittest.TestCase):
    def test_card_text_and_angle(self):
        d = {**GOOD, "angle": "x", "card_text": "Foo 2.0 без облака", "image_prompt": "a glowing robot arm repairing a circuit board"}
        f = P.write(item(), SRC, lambda p: d)
        self.assertEqual(f["card_text"], "Foo 2.0 без облака"); self.assertNotIn("angle", f)
        d2 = {**d, "card_text": "Bar Pro 99%"}                      # имя и число не из источника -> не берём
        self.assertNotIn("card_text", P.write(item(), SRC, lambda p: d2))

    def test_new_styles_exist_for_categories(self):
        for st in ("цифра", "инструкция"): self.assertIn(st, P.STYLES)
        self.assertTrue(all(x in P.STYLES for v in P.CATEGORY_STYLES.values() for x in v))

class ImageChainT(unittest.TestCase):
    def _fake_png_b64(self):
        import io, base64
        from PIL import Image
        buf = io.BytesIO(); Image.new("RGB", (1024, 1024), (30, 40, 60)).save(buf, "PNG"); return base64.b64encode(buf.getvalue()).decode()

    def test_gemini_parse_and_cover_crop(self):
        import io
        from PIL import Image
        os.environ["GEMINI_API_KEY"] = "k"
        class R:
            status_code = 200; text = ""
            def json(inner): return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": self._fake_png_b64()}}]}}]}
        orig = IM.requests.post; IM.requests.post = lambda *a, **k: R()
        try: b = IM.gemini_image("a robot")
        finally: IM.requests.post = orig
        self.assertEqual(Image.open(io.BytesIO(b)).size, (1280, 720))

    def test_gemini_403_then_card(self):
        import requests
        os.environ["GEMINI_API_KEY"] = "k"
        class R403: status_code = 403; text = "quota"
        op, og = IM.requests.post, IM.requests.get
        IM.requests.post = lambda *a, **k: R403()
        def boom(*a, **k): raise requests.ConnectionError("down")
        IM.requests.get = boom
        try: b = IM.make_image({"fields": {**GOOD, "image_prompt": "a glowing robot arm repairing a circuit board", "card_text": "Foo без облака"}, "cand": item()})
        finally: IM.requests.post, IM.requests.get = op, og
        self.assertEqual(b[:2], b"\xff\xd8")

    def test_card_variants_and_meta(self):
        for cat in ("ai_news", "github", "vibe_coding", "ai_tools"):
            self.assertEqual(IM.card("Очень длинный заголовок про новый инструмент для разработчиков", cat, 5, "GitHub  ·  ★ 3.2k")[:2], b"\xff\xd8")
        self.assertEqual(IM._meta({"kind": "github", "points": 3200, "source": "GitHub"}), "GitHub  ·  ★ 3.2k")
        self.assertEqual(IM._meta({"kind": "news", "source": "OpenAI"}), "OpenAI")

class PreviewT(unittest.TestCase):
    def test_preview_does_not_touch_saved_state(self):
        import json
        sent = []
        orig = (M.TG.api, M.llm.ask_json, M.CO.get_source_text, M.P.link_alive, M.images.make_image)
        orig_collect = M.CO.collect_all; M.CO.collect_all = lambda token=None: []     # без сети
        os.environ.update({"TELEGRAM_BOT_TOKEN": "t", "ADMIN_CHAT_ID": "42"})
        s0 = {"published": [], "pool": [{**item(), "score": 9, "added": ST.now_utc().isoformat()}], "runs": {}, "alerts": {}, "drafts": {}, "mode": "off", "offset": 0, "awaiting": None, "draft_seq": 0}
        ST.save(s0)
        M.TG.api = lambda token, m, p=None, files=None: (sent.append(m), [] if m == "getUpdates" else {"message_id": 1, "photo": [{"file_id": "F"}]})[1]
        M.llm.ask_json = lambda p, **k: {"supported": True} if "фактчекер" in p else GOOD
        M.CO.get_source_text = lambda it, token=None: SRC
        M.P.link_alive = lambda u: True
        M.images.make_image = lambda b: b"\xff\xd8x"
        try:
            M.run_preview()
        finally:
            M.TG.api, M.llm.ask_json, M.CO.get_source_text, M.P.link_alive, M.images.make_image = orig
            M.CO.collect_all = orig_collect
        self.assertIn("sendPhoto", sent)
        self.assertEqual(len(ST.load()["pool"]), 1)                      # кандидат не потрачен, состояние не менялось

class WatermarkPolicyT(unittest.TestCase):
    """Pollinations ставит водяной знак даже с токеном на бесплатном тарифе: в режиме ai он не используется вообще."""
    def test_pollinations_never_used_in_ai_mode_even_with_token(self):
        os.environ.pop("GEMINI_API_KEY", None); os.environ["POLLINATIONS_TOKEN"] = "tok"
        called = []
        op = IM.pollinations_image; IM.pollinations_image = lambda *a, **k: called.append(1) or b"X"
        built = {"fields": {**GOOD, "image_prompt": "a glowing robot arm repairing a circuit board"}, "cand": item()}
        try:
            b = IM.make_image(built)
        finally:
            IM.pollinations_image = op; os.environ.pop("POLLINATIONS_TOKEN", None)
        self.assertEqual(called, []); self.assertEqual(b[:2], b"\xff\xd8")
        self.assertTrue(built["image_source"].startswith("карточка"))

    def test_pollinations_only_when_explicit(self):
        called = []
        op = IM.pollinations_image; IM.pollinations_image = lambda p, seed=0: called.append(1) or b"\xff\xd8P"
        C.IMAGE_MODE = "pollinations"
        built = {"fields": {**GOOD, "image_prompt": "a glowing robot arm repairing a circuit board"}, "cand": item()}
        try:
            b = IM.make_image(built)
        finally:
            IM.pollinations_image = op; C.IMAGE_MODE = "ai"
        self.assertEqual(called, [1]); self.assertEqual(built["image_source"], "Pollinations")

    def test_missing_image_prompt_reported(self):
        built = {"fields": GOOD, "cand": item()}
        IM.make_image(built); self.assertIn("image_prompt", built["image_source"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
