"""f17: бот говорит, какая нейросеть недоступна, почему и когда можно повторить. Без сети."""
import os, sys, unittest, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
from aidrop import llm, limits as LIM, bot as B

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 17, 9, 38, tzinfo=UTC)          # 11:38 по Киеву (зима, UTC+2)

class R:
    def __init__(s, code, text="", headers=None): s.status_code, s.text, s.headers = code, text, headers or {}

class RetryAfterT(unittest.TestCase):
    def test_formats(self):
        for text, want in (("Please try again in 14.114999999s.", 15.115), ("try again in 1m2.5s", 63.5),
                           ("try again in 2h31m5.5s", 2 * 3600 + 31 * 60 + 6.5), ("try again in 12m", 721),
                           ("Please retry in 34.2s", 35.2), ('{"retryDelay": "34s"}', 35)):
            self.assertAlmostEqual(llm._retry_after(R(429, text)), want, places=2, msg=text)
        self.assertEqual(llm._retry_after(R(429, "try again in 234ms", {"retry-after": "7"})), 8)     # миллисекунды -> заголовок
        self.assertEqual(llm._retry_after(R(429, "", {})), 11)

class ClassifyT(unittest.TestCase):
    def setUp(self): self.orig = llm._now; llm._now = lambda: NOW
    def tearDown(self): llm._now = self.orig
    def test_kinds_and_reset_times(self):
        d = llm._classify("groq", "m", R(429, "Rate limit on tokens per minute (TPM). Please try again in 1m5s."))
        self.assertEqual((d["kind"], d["until"]), ("rate", NOW + dt.timedelta(seconds=66)))
        d = llm._classify("groq", "m", R(429, "Rate limit reached on tokens per day (TPD). Please try again in 12m3s."))
        self.assertEqual((d["kind"], d["until"]), ("daily", NOW + dt.timedelta(seconds=724)))
        d = llm._classify("gemini", "m", R(429, "quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier"))
        self.assertEqual((d["kind"], d["until"]), ("daily", dt.datetime(2026, 12, 18, 8, 0, tzinfo=UTC)))   # полночь по Тихому океану (PST)
        d = llm._classify("gemini", "m", R(429, "Please retry in 20s"))
        self.assertEqual((d["kind"], d["until"]), ("rate", NOW + dt.timedelta(seconds=21)))
        for code, kind in ((503, "overload"), (500, "overload"), (401, "auth"), (403, "auth"), (404, "config"), (400, "config"), (418, "other")):
            self.assertEqual(llm._classify("groq", "m", R(code))["kind"], kind, code)

    def test_pacific_midnight_in_summer(self):
        self.assertEqual(llm._next_pacific_midnight(dt.datetime(2026, 7, 1, 12, 0, tzinfo=UTC)), dt.datetime(2026, 7, 2, 7, 0, tzinfo=UTC))   # PDT, UTC-7

class AskJsonDetailsT(unittest.TestCase):
    def setUp(self):
        llm._down.clear(); llm._why.clear(); llm._cool.clear(); llm._waited = 0.0; self.orig = (llm._gemini, llm._groq, llm.time.sleep, llm._now)
        llm.time.sleep = lambda s: None; llm._now = lambda: NOW
        os.environ["GEMINI_API_KEY"] = "k"; os.environ["GROQ_API_KEY"] = "k"; os.environ["LLM_ORDER"] = "groq,gemini"
    def tearDown(self):
        llm._gemini, llm._groq, llm.time.sleep, llm._now = self.orig; llm._down.clear(); llm._why.clear(); llm._cool.clear(); llm._waited = 0.0; os.environ.pop("LLM_ORDER", None)

    def test_error_carries_reason_per_provider_and_skipped_provider_keeps_it(self):
        llm._groq = lambda p, k: R(429, "tokens per minute. Please try again in 1m30s.")      # >45 с: сразу к Gemini
        llm._gemini = lambda p, k: R(503, "high demand")
        with self.assertRaises(llm.LLMError) as cm: llm.ask_json("x")
        by = {d["provider"]: d for d in cm.exception.details}
        self.assertEqual((by["groq"]["kind"], by["gemini"]["kind"]), ("rate", "overload"))
        self.assertEqual(by["groq"]["until"], NOW + dt.timedelta(seconds=91))
        with self.assertRaises(llm.LLMError) as cm2: llm.ask_json("y")                       # оба уже «отказали в этом запуске»
        by2 = {d["provider"]: d for d in cm2.exception.details}
        self.assertEqual((by2["groq"]["kind"], by2["groq"]["until"]), ("rate", NOW + dt.timedelta(seconds=91)))   # причина не потерялась

    def test_network_failure_names_the_exception(self):
        import requests
        def boom(p, k, temperature=0.3): raise requests.Timeout("slow")
        llm._groq = boom; llm._gemini = boom
        with self.assertRaises(llm.LLMError) as cm: llm.ask_json("x")
        self.assertEqual({d["err"] for d in cm.exception.details}, {"Timeout"})
        self.assertIn("Timeout", LIM.message(cm.exception, "ru", "llm_again_np", now=NOW))

    def test_old_style_error_still_works(self):
        e = llm.LLMError("429"); self.assertEqual(e.details, [])
        self.assertIn("Нейросеть сейчас недоступна", LIM.message(e, "ru", "llm_again_np", now=NOW))

class MessageT(unittest.TestCase):
    def err(self, *details): return llm.LLMError("x", list(details))
    def d(self, prov, kind, until=None, code=None): return {"provider": prov, "model": "m", "kind": kind, "code": code, "until": until}

    def test_ru_message_with_rate_limit_and_overload(self):
        e = self.err(self.d("groq", "rate", NOW + dt.timedelta(seconds=90)), self.d("gemini", "overload", code=503))
        m = LIM.message(e, "ru", "llm_again_np", now=NOW).splitlines()
        self.assertEqual(m[0], "⏳ Нейросеть сейчас недоступна.")
        self.assertIn("Groq: достигнут лимит запросов, снимется примерно 11:40 по Киеву (через 1 мин 30 с)", m[1])
        self.assertIn("Gemini: сервис перегружен", m[2])
        self.assertEqual(m[3], "Повтори /new_post не раньше 11:40 по Киеву.")

    def test_daily_limit_tomorrow_and_english(self):
        e = self.err(self.d("gemini", "daily", dt.datetime(2026, 12, 18, 8, 0, tzinfo=UTC)))
        m = LIM.message(e, "en", "llm_again_np", now=NOW)
        self.assertIn("daily limit used up, it resets around tomorrow 10:00 Kyiv time (in 22 h 22 min)", m)
        self.assertIn("Try /new_post again not before tomorrow 10:00 Kyiv time.", m)

    def test_earliest_time_wins_unknown_time_and_key_problem(self):
        e = self.err(self.d("groq", "rate", NOW + dt.timedelta(seconds=600)), self.d("gemini", "daily", NOW + dt.timedelta(seconds=120)))
        self.assertIn("не раньше 11:40", LIM.message(e, "ru", "llm_again_rewrite", now=NOW))
        e = self.err(self.d("groq", "auth", code=401), self.d("gemini", "rate"))
        m = LIM.message(e, "ru", "llm_again_tr", now=NOW)
        self.assertIn("ключ не принят (проверь секрет GROQ_API_KEY в GitHub)", m); self.assertIn("когда снимется — неизвестно", m)
        self.assertTrue(m.endswith("Нажми «Перевести» ещё раз чуть позже."))

    def test_slot_alert_text(self):
        e = self.err(self.d("groq", "rate", NOW + dt.timedelta(seconds=30)))
        self.assertTrue(LIM.message(e, "ru", "llm_again_slot", now=NOW, slot="publish").endswith("Слот «publish» повторю при следующем запуске (не раньше 11:39 по Киеву)."))

    def test_fmt_left(self):
        self.assertEqual([LIM.fmt_left(x, "ru") for x in (5, 60, 90, 3600, 7500)], ["5 с", "1 мин", "1 мин 30 с", "1 ч", "2 ч 5 мин"])

class BotShowsReasonT(unittest.TestCase):
    def test_new_post_rewrite_and_translate_report_the_reason(self):
        until = dt.datetime.now(UTC) + dt.timedelta(seconds=90)
        err = llm.LLMError("x", [{"provider": "groq", "model": "m", "kind": "rate", "code": 429, "until": until}])
        ctx, api = T.mkctx("off")
        def boom(*a, **k): raise err
        ctx.build_topic = lambda topic, report=None: boom()
        B.handle_update(ctx, {**T.msg("MCP"), "np_topic": True})
        text = api.of("sendMessage")[-1]["text"]
        self.assertIn("Groq: достигнут лимит запросов", text); self.assertIn("Повтори /new_post не раньше", text)
        built = {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": B.P.render(T.GOOD, T.item())}
        did = B.deliver_draft(ctx, built)
        ctx.ask_write = boom; ctx.ask = boom
        B.handle_update(ctx, T.cbq(f"tr:{did}"))
        self.assertIn("Нажми «Перевести» ещё раз не раньше", api.of("sendMessage")[-1]["text"])
        B.handle_update(ctx, T.cbq(f"redo:{did}")); B.handle_update(ctx, T.msg("сделай короче"))
        self.assertIn("Напиши правку ещё раз не раньше", api.of("sendMessage")[-1]["text"])

class OK:
    def __init__(self, shape, data): self.status_code, self.text, self.headers, self._j = 200, "", {}, shape(data)
    def json(self): return self._j
GROQ_OK = lambda: OK(lambda d: {"choices": [{"message": {"content": d}}]}, '{"a": 1}')
GEMINI_OK = lambda: OK(lambda d: {"candidates": [{"content": {"parts": [{"text": d}]}}]}, '{"b": 2}')

class WaitForLimitT(unittest.TestCase):
    """Если отказали все, а лимит снимется в ближайшие 2 минуты, бот ждёт и заканчивает пост."""
    def setUp(self):
        for x in (llm._down, llm._why, llm._cool): x.clear()
        llm._waited = 0.0; self.clock = [NOW]; self.sleeps = []; self.calls = {"groq": 0, "gemini": 0}
        self.orig = (llm._gemini, llm._groq, llm.time.sleep, llm._now, llm.wait_hook, llm.C.LLM_WAIT_BUDGET)
        llm.time.sleep = self.sleeps.append; llm._now = lambda: self.clock[0]; llm.wait_hook = None
        os.environ["GEMINI_API_KEY"] = "k"; os.environ["GROQ_API_KEY"] = "k"; os.environ["LLM_ORDER"] = "groq,gemini"
    def tearDown(self):
        llm._gemini, llm._groq, llm.time.sleep, llm._now, llm.wait_hook, llm.C.LLM_WAIT_BUDGET = self.orig
        for x in (llm._down, llm._why, llm._cool): x.clear()
        llm._waited = 0.0; os.environ.pop("LLM_ORDER", None)
    def waits(self): return [x for x in self.sleeps if x > 20]      # паузы 5/10/15 с — обычные повторы при 503, это не ожидание лимита
    def provider(self, name, *answers):
        seq = list(answers)
        def f(p, k, temperature=0.3):
            self.calls[name] += 1; a = seq.pop(0) if len(seq) > 1 else seq[0]
            return a() if callable(a) else a
        setattr(llm, "_" + name, f)

    def test_waits_for_groq_then_finishes(self):
        self.provider("groq", R(429, "tokens per minute. Please try again in 1m10s."), GROQ_OK); self.provider("gemini", R(503, "high demand"))
        told = []; llm.wait_hook = lambda sec, who: told.append((sec, who))
        self.assertEqual(llm.ask_json("x"), {"a": 1})
        self.assertEqual((self.waits(), told, llm._waited, self.calls["groq"]), ([71.0], [(71.0, "groq")], 71.0, 2))

    def test_no_wait_when_other_provider_works_and_groq_is_skipped_while_cooling(self):
        self.provider("groq", R(429, "try again in 1m10s")); self.provider("gemini", GEMINI_OK)
        self.assertEqual(llm.ask_json("x"), {"b": 2}); self.assertEqual(llm.ask_json("y"), {"b": 2})
        self.assertEqual((self.waits(), self.calls), ([], {"groq": 1, "gemini": 2}))        # Groq остывает: второй раз к нему не ходим

    def test_groq_is_used_again_after_cooldown_in_the_same_run(self):
        self.provider("groq", R(429, "try again in 1m20s"), GROQ_OK); self.provider("gemini", GEMINI_OK)
        self.assertEqual(llm.ask_json("x"), {"b": 2})
        self.clock[0] = NOW + dt.timedelta(seconds=100)
        self.assertEqual(llm.ask_json("y"), {"a": 1})

    def test_gives_up_when_limit_is_far_or_budget_spent(self):
        self.provider("groq", R(429, "try again in 5m")); self.provider("gemini", R(503, "x"))
        with self.assertRaises(llm.LLMError) as cm: llm.ask_json("x")
        self.assertEqual((self.waits(), {d["provider"]: d["until"] for d in cm.exception.details}["groq"]), ([], NOW + dt.timedelta(seconds=301)))
        for x in (llm._down, llm._why, llm._cool): x.clear()
        llm.C.LLM_WAIT_BUDGET = 50; self.provider("groq", R(429, "try again in 1m10s")); self.provider("gemini", R(503, "x"))
        with self.assertRaises(llm.LLMError): llm.ask_json("y")
        self.assertEqual(self.waits(), [])

    def test_only_one_wait_per_call(self):
        self.provider("groq", R(429, "try again in 1m10s")); self.provider("gemini", R(503, "x"))
        with self.assertRaises(llm.LLMError): llm.ask_json("x")
        self.assertEqual((self.waits(), self.calls["groq"]), ([71.0], 2))

class WaitMessageT(unittest.TestCase):
    def test_owner_is_told_once_about_the_pause_and_hook_is_removed(self):
        ctx, api = T.mkctx("off"); built = {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": B.P.render(T.GOOD, T.item())}
        def bt(topic, report=None):
            llm.wait_hook(70, "groq"); llm.wait_hook(70, "groq"); return built
        ctx.build_topic = bt
        B.handle_update(ctx, {**T.msg("MCP"), "np_topic": True})
        waits = [p["text"] for p in api.of("sendMessage") if "ограничил скорость" in p.get("text", "")]
        self.assertEqual(len(waits), 1); self.assertIn("Groq", waits[0]); self.assertIn("Жду 1 мин 10 с", waits[0])
        self.assertIsNone(llm.wait_hook); self.assertEqual(len(ctx.s["drafts"]), 1)

if __name__ == "__main__": unittest.main()
