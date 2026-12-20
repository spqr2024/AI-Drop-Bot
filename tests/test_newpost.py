"""f14: /new_post (пост по запросу: своя тема или на выбор бота), удалён режим черновиков. Без сети."""
import os, sys, time, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
from aidrop import bot as B, main as M, pipeline as P, collect as CO, llm, config as C

def built(): return {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": P.render(T.GOOD, T.item())}

def topic_ctx(mode="off", pool=None, result="ok", lang="ru"):
    ctx, api = T.mkctx(mode, pool=pool); ctx.s["lang"] = lang; ctx.topics = []
    def bt(topic, report=None):
        ctx.topics.append(topic)
        if report is not None and result == "none":
            report.update(queries=["claude plugins", "awesome claude"], found={"GitHub": 7, "Hacker News": 0}, pool=3, rated=7, best=4.0, best_title="Some repo")
        if result == "llm": raise llm.LLMError("429")
        return built() if result == "ok" else None
    ctx.build_topic = bt
    return ctx, api

def texts(api): return [p.get("text", "") for p in api.of("sendMessage")]

class CommandsT(unittest.TestCase):
    def test_parse(self):
        for t, want in (("/new_post", "new_post"), ("/new post", "new_post"), ("/newpost", "new_post"), ("/new_post@bot", "new_post"),
                        ("/auto_post", "auto_post"), ("/make_full_post", "auto_post"), ("/create_post", "auto_post"),
                        ("stop create post", "stop_auto_post"), ("stop auto post", "stop_auto_post"), ("/stop_full_post", "stop_auto_post")):
            self.assertEqual(B.parse_command(t), want, t)
        for t in ("new post", "новый пост", "hello"): self.assertIsNone(B.parse_command(t), t)   # без «/» это не команда (может быть правкой)

    def test_menu_commands(self):
        self.assertEqual([c["command"] for c in B.I.menu("ru")], ["new_post", "auto_post", "stop_auto_post", "status", "lang"])

class NewPostFlowT(unittest.TestCase):
    def test_command_shows_menu_with_two_choices(self):
        ctx, api = topic_ctx(); B.handle_update(ctx, T.msg("/new_post"))
        last = api.of("sendMessage")[-1]
        self.assertEqual([b["callback_data"] for b in last["reply_markup"]["inline_keyboard"][0]], ["np:topic", "np:auto"])

    def test_menu_is_english_when_language_is_english(self):
        ctx, api = topic_ctx(lang="en"); B.handle_update(ctx, T.msg("/new_post"))
        self.assertIn("Post on demand", texts(api)[-1])

    def test_pick_for_me_builds_from_pool_and_sends_four_buttons(self):
        ctx, api = T.mkctx("off", pool=[{**T.item(), "score": 9}])
        B.handle_update(ctx, T.cbq("np:auto"))
        msgs = api.of("sendMessage")
        self.assertIn("Выбираю тему", msgs[0]["text"])
        kb = msgs[-1]["reply_markup"]["inline_keyboard"]
        self.assertEqual([b["callback_data"][:3] for r in kb for b in r], ["pub", "red", "edi", "tr:"])
        did = list(ctx.s["drafts"])[-1]
        self.assertEqual((ctx.s["drafts"][did]["status"], ctx.s["published"][-1]["counted"]), ("pending", False))   # слот автопостов не тратится

    def test_pick_for_me_without_material(self):
        ctx, api = T.mkctx("off"); B.handle_update(ctx, T.cbq("np:auto"))
        self.assertIn("Достойных материалов", texts(api)[-1]); self.assertEqual(ctx.s["drafts"], {})

    def test_own_topic_flow(self):
        ctx, api = topic_ctx(); B.handle_update(ctx, T.cbq("np:topic"))
        ask = api.of("sendMessage")[-1]
        self.assertTrue(ask["reply_markup"]["force_reply"]); self.assertEqual(ctx.s["awaiting"], {"kind": "topic"})
        B.handle_update(ctx, T.msg("  агенты   для кода "))
        self.assertEqual(ctx.topics, ["агенты для кода"]); self.assertIsNone(ctx.s["awaiting"])
        self.assertIn("агенты для кода", texts(api)[-2])                     # «Ищу материалы по теме …»
        did = list(ctx.s["drafts"])[-1]
        self.assertEqual(ctx.s["published"][-1]["counted"], False); self.assertEqual(ctx.s["drafts"][did]["status"], "pending")

    def test_topic_reply_accepted_by_worker_is_recognised(self):
        ctx, api = topic_ctx()                                               # Python про запрос темы не знает: Worker пометил апдейт
        B.handle_update(ctx, {**T.msg("MCP-серверы"), "np_topic": True})
        self.assertEqual(ctx.topics, ["MCP-серверы"]); self.assertEqual(len(ctx.s["drafts"]), 1)

    def test_too_long_topic_keeps_waiting(self):
        ctx, api = topic_ctx(); B.handle_update(ctx, T.cbq("np:topic")); B.handle_update(ctx, T.msg("я" * (C.TOPIC_MAX_LEN + 1)))
        self.assertEqual((ctx.topics, ctx.s["awaiting"]), ([], {"kind": "topic"})); self.assertIn("слишком длинная", texts(api)[-1])

    def test_no_material_and_llm_limit_have_their_own_messages(self):
        ctx, api = topic_ctx(result="none"); B.handle_update(ctx, {**T.msg("котики"), "np_topic": True})
        self.assertIn("Не нашёл подходящих", texts(api)[-2]); self.assertEqual(ctx.s["drafts"], {})
        diag = texts(api)[-1]                                              # диагностика: видно, где оборвался поиск
        for part in ("claude plugins; awesome claude", "GitHub 7, Hacker News 0", "оценено на релевантность: 7", "4/10", "Some repo"):
            self.assertIn(part.lower(), diag.lower())
        ctx, api = topic_ctx(result="llm"); B.handle_update(ctx, {**T.msg("котики"), "np_topic": True})
        self.assertIn("Нейросеть сейчас недоступна", texts(api)[-1])

    def test_new_post_command_in_the_middle_of_editing_restores_buttons(self):
        ctx, api = topic_ctx(); did = B.deliver_draft(ctx, built())
        B.handle_update(ctx, T.cbq(f"edit:{did}")); self.assertEqual(ctx.s["drafts"][did]["status"], "editing")
        B.handle_update(ctx, T.msg("/new_post"))
        self.assertEqual((ctx.s["drafts"][did]["status"], ctx.s["awaiting"]), ("pending", None))

    def test_post_from_new_post_publishes_like_any_other(self):
        ctx, api = topic_ctx(); B.handle_update(ctx, {**T.msg("тема"), "np_topic": True})
        did = list(ctx.s["drafts"])[-1]; B.handle_update(ctx, T.cbq(f"pub:{did}"))
        self.assertEqual((len(api.to("@chan")), ctx.s["drafts"][did]["status"]), (1, "published"))

class TopicPipelineT(unittest.TestCase):
    def setUp(self):
        self.found = CO.mk("MCP servers guide", "https://mcp.dev/guide", "Blog", T.dt.datetime.now(T.dt.timezone.utc), "about mcp", 40)
        self.pool = {**T.item("Cats are great", "https://p.dev/cats"), "score": 8}
        self.s = {"published": [], "pool": [self.pool], "runs": {}, "alerts": {}}
    def ask(self, fail_write=False):
        def ask(p):
            if "Тема поста для Telegram-канала" in p: return {"queries": ["mcp servers", "", "x" * 99, "mcp tools"]}
            if "Владелец просит пост на тему" in p:
                return {"items": [{"id": self.found["id"], "relevance": 9, "category": "ai_tools"}, {"id": self.pool["id"], "relevance": 2, "category": "ai_news"}]}
            if "фактчекер" in p: return {"supported": True}
            if fail_write: raise llm.LLMError("429")
            return T.GOOD
        return ask

    def test_topic_post_uses_found_material_not_the_pool(self):
        seen = {}
        def search(queries, token=None): seen["q"] = queries; return [self.found]
        b = M.build_topic_post(self.s, "2026-01-01", "MCP", ask=self.ask(), fetch=lambda i: T.SRC, link_check=lambda u: True, search=search)
        self.assertEqual(seen["q"], ["mcp servers", "mcp tools"])                # пустой и слишком длинный запросы отброшены
        self.assertEqual((b["cand"]["id"], b["cand"]["category"]), (self.found["id"], "ai_tools"))
        self.assertEqual([p["id"] for p in self.s["pool"]], [self.pool["id"]])    # пул не тронут

    def test_nothing_relevant_gives_none(self):
        ask = lambda p: {"queries": ["x1"]} if "Тема поста" in p else {"items": [{"id": self.found["id"], "relevance": 3, "category": "ai_news"}]}
        self.assertIsNone(M.build_topic_post(self.s, "2026-01-01", "MCP", ask=ask, fetch=lambda i: T.SRC, search=lambda q, t=None: [self.found]))

    def test_llm_limit_is_raised_and_pool_kept(self):
        with self.assertRaises(llm.LLMError):
            M.build_topic_post(self.s, "2026-01-01", "MCP", ask=self.ask(fail_write=True), fetch=lambda i: T.SRC,
                               link_check=lambda u: True, search=lambda q, t=None: [self.found])
        self.assertEqual([p["id"] for p in self.s["pool"]], [self.pool["id"]])    # материал не из пула в пул не попал

    def test_queries_fallback_and_rank_threshold(self):
        self.assertEqual(P.topic_queries("MCP servers", lambda p: {}), ["MCP servers"])     # латиница: используем тему как запрос
        self.assertEqual(P.topic_queries("агенты", lambda p: {"queries": []}), [])          # кириллицу без перевода искать нельзя
        a, b = {**self.found, "points": 5}, {**self.found, "id": "b", "points": 90}
        ranked = P.rank_by_topic("t", [a, b], lambda p: {"items": [{"id": a["id"], "relevance": 7, "category": "github"}, {"id": "b", "relevance": 7, "category": "github"},
                                                                    {"id": "zz", "relevance": 9, "category": "github"}]})
        self.assertEqual([r["id"] for r in ranked], ["b", a["id"]] if a["id"] != "b" else ["b"])   # при равной релевантности — больше очков первым

class SearchTopicT(unittest.TestCase):
    class R:
        def __init__(s, data): s.data = data
        def raise_for_status(s): pass
        def json(s): return s.data
    def test_search_merges_sources_and_filters_rss(self):
        now = int(time.time()); calls = []
        class Sess:
            def get(inner, url, **k):
                calls.append((url, k.get("params", {})))
                if "algolia" in url: return SearchTopicT.R({"hits": [{"title": "MCP news", "url": "https://hn.dev/a", "created_at_i": now, "points": 50}, {"title": "no url"}]})
                return SearchTopicT.R({"items": [{"full_name": "o/mcp", "html_url": "https://github.com/o/mcp", "created_at": "2026-12-01T00:00:00Z", "description": "d", "stargazers_count": 120}]})
        rss_ok = CO.mk("New MCP server released", "https://blog.dev/mcp", "Blog", T.dt.datetime.now(T.dt.timezone.utc), "mcp server for agents")
        rss_no = CO.mk("Weather today", "https://blog.dev/w", "Blog", T.dt.datetime.now(T.dt.timezone.utc), "rain")
        orig = (CO.S, CO.from_rss); CO.S = Sess(); CO.from_rss = lambda: [rss_ok, rss_no]
        try: res = CO.search_topic(["mcp server"])
        finally: CO.S, CO.from_rss = orig
        self.assertEqual(sorted(r["source"] for r in res), ["Blog", "GitHub", "Hacker News"])
        self.assertTrue(any("created_at_i>" in c[1].get("numericFilters", "") for c in calls))

    def test_source_failure_is_not_fatal(self):
        class Boom:
            def get(inner, *a, **k): raise RuntimeError("down")
        orig = (CO.S, CO.from_rss); CO.S = Boom(); CO.from_rss = lambda: []
        try: self.assertEqual(CO.search_topic(["mcp"]), [])
        finally: CO.S, CO.from_rss = orig

if __name__ == "__main__": unittest.main()
