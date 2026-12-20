"""Сквозной сценарий: автопост -> переписать -> редактировать -> подборка -> публикация, с сохранением и загрузкой state.json между шагами.
Ловит то, что отдельные тесты не видят: несериализуемые данные, потерянные поля, зависшие статусы."""
import os, sys, json, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
import test_digest as D
from aidrop import bot as B, main as M, state as ST, pipeline as P

def roundtrip(ctx):
    """Сохраняем как это делает workflow и читаем обратно; всё важное должно пережить запись."""
    json.dumps(ctx.s, ensure_ascii=False)                                  # несериализуемое (даты, объекты) упало бы здесь
    ST.save(ctx.s); back = ST.load()
    for k in ("published", "drafts", "mode", "lang", "awaiting", "draft_seq"):
        if k in ctx.s: assert back[k] == json.loads(json.dumps(ctx.s[k])), k
    return back

class DayInTheLifeT(unittest.TestCase):
    def test_full_scenario_survives_state_roundtrips(self):
        ctx, api = T.mkctx("off", pool=[{**T.item(), "score": 9}])
        B.handle_update(ctx, T.msg("/auto_post")); self.assertEqual(roundtrip(ctx)["mode"], "full")

        M._do_slot("publish", ctx.s, ctx, "2026-01-01", False, None)                       # плановый слот
        did = list(ctx.s["drafts"])[-1]; roundtrip(ctx)
        self.assertEqual(ctx.s["drafts"][did]["status"], "pending")

        B.handle_update(ctx, T.cbq(f"redo:{did}")); roundtrip(ctx)                         # «Переписать» -> правка текстом
        B.handle_update(ctx, T.msg("сделай короче")); roundtrip(ctx)
        did2 = list(ctx.s["drafts"])[-1]
        self.assertEqual((ctx.s["drafts"][did]["status"], ctx.s["drafts"][did2]["status"], ctx.s["awaiting"]), ("replaced", "pending", None))

        B.handle_update(ctx, T.cbq(f"edit:{did2}")); roundtrip(ctx)                        # «Редактировать»
        B.handle_update(ctx, {"update_id": 9, "message": {"chat": {"id": 42}, "text": "Новый заголовок\n\nНовое тело поста про агента 🚀",
                                                           "entities": [{"type": "bold", "offset": 0, "length": 5}]}}); roundtrip(ctx)
        did3 = list(ctx.s["drafts"])[-1]
        self.assertTrue(ctx.s["drafts"][did3]["fields"].get("edited")); self.assertEqual(ctx.s["drafts"][did3]["status"], "pending")

        _, used = P.write_digest("MCP", D.CANDS, D.TEXTS, lambda p: D.digest_json())          # /new_post -> подборка
        fields = P.write_digest("MCP", D.CANDS, D.TEXTS, lambda p: D.digest_json())[0]; item = P.digest_item("MCP", used)
        built = {"cand": item, "fields": fields, "text": "\n".join(D.TEXTS), "post": P.render(fields, item), "lint_left": []}
        ctx.build_topic = lambda topic, report=None: built
        B.handle_update(ctx, T.msg("/new_post")); B.handle_update(ctx, T.cbq("np:topic")); roundtrip(ctx)
        self.assertEqual(ctx.s["awaiting"], {"kind": "topic"})
        B.handle_update(ctx, T.msg("Лучшие MCP серверы")); back = roundtrip(ctx)
        did4 = list(back["drafts"])[-1]
        self.assertEqual((len(back["drafts"][did4]["item"]["urls"]), back["published"][-1]["counted"], back["awaiting"]), (3, False, None))

        B.handle_update(ctx, T.cbq(f"pub:{did4}")); roundtrip(ctx)                          # публикация подборки
        self.assertEqual(ctx.s["drafts"][did4]["status"], "published")
        sent = api.to("@chan"); self.assertEqual(len(sent), 1); self.assertEqual(sent[0]["text"].count("<a href="), 3)
        B.handle_update(ctx, T.cbq(f"pub:{did4}")); self.assertEqual(len(api.to("@chan")), 1)   # повторное нажатие не дублирует пост

        B.handle_update(ctx, T.msg("/stop_auto_post")); self.assertEqual(roundtrip(ctx)["mode"], "off")
        self.assertEqual([p["status"] for p in ctx.s["published"]].count("published"), 1)

class StateSizeT(unittest.TestCase):
    def test_finished_drafts_are_trimmed_but_open_ones_keep_the_source_text(self):
        big = "x" * 9000
        s = ST.load(); s["drafts"] = {"d1": {"status": "published", "text": big}, "d2": {"status": "replaced", "text": big}, "d3": {"status": "rejected", "text": big},
                                      "d4": {"status": "pending", "text": big}, "d5": {"status": "rework", "text": big}, "d6": {"status": "editing", "text": big}}
        ST.save(s); back = ST.load()["drafts"]
        self.assertEqual([len(back[k]["text"]) for k in ("d1", "d2", "d3")], [600, 600, 600])
        self.assertEqual([len(back[k]["text"]) for k in ("d4", "d5", "d6")], [9000, 9000, 9000])

if __name__ == "__main__": unittest.main()
