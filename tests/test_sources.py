"""f15 (этап 3): источники, баланс сбора, поиск по теме, sourcescheck. Без сети."""
import os, sys, unittest, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
from aidrop import collect as CO, main as M, pipeline as P, config as C

NOW = dt.datetime.now(dt.timezone.utc)
def it(n, src, pts=0, kind="news", age=0):
    k = f"{src.replace(' ', '').lower()}{n}"          # у каждого заголовка свои слова, иначе дедуп по заголовкам склеит записи
    return CO.mk(f"story{k} item{k} topic{k}", f"https://{src.replace(' ', '').lower()}.dev/{n}", src, NOW - dt.timedelta(hours=age), "desc", pts, kind)

class ConfigT(unittest.TestCase):
    def test_sources_are_sane(self):
        names = [n for n, _ in C.FEEDS]; urls = [u for _, u in C.FEEDS]
        self.assertGreaterEqual(len(C.FEEDS), 20)
        self.assertEqual(len(set(names)), len(names)); self.assertEqual(len(set(urls)), len(urls))
        self.assertTrue(all(u.startswith("https://") for u in urls))
        self.assertTrue(all(q.startswith("topic:") for q in C.GITHUB_QUERIES)); self.assertGreaterEqual(len(C.HN_QUERIES), 10)

class BalanceT(unittest.TestCase):
    def test_github_and_hn_are_not_starved_by_feeds(self):
        feeds = [it(i, f"Feed{i % 12}", age=i) for i in range(120)]
        gh = [it(i, "GitHub", pts=100 + i, kind="github") for i in range(10)]
        hn = [it(i, "Hacker News", pts=90 + i) for i in range(10)]
        out = CO.balance(feeds + hn + gh)                                   # порядок как в collect_all: сначала ленты
        self.assertLessEqual(len(out), C.COLLECT_LIMIT)
        srcs = [x["source"] for x in out]
        self.assertGreaterEqual(srcs.count("GitHub"), 10); self.assertGreaterEqual(srcs.count("Hacker News"), 10)
        for i in range(12): self.assertLessEqual(srcs.count(f"Feed{i}"), C.DEFAULT_SOURCE_CAP)
        self.assertEqual([x["source"] for x in out[:20]].count("Feed0"), 0)    # сначала зарезервированная доля агрегаторов
        self.assertTrue(len({x["source"] for x in out if x["source"].startswith("Feed")}) >= 10)   # ленты представлены широко

    def test_best_first_inside_source(self):
        out = CO.balance([it(1, "GitHub", 5, "github"), it(2, "GitHub", 500, "github"), it(3, "Blog", age=50), it(4, "Blog", age=1)])
        self.assertEqual([x["title"] for x in out if x["source"] == "GitHub"][0], "storygithub2 itemgithub2 topicgithub2")
        self.assertEqual([x["title"] for x in out if x["source"] == "Blog"][0], "storyblog4 itemblog4 topicblog4")      # свежее первым

    def test_do_collect_scores_in_chunks_and_keeps_github(self):
        items = [it(i, f"Feed{i % 12}", age=i) for i in range(100)] + [it(1, "GitHub", 300, "github")]
        prompts = []
        def ask(p):
            prompts.append(p); ids = [l.split(" | ")[0] for l in p.split("Кандидаты:\n")[1].splitlines()]
            return {"items": [{"id": i, "score": 8, "category": "ai_news"} for i in ids]}
        s = {"published": [], "pool": [], "runs": {}, "alerts": {}}
        M.do_collect(s, ask=ask, items=items)
        self.assertGreaterEqual(len(prompts), 2)                             # >30 материалов -> несколько вызовов
        self.assertTrue(all(len(p.split("Кандидаты:\n")[1].splitlines()) <= C.SCORE_CHUNK for p in prompts))
        self.assertIn("GitHub", {p["source"] for p in s["pool"]}); self.assertLessEqual(len(s["pool"]), C.POOL_MAX)

class TopicSearchT(unittest.TestCase):
    class R:
        def __init__(s, d): s.d, s.ok, s.status_code = d, True, 200
        def raise_for_status(s): pass
        def json(s): return s.d
    def test_github_topic_query_has_no_readme_noise(self):
        seen = []
        class Sess:
            def get(inner, url, **k):
                seen.append((url, k.get("params", {}))); return TopicSearchT.R({"hits": [], "items": []})
        orig = (CO.S, CO.from_rss); CO.S = Sess(); CO.from_rss = lambda: []
        try: CO.search_topic(["claude plugins"])
        finally: CO.S, CO.from_rss = orig
        q = [p["q"] for u, p in seen if "github" in u][0]
        self.assertIn("in:name,description,topics", q); self.assertNotIn("readme", q); self.assertIn("pushed:>", q)

    def test_query_prompt_forbids_filler_words(self):
        seen = []
        P.topic_queries("лучшие плагины", lambda p: seen.append(p) or {"queries": ["claude plugins"]})
        self.assertIn("best", seen[0]); self.assertIn("awesome", seen[0])

    def test_rank_stats_report_best_even_when_all_irrelevant(self):
        a = CO.mk("Some repo", "https://x.dev/a", "GitHub", NOW, "d", 10, "github"); stats = {}
        r = P.rank_by_topic("t", [a], lambda p: {"items": [{"id": a["id"], "relevance": 4, "category": "github"}]}, stats)
        self.assertEqual((r, stats["rated"], stats["best"], stats["best_title"]), ([], 1, 4.0, "Some repo"))

    def test_build_topic_post_fills_report_when_nothing_found(self):
        a = CO.mk("Some repo", "https://x.dev/a", "GitHub", NOW, "d", 10, "github")
        ask = lambda p: {"queries": ["claude plugins"]} if "Тема поста" in p else {"items": [{"id": a["id"], "relevance": 3, "category": "github"}]}
        s = {"published": [], "pool": [], "runs": {}, "alerts": {}}; rep = {}
        self.assertIsNone(M.build_topic_post(s, "2026-01-01", "плагины", ask=ask, search=lambda q, t=None: [a], report=rep))
        self.assertEqual((rep["queries"], rep["found"], rep["rated"], rep["best"]), (["claude plugins"], {"GitHub": 1}, 1, 3.0))

class SourcesCheckT(unittest.TestCase):
    class Resp:
        def __init__(s, code=200, content=b"", data=None): s.status_code, s.content, s._d, s.ok = code, content, data or {}, code < 400
        def json(s): return s._d
    def test_check_reports_ok_empty_and_failed_feeds(self):
        atom = ("<?xml version='1.0'?><rss version='2.0'><channel><title>t</title><item><title>a</title><link>https://a.dev/1</link>"
                "<pubDate>" + NOW.strftime("%a, %d %b %Y %H:%M:%S +0000") + "</pubDate></item></channel></rss>").encode()
        class Sess:
            def get(inner, url, **k):
                if "openai.com" in url: return SourcesCheckT.Resp(200, atom)
                if "blog.google" in url: return SourcesCheckT.Resp(403)
                if "algolia" in url: return SourcesCheckT.Resp(200, data={"hits": [{}, {}]})
                if "api.github.com" in url: return SourcesCheckT.Resp(200, data={"items": [{}]})
                raise RuntimeError("down")
        orig = CO.S; CO.S = Sess()
        try: lines = CO.check_sources()
        finally: CO.S = orig
        text = "\n".join(lines)
        self.assertIn("✅ OpenAI: HTTP 200, записей 1, свежих (за 72 ч) 1", text); self.assertIn("❌ Google AI: HTTP 403", text)
        self.assertIn("❌ Hugging Face: RuntimeError", text); self.assertIn("Ленты: 1 из", lines[0])
        self.assertIn("HN «Claude Code»: HTTP 200, материалов 2", text); self.assertIn("GitHub «topic:mcp»: HTTP 200, репозиториев 1", text)

class FeedRetryT(unittest.TestCase):
    class Resp:
        def __init__(s, code, headers=None): s.status_code, s.headers, s.content = code, headers or {}, b""
    def test_one_retry_on_429_waiting_retry_after_capped(self):
        seq = [FeedRetryT.Resp(429, {"retry-after": "120"}), FeedRetryT.Resp(200)]; slept = []
        class Sess:
            def get(inner, url, **k): return seq.pop(0)
        orig = (CO.S, CO.time.sleep); CO.S = Sess(); CO.time.sleep = slept.append
        try: r = CO.get_feed("https://x.dev/feed")
        finally: CO.S, CO.time.sleep = orig
        self.assertEqual((r.status_code, slept, seq), (200, [10], []))

    def test_no_second_retry_and_bad_header_tolerated(self):
        seq = [FeedRetryT.Resp(429, {"retry-after": "Wed, 21 Oct"}), FeedRetryT.Resp(429)]; slept = []
        class Sess:
            def get(inner, url, **k): return seq.pop(0)
        orig = (CO.S, CO.time.sleep); CO.S = Sess(); CO.time.sleep = slept.append
        try: r = CO.get_feed("https://x.dev/feed")
        finally: CO.S, CO.time.sleep = orig
        self.assertEqual((r.status_code, slept), (429, [5]))

if __name__ == "__main__": unittest.main()
