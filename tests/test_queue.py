"""Этап 2 (f12): входящие через очередь Worker вместо getUpdates. Без сети."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
from aidrop import bot as B, inbox as IB, config as C

class FakeInbox:
    def __init__(self, updates=(), fetch_error=None, ack_error=None):
        self.updates, self.acked, self.fetch_error, self.ack_error = list(updates), [], fetch_error, ack_error
        self.langs, self.lang_error = [], None
    def fetch(self):
        if self.fetch_error: raise IB.InboxError(self.fetch_error)
        return self.updates
    def set_lang(self, lang):
        if self.lang_error: raise IB.InboxError(self.lang_error)
        self.langs.append(lang)
    def ack(self, ids):
        if self.ack_error: raise IB.InboxError(self.ack_error)
        self.acked += ids

def up(uid, text): return {"update_id": uid, "message": {"chat": {"id": 42}, "text": text}}

class QueuePollT(unittest.TestCase):
    def test_processes_acks_and_never_touches_getupdates_or_webhook(self):
        ctx, api = T.mkctx("off"); ctx.inbox = FakeInbox([up(10, "/make_full_post"), up(11, "/status")])
        n = B.poll(ctx)
        self.assertEqual((n, ctx.s["offset"], ctx.s["mode"], ctx.inbox.acked), (2, 12, "full", [10, 11]))
        methods = [m for m, _ in api.calls]
        self.assertNotIn("getUpdates", methods); self.assertNotIn("deleteWebhook", methods)
        self.assertIn("setMyCommands", methods)

    def test_already_processed_update_is_acked_not_repeated(self):
        ctx, api = T.mkctx("off"); ctx.s["offset"] = 11
        ctx.inbox = FakeInbox([up(10, "/make_full_post")])
        self.assertEqual(B.poll(ctx), 0)
        self.assertEqual((ctx.s["mode"], ctx.inbox.acked), ("off", [10]))

    def test_bad_update_is_acked_and_does_not_loop(self):
        ctx, api = T.mkctx("off"); ctx.inbox = FakeInbox([{"update_id": 5, "bogus": 1}, up(6, "/make_full_post")])
        B.poll(ctx)
        self.assertEqual((ctx.s["mode"], ctx.inbox.acked), ("full", [5, 6]))

    def test_unavailable_queue_does_not_crash(self):
        ctx, api = T.mkctx("off"); ctx.inbox = FakeInbox(fetch_error="HTTP 500")
        self.assertEqual(B.poll(ctx), 0); self.assertEqual(ctx.s["offset"], 0)

    def test_ack_failure_is_tolerated(self):
        ctx, api = T.mkctx("off"); ctx.inbox = FakeInbox([up(3, "/make_full_post")], ack_error="HTTP 500")
        self.assertEqual(B.poll(ctx), 1); self.assertEqual(ctx.s["mode"], "full")

    def test_without_inbox_old_getupdates_path_kept(self):
        ctx, api = T.mkctx("off")
        orig = api.__class__.__call__
        def call(self, method, payload=None, files=None):
            if method == "getUpdates": self.calls.append((method, payload)); return []
            return orig(self, method, payload, files)
        api.__class__.__call__ = call
        try: B.poll(ctx)
        finally: api.__class__.__call__ = orig
        self.assertIn("getUpdates", [m for m, _ in api.calls]); self.assertIn("deleteWebhook", [m for m, _ in api.calls])

class LangSyncT(unittest.TestCase):
    def test_lang_sent_once_then_only_on_change(self):
        ctx, api = T.mkctx("off"); ctx.inbox = FakeInbox()
        B.poll(ctx); B.poll(ctx)
        self.assertEqual(ctx.inbox.langs, ["ru"])                    # первая синхронизация, дальше без изменений молчим
        ctx.inbox.updates = [up(7, "/lang en")]; B.poll(ctx)
        self.assertEqual((ctx.s["lang"], ctx.inbox.langs), ("en", ["ru", "en"]))

    def test_lang_sync_failure_retried_next_poll(self):
        ctx, api = T.mkctx("off"); ctx.inbox = FakeInbox(); ctx.inbox.lang_error = "HTTP 500"
        B.poll(ctx); self.assertEqual(ctx.inbox.langs, [])
        ctx.inbox.lang_error = None; B.poll(ctx); self.assertEqual(ctx.inbox.langs, ["ru"])

    def test_client_posts_lang(self):
        h = InboxClientT.Http(InboxClientT.R(200, {})); IB.Inbox("https://w.dev", "s", h).set_lang("en")
        self.assertEqual((h.calls[0][1], h.calls[0][2]["json"]), ("https://w.dev/lang", {"lang": "en"}))

class InboxClientT(unittest.TestCase):
    class R:
        def __init__(s, code=200, body=None): s.status_code, s._b = code, body
        def json(s): return s._b
    class Http:
        def __init__(s, r): s.r, s.calls = r, []
        def get(s, url, **k): s.calls.append(("GET", url, k)); return s.r
        def post(s, url, **k): s.calls.append(("POST", url, k)); return s.r

    def test_fetch_and_ack_use_bearer_and_paths(self):
        h = self.Http(self.R(200, {"updates": [{"update_id": 1}]})); ib = IB.Inbox("https://w.dev/", "sec", h)
        self.assertEqual(ib.fetch(), [{"update_id": 1}]); ib.ack([1, 2])
        self.assertEqual(h.calls[0][1], "https://w.dev/queue"); self.assertEqual(h.calls[0][2]["headers"], {"Authorization": "Bearer sec"})
        self.assertEqual((h.calls[1][1], h.calls[1][2]["json"]), ("https://w.dev/ack", {"ids": [1, 2]}))

    def test_errors_become_inboxerror(self):
        for bad in (self.R(403), self.R(200, {"nope": 1})):
            with self.assertRaises(IB.InboxError): IB.Inbox("https://w.dev", "s", self.Http(bad)).fetch()
        with self.assertRaises(IB.InboxError): IB.Inbox("https://w.dev", "s", self.Http(self.R(500))).ack([1])

    def test_from_env_requires_both_and_strips(self):
        for k in ("WORKER_URL", "QUEUE_SECRET"): os.environ.pop(k, None)
        self.assertIsNone(IB.from_env())
        os.environ["WORKER_URL"] = " https://w.dev/ \n"
        try:
            self.assertIsNone(IB.from_env())
            os.environ["QUEUE_SECRET"] = " s\n"
            ib = IB.from_env(); self.assertEqual((ib.url, ib.secret), ("https://w.dev", "s"))
        finally:
            for k in ("WORKER_URL", "QUEUE_SECRET"): os.environ.pop(k, None)

    def test_set_webhook_payload_has_secret_and_keeps_pending(self):
        got = []; orig = IB.TG.api
        IB.TG.api = lambda t, m, p=None, files=None: got.append((m, p)) or True
        os.environ.update({"WORKER_URL": "https://w.dev/", "WEBHOOK_SECRET": "ws"})
        try: self.assertTrue(IB.set_webhook("tok"))
        finally:
            IB.TG.api = orig
            for k in ("WORKER_URL", "WEBHOOK_SECRET"): os.environ.pop(k, None)
        m, p = got[0]
        self.assertEqual((m, p["url"], p["secret_token"], p["drop_pending_updates"]), ("setWebhook", "https://w.dev/telegram", "ws", False))
        self.assertEqual(p["allowed_updates"], ["message", "callback_query"])

if __name__ == "__main__": unittest.main()
