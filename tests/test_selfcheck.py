"""f20: режим selfcheck: большая проверка всего с сервера. Без сети: внешние вызовы подменяются."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
from aidrop import selfcheck as SC, main as M, llm, inbox as IB, collect as CO, images as IM, i18n as I, config as C

RU = {"headline": "Foo 2.0 работает без облака", "body": "Вышел **Foo 2.0** — локальный open-source агент для кода 🚀\n• open-source агент\n• 3 команды\n• Python и Rust"}
EN = {"headline": "Foo 2.0 runs without the cloud", "body": "Foo 2.0 is out 🚀\n• open-source coding agent\n• 3 new commands\n• supports Python and Rust"}
DG = {"headline": "3 MCP-сервера для агентов", "intro": "Агентам нужны руки 🔌", "card_text": "Три MCP-сервера", "image_prompt": "a robot hand plugging cables, isometric",
      "items": [{"n": n, "name": f"Tool{n}", "fact": "open-source MCP-сервер с 3 инструментами для агентов"} for n in (1, 2, 3)]}

def good_ask(p):
    if "Составь ПОДБОРКУ" in p: return DG
    return EN if "POST FORMAT" in p else RU

class FakeIn:
    def __init__(self, n=0, err=None): self.n, self.err = n, err
    def fetch(self):
        if self.err: raise IB.InboxError(self.err)
        return [{}] * self.n

class Env:
    """Подменяет внешние вызовы на «здоровую систему»; тест меняет нужное поле."""
    def __init__(self):
        self.tg = {"getMe": {"id": 7, "username": "example_bot"}, "getChatMember": {"status": "administrator", "can_post_messages": True},
                   "getMyCommands": I.menu("ru"), "getWebhookInfo": {"url": "https://w.dev/telegram", "pending_update_count": 0}}
        self.probe = [{"provider": "groq", "model": "gpt-oss-120b", "kind": "ok"}, {"provider": "gemini", "model": "gemini-2.5-flash", "kind": "ok"}]
        self.sources = ["Ленты: 25 из 25 отвечают", "✅ OpenAI: HTTP 200, записей 5, свежих (за 72 ч) 5", "HN «LLM»: HTTP 200, материалов 8", "GitHub «topic:mcp»: HTTP 200, репозиториев 10"]
        self.gemini = b"img"; self.inbox = FakeIn(0)
    def __enter__(self):
        self.orig = (SC.TG.api, llm.probe, SC.CO.check_sources, SC.IM.gemini_image, SC.IB.from_env)
        SC.TG.api = lambda token, m, p=None, files=None: self.tg[m] if not isinstance(self.tg[m], Exception) else (_ for _ in ()).throw(self.tg[m])
        llm.probe = lambda: self.probe; SC.CO.check_sources = lambda t=None: self.sources
        SC.IM.gemini_image = lambda p: self.gemini; SC.IB.from_env = lambda: self.inbox
        return self
    def __exit__(self, *a): SC.TG.api, llm.probe, SC.CO.check_sources, SC.IM.gemini_image, SC.IB.from_env = self.orig

def state(**kw): return {"published": [], "pool": [], "runs": {}, "alerts": {}, "drafts": {}, "mode": "full", "offset": 0, "awaiting": None, "draft_seq": 0, "lang": "ru", **kw}
def run(env, s=None, ask=good_ask):
    return SC.run(s or state(), "t", "@chan", "42", None, checks=[(n, (lambda f: (lambda **k: f(ask_write=ask, **k) if f is SC.check_writing else f(**k)))(f)) for n, f in SC.CHECKS])
def icons(res): return [i for i, _ in res]
def texts(res): return " | ".join(t for _, t in res)

class HealthyT(unittest.TestCase):
    def test_everything_ok(self):
        with Env() as env: res = run(env)
        self.assertEqual(set(icons(res)), {SC.OK}, texts(res))
        t = texts(res)
        for part in ("@example_bot", "Канал: бот administrator", "Меню команд", "Webhook Telegram указывает на Worker", "Worker отвечает, очередь пуста", "Groq", "Gemini",
                     "25 из 25", "Карточка-обложка", "Пост (ru)", "Пост (en)", "Подборка: 3 пункта"): self.assertIn(part, t)
        self.assertIn("✅ " + str(len(res)), SC.report(res).splitlines()[0])

class ProblemsT(unittest.TestCase):
    def one(self, mutate, want, icon, **kw):
        with Env() as env: mutate(env); res = run(env, **kw)
        self.assertIn((icon, want), [(i, next((w for w in [want] if w in t), None)) for i, t in res], texts(res))

    def test_bot_is_not_channel_admin(self): self.one(lambda e: e.tg.update(getChatMember={"status": "member"}), "НЕЛЬЗЯ", SC.FAIL)
    def test_webhook_missing(self): self.one(lambda e: e.tg.update(getWebhookInfo={"url": ""}), "setwebhook", SC.FAIL)
    def test_webhook_error_and_backlog(self):
        def m(e): e.tg["getWebhookInfo"] = {"url": "https://w.dev/telegram", "last_error_message": "502 Bad Gateway", "pending_update_count": 4}
        with Env() as env: m(env); res = run(env)
        self.assertIn("502 Bad Gateway", texts(res)); self.assertIn("недоставленных сообщений: 4", texts(res)); self.assertNotIn(SC.FAIL, icons(res))
    def test_menu_out_of_date(self): self.one(lambda e: e.tg.update(getMyCommands=[{"command": "old"}]), "Меню команд отличается", SC.WARN)
    def test_worker_down_or_queue_backlog(self):
        self.one(lambda e: setattr(e, "inbox", FakeIn(err="очередь: HTTP 403")), "Worker недоступен", SC.FAIL)
        self.one(lambda e: setattr(e, "inbox", FakeIn(3)), "ждут обработки: 3", SC.WARN)
    def test_no_worker_configured(self): self.one(lambda e: setattr(e, "inbox", None), "getUpdates", SC.WARN)

    def test_llm_states(self):
        def gemini_503(e): e.probe[1] = {"provider": "gemini", "model": "m", "kind": "overload", "code": 503}
        with Env() as env: gemini_503(env); res = run(env)
        self.assertIn("Gemini: сервис перегружен", texts(res)); self.assertNotIn(SC.FAIL, icons(res))        # запасной недоступен — предупреждение, не авария
        def both_bad(e): e.probe = [{"provider": "groq", "model": "m", "kind": "auth", "code": 401}, {"provider": "gemini", "model": "m", "kind": "overload"}]
        with Env() as env: both_bad(env); res = run(env, ask=lambda p: (_ for _ in ()).throw(llm.LLMError("x", [])))
        self.assertIn(SC.FAIL, icons(res)); self.assertIn("ни одна нейросеть не отвечает", texts(res)); self.assertIn("GROQ_API_KEY", texts(res))
        with Env() as env: env.probe = []; res = run(env, ask=good_ask)
        self.assertIn("Не задан ни один ключ", texts(res))

    def test_sources_and_images(self):
        def m(e): e.sources = ["Ленты: 23 из 25 отвечают", "❌ VentureBeat AI: HTTP 429", "❌ Import AI: HTTP 403", "HN «agent framework»: HTTP 200, материалов 0"]; e.gemini = None
        with Env() as env: m(env); res = run(env)
        t = texts(res); self.assertIn("не отвечают: VentureBeat AI, Import AI", t)
        self.assertIn("Gemini-картинки на этом ключе недоступны", t); self.assertNotIn(SC.FAIL, icons(res))
        self.assertNotIn("Запросы без результата", t)                      # один пустой запрос из группы — норма, не тревога
        def all_zero(e): e.sources = ["Ленты: 25 из 25 отвечают", "HN «a»: HTTP 200, материалов 0", "HN «b»: HTTP 429, материалов 0", "GitHub «topic:x»: HTTP 200, репозиториев 3"]
        with Env() as env: all_zero(env); res = run(env)
        t = texts(res); self.assertIn("Hacker News: ни один запрос не дал результата", t); self.assertIn("GitHub: 1 из 1 запросов дали материалы", t)

    def test_writing_problems_are_reported_not_hidden(self):
        bad = lambda p: ({**EN, "body": "Foo 2.0 is out 🚀 and 10 times faster than Bar"} if "POST FORMAT" in p else DG if "Составь ПОДБОРКУ" in p else {**RU, "body": "Вышел Foo 2.0 в 10 раз быстрее Bar 🚀"})
        with Env() as env: res = run(env, ask=bad)
        t = texts(res); self.assertIn("Пост (en): замечания остались и после автоправки", t); self.assertIn("Пост (ru): замечания остались и после автоправки", t)
        self.assertIn("числа не из источника", t); self.assertIn("названия не из источника", t)

    def test_selfcheck_repairs_like_production_and_says_so(self):
        calls = []
        def ask(p):
            if "Составь ПОДБОРКУ" in p: return DG
            if "ПРОСЬБА ВЛАДЕЛЬЦА" in p or "OWNER REQUEST" in p: calls.append(1); return {"headline": "H", "body": "Foo 2.0 is out 🚀\n• open-source coding agent\n• 3 new commands\n• supports Python and Rust"}
            return {**EN, "body": "Foo 2.0 is out\n• open-source coding agent\n• 3 new commands\n• supports Python and Rust"} if "POST FORMAT" in p else RU
        with Env() as env: res = run(env, ask=ask)
        self.assertEqual(set(icons(res)), {SC.OK}, texts(res)); self.assertIn("автоправка исправила", texts(res))

    def test_writing_skipped_on_llm_limit(self):
        err = llm.LLMError("x", [{"provider": "groq", "model": "m", "kind": "overload", "until": None, "code": 503}])
        with Env() as env: res = run(env, ask=lambda p: (_ for _ in ()).throw(err))
        self.assertIn("Проверка написания пропущена", texts(res)); self.assertNotIn(SC.FAIL, icons(res))

    def test_state_warnings(self):
        s = state(mode="off", awaiting={"draft": "d1"}, drafts={"d1": {"status": "pending", "ts": "2020-01-01T00:00:00+00:00"}})
        with Env() as env: res = run(env, s=s)
        t = texts(res); self.assertIn("Автопосты выключены", t); self.assertIn("ждут решения больше суток", t); self.assertIn("Бот ждёт ответа", t)

class IsolationT(unittest.TestCase):
    def test_one_crash_does_not_stop_others_and_is_reported(self):
        boom = lambda **k: (_ for _ in ()).throw(RuntimeError("секрет не тот"))
        res = SC.run(state(), "t", "c", "a", None, checks=[("Первая", lambda **k: [(SC.OK, "a")]), ("Вторая", boom), ("Третья", lambda **k: [(SC.OK, "c")])])
        self.assertEqual(icons(res), [SC.OK, SC.FAIL, SC.OK]); self.assertIn("Вторая: проверка упала (RuntimeError: секрет не тот)", res[1][1])

class MainT(unittest.TestCase):
    def test_run_selfcheck_sends_report_and_returns_status(self):
        sent = []; orig = (M.TG.api, SC.run)
        os.environ.update({"TELEGRAM_BOT_TOKEN": "t", "ADMIN_CHAT_ID": "42", "TELEGRAM_CHANNEL_ID": "@c"})
        M.TG.api = lambda token, m, p=None, files=None: sent.append((m, p)) or {}
        try:
            SC.run = lambda *a, **k: [(SC.OK, "всё хорошо"), (SC.WARN, "мелочь")]; self.assertTrue(M.run_selfcheck())
            SC.run = lambda *a, **k: [(SC.OK, "ок"), (SC.FAIL, "авария")]; self.assertFalse(M.run_selfcheck())
        finally: M.TG.api, SC.run = orig
        self.assertEqual([m for m, _ in sent], ["sendMessage", "sendMessage"]); self.assertIn("авария", sent[1][1]["text"])

if __name__ == "__main__": unittest.main()
