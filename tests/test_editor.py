"""Этап 5: кнопка «✏️ Редактировать» — разбор форматирования Telegram и сценарий правки. Без сети."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
from aidrop import editor as ED, bot as B, pipeline as P

def ent(t, o, l, **k): return {"type": t, "offset": o, "length": l, **k}
def at(text, sub, t, **k):
    """entity типа t на подстроке sub с корректными UTF-16 смещениями"""
    return ent(t, ED.u16len(text[:text.index(sub)]), ED.u16len(sub), **k)

class EntitiesT(unittest.TestCase):
    def test_basic_tags_escape_and_nesting(self):
        self.assertEqual(ED.entities_to_html("a <b> & c", []), "a &lt;b&gt; &amp; c")
        self.assertEqual(ED.entities_to_html("жирный курсив", [ent("bold", 0, 6), ent("italic", 7, 6)]), "<b>жирный</b> <i>курсив</i>")
        self.assertEqual(ED.entities_to_html("abcdef", [ent("bold", 0, 6), ent("italic", 2, 2)]), "<b>ab<i>cd</i>ef</b>")
        self.assertEqual(ED.entities_to_html("abcdef", [ent("bold", 0, 4), ent("italic", 2, 4)]).count("<"), 4)    # пересечение не ломает разбор

    def test_utf16_offsets_with_emoji(self):
        # «😀» занимает 2 единицы UTF-16, поэтому «hi» начинается с offset 3
        self.assertEqual(ED.entities_to_html("😀 hi ok", [ent("bold", 3, 2)]), "😀 <b>hi</b> ok")

    def test_links_quotes_code_and_ignored_types(self):
        self.assertEqual(ED.entities_to_html("тут", [ent("text_link", 0, 3, url="https://a.dev/x?a=1&b=2")]), '<a href="https://a.dev/x?a=1&amp;b=2">тут</a>')
        self.assertEqual(ED.entities_to_html("тут", [ent("text_link", 0, 3, url="javascript:alert(1)")]), "тут")      # опасные схемы отбрасываем
        self.assertEqual(ED.entities_to_html("site.io", [ent("url", 0, 7)]), "site.io")                                 # голые url/хэштеги — обычный текст
        self.assertEqual(ED.entities_to_html("q\nw", [ent("blockquote", 0, 3)]), "<blockquote>q\nw</blockquote>")
        self.assertEqual(ED.entities_to_html("npx x", [ent("code", 0, 5)]), "<code>npx x</code>")

    def test_parse_edit_splits_headline_and_body(self):
        text = "📰 Заголовок\n\nТело курсив 😀 жирный"
        h, plain, html_ = ED.parse_edit(text, [at(text, "жирный", "bold"), at(text, "курсив", "italic")], "📰")
        self.assertEqual((h, plain), ("Заголовок", "Тело курсив 😀 жирный"))
        self.assertEqual(html_, "Тело <i>курсив</i> 😀 <b>жирный</b>")
        self.assertEqual(ED.parse_edit("Заг\nТекст  \n\n", [], "")[:2], ("Заг", "Текст"))

    def test_formatting_of_headline_does_not_leak_into_body(self):
        text = "Заголовок\nТело"
        h, plain, html_ = ED.parse_edit(text, [ent("bold", 0, len(text))], "")           # жирным выделили всё сообщение
        self.assertEqual(html_, "<b>Тело</b>")

    def test_parse_edit_requires_headline_and_body(self):
        for t in ("", "Только заголовок", "Заголовок\n\n   ", "📰\nтекст"):
            with self.assertRaises(ValueError): ED.parse_edit(t, [], "📰")

class FlowT(unittest.TestCase):
    def setUp(self):
        self.ctx, self.api = T.mkctx("full", image=lambda built: b"\xff\xd8J")
        built = {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": P.render(T.GOOD, T.item())}
        self.did = B.deliver_draft(self.ctx, built)
        self.api.calls.clear()

    def edit_msg(self, text, entities=None):
        return {"update_id": 3, "message": {"chat": {"id": 42}, "text": text, "entities": entities or []}}

    def test_buttons_present(self):
        kb = B.keyboard("d1")["inline_keyboard"]
        self.assertEqual(kb[1][0]["callback_data"], "edit:d1")
        self.assertEqual([b["callback_data"] for b in kb[0]], ["pub:d1", "redo:d1"])

    def test_edit_button_sends_editable_text_and_cancel(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}"))
        d = self.ctx.s["drafts"][self.did]
        self.assertEqual((d["status"], self.ctx.s["awaiting"]), ("editing", {"draft": self.did, "kind": "edit"}))
        self.assertTrue(any(p.get("reply_markup") == {"inline_keyboard": []} for p in self.api.of("editMessageReplyMarkup")))
        msgs = self.api.of("sendMessage")
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], f"cancel:{self.did}")
        self.assertTrue(msgs[1]["text"].startswith("<b>Acme выпустила Foo 2.0</b>\n\n")); self.assertIn("<b>Foo 2.0</b>", msgs[1]["text"])
        self.assertNotIn("#AIDrop", msgs[1]["text"])                                    # ссылка и хэштеги добавятся сами

    def test_edited_text_keeps_formatting_photo_and_footer(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}")); self.api.calls.clear()
        text = "🐙 Новый заголовок\n\nВот так курсивом и ссылка тут 🚀"
        B.handle_update(self.ctx, self.edit_msg(text, [at(text, "курсивом", "italic"), at(text, "ссылка", "text_link", url="https://x.dev")]))
        photos = self.api.of("sendPhoto"); self.assertEqual(len(photos), 1)
        self.assertEqual(photos[0]["photo"], "FID")                                      # та же картинка
        cap = photos[0]["caption"]
        self.assertIn("<b>🐙 Новый заголовок</b>", cap); self.assertNotIn("🐙 🐙", cap)                 # эмодзи категории не задваивается
        self.assertIn("<i>курсивом</i>", cap); self.assertIn('<a href="https://x.dev">ссылка</a>', cap)
        self.assertIn("🔗 <a href=", cap); self.assertIn("#AIDrop", cap)
        self.assertNotIn("Вышел", cap)
        self.assertEqual(len(self.ctx.s["published"]), 1)                                # история не дублируется
        new = self.ctx.s["drafts"][max(self.ctx.s["drafts"], key=lambda k: int(k[1:]))]
        self.assertEqual((self.ctx.s["drafts"][self.did]["status"], new["status"], self.ctx.s["awaiting"]), ("replaced", "pending", None))
        self.assertTrue(new["fields"]["edited"])
        self.assertEqual([b["callback_data"] for b in photos[0]["reply_markup"]["inline_keyboard"][0]], [f"pub:d{self.ctx.s['draft_seq']}", f"redo:d{self.ctx.s['draft_seq']}"])

    def test_formatting_survives_publish(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}")); self.api.calls.clear()
        t = "Заг\nЖирный и код"
        B.handle_update(self.ctx, self.edit_msg(t, [at(t, "Жирный", "bold"), at(t, "код", "code")]))
        new_id = f"d{self.ctx.s['draft_seq']}"; self.api.calls.clear()
        B.handle_update(self.ctx, T.cbq(f"pub:{new_id}"))
        sent = self.api.to("@chan")[0]
        self.assertIn("<b>Жирный</b> и <code>код</code>", sent["caption"])

    def test_warns_about_numbers_and_names_not_in_source(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}")); self.api.calls.clear()
        B.handle_update(self.ctx, self.edit_msg("Заг\nУскорение в 77 раз в BarPro"))
        warn = [p["text"] for p in self.api.of("sendMessage") if "⚠️" in p.get("text", "")]
        self.assertEqual(len(warn), 1); self.assertIn("77", warn[0]); self.assertIn("BarPro", warn[0])
        self.assertEqual(len(self.api.of("sendPhoto")), 1)                               # текст всё равно принят «как есть»

    def test_bad_text_asks_again_and_keeps_waiting(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}")); self.api.calls.clear()
        B.handle_update(self.ctx, self.edit_msg("Только заголовок"))
        self.assertIn("Не получилось разобрать", self.api.of("sendMessage")[-1]["text"])
        self.assertEqual(self.ctx.s["awaiting"]["kind"], "edit"); self.assertEqual(self.ctx.s["drafts"][self.did]["status"], "editing")
        self.assertEqual(self.api.of("sendPhoto"), [])

    def test_too_long_rejected(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}")); self.api.calls.clear()
        B.handle_update(self.ctx, self.edit_msg("Заг\n" + "Слово " * 800))
        self.assertIn("длиннее лимита", self.api.of("sendMessage")[-1]["text"]); self.assertEqual(self.ctx.s["awaiting"]["kind"], "edit")
        self.assertEqual(self.api.of("sendPhoto"), [])

    def test_photo_post_never_split_into_two_messages(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}")); self.api.calls.clear()
        long_text = "Заг\n" + ("Слово " * 200)                         # ~1200 символов: больше подписи к фото
        B.handle_update(self.ctx, self.edit_msg(long_text))
        msg = self.api.of("sendMessage")[-1]["text"]
        self.assertIn("1024", msg); self.assertIn("Сократи", msg)
        self.assertEqual((self.api.of("sendPhoto"), self.ctx.s["awaiting"]["kind"]), ([], "edit"))     # ничего не отправлено, правка продолжается
        self.api.calls.clear()
        B.handle_update(self.ctx, self.edit_msg("Заг\n" + ("Слово " * 100)))                           # ~600: умещается
        photos = self.api.of("sendPhoto")
        self.assertEqual(len(photos), 1); self.assertIn("caption", photos[0])
        self.assertFalse([p for p in self.api.of("sendMessage") if "Слово" in p.get("text", "")])       # текста отдельным сообщением нет
        self.assertLessEqual(P.visible_len(photos[0]["caption"]), 1024)

    def test_exactly_at_limit_is_accepted_and_one_over_is_not(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}"))
        overhead = P.visible_len(P.render({**T.GOOD, "headline": "З", "body": "x", "edited": True, "body_html": "x"}, T.item())) - 1
        self.api.calls.clear()
        B.handle_update(self.ctx, self.edit_msg("З\n" + "я" * (1024 - overhead + 1)))
        self.assertEqual(self.api.of("sendPhoto"), [])
        B.handle_update(self.ctx, self.edit_msg("З\n" + "я" * (1024 - overhead)))
        self.assertEqual(len(self.api.of("sendPhoto")), 1)

    def test_text_only_draft_allows_long_post_and_instruction_mentions_limit(self):
        ctx, api = T.mkctx("full")                                    # без картинки
        built = {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": P.render(T.GOOD, T.item())}
        did = B.deliver_draft(ctx, built); api.calls.clear()
        B.handle_update(ctx, T.cbq(f"edit:{did}"))
        self.assertNotIn("1024", api.of("sendMessage")[0]["text"])
        api.calls.clear(); B.handle_update(ctx, self.edit_msg("Заг\n" + "Слово " * 400))             # ~2400 символов
        self.assertEqual(len(api.of("sendMessage")), 1); self.assertEqual(api.of("sendPhoto"), [])
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}"))                                         # а с картинкой лимит назван заранее
        self.assertIn("1024", self.api.of("sendMessage")[0]["text"])

    def test_rewrite_that_overflows_caption_is_shortened_once(self):
        long_body = "Слово про Foo 2.0 " * 70                                    # ~1260 символов
        short = {"headline": "Foo 2.0 коротко", "body": "Коротко про Foo 2.0 🚀"}
        seen = []
        def ask(p):
            if "фактчекер" in p: return {"supported": True}
            if "Сократи так, чтобы пост целиком" in p: seen.append("shorten"); return short
            if "ПРОСЬБА ВЛАДЕЛЬЦА" in p: seen.append("rewrite"); return {"headline": "Foo 2.0", "body": long_body}
            return T.GOOD
        ctx, api = T.mkctx("full", ask=ask, image=lambda b: b"\xff\xd8J")
        built = {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": P.render(T.GOOD, T.item())}
        did = B.deliver_draft(ctx, built); api.calls.clear()
        B.handle_update(ctx, T.cbq(f"redo:{did}")); B.handle_update(ctx, T.msg("добавь подробностей"))
        self.assertEqual(seen, ["rewrite", "shorten"])
        photos = api.of("sendPhoto"); self.assertEqual(len(photos), 1); self.assertIn("caption", photos[0])
        self.assertIn("Коротко про Foo 2.0", photos[0]["caption"])

    def test_cancel_restores_buttons(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}")); self.api.calls.clear()
        B.handle_update(self.ctx, T.cbq(f"cancel:{self.did}"))
        d = self.ctx.s["drafts"][self.did]
        self.assertEqual((d["status"], self.ctx.s["awaiting"]), ("pending", None))
        kb = [p for p in self.api.of("editMessageReplyMarkup")][-1]["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb[0][0]["callback_data"], f"pub:{self.did}"); self.assertEqual(kb[1][0]["callback_data"], f"edit:{self.did}")
        B.handle_update(self.ctx, T.cbq(f"cancel:{self.did}"))                           # повторная отмена безвредна
        self.assertIn("Нечего отменять", self.api.of("sendMessage")[-1]["text"])

    def test_command_during_edit_restores_draft(self):
        B.handle_update(self.ctx, T.cbq(f"edit:{self.did}")); self.api.calls.clear()
        B.handle_update(self.ctx, T.msg("/make_full_post"))
        self.assertEqual(self.ctx.s["drafts"][self.did]["status"], "pending"); self.assertIsNone(self.ctx.s["awaiting"])
        self.assertTrue(self.api.of("editMessageReplyMarkup"))

    def test_rewrite_after_edit_drops_manual_html(self):
        new = {"headline": "Совсем другой", "body": "Новый текст от модели про Foo 2.0"}
        ctx, api = T.mkctx("full", ask=lambda p: {"supported": True} if "фактчекер" in p else (new if "ПРОСЬБА ВЛАДЕЛЬЦА" in p else T.GOOD))
        built = {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": P.render(T.GOOD, T.item())}
        did = B.deliver_draft(ctx, built)
        B.handle_update(ctx, T.cbq(f"edit:{did}"))
        t = "Заг\nРучной текст"
        B.handle_update(ctx, self.edit_msg(t, [at(t, "Ручной", "bold")]))
        did2 = f"d{ctx.s['draft_seq']}"
        self.assertIn("<b>Ручной</b>", ctx.s["drafts"][did2]["post"])
        B.handle_update(ctx, T.cbq(f"redo:{did2}")); B.handle_update(ctx, T.msg("перепиши"))
        post = ctx.s["drafts"][f"d{ctx.s['draft_seq']}"]["post"]
        self.assertIn("Новый текст от модели", post); self.assertNotIn("Ручной", post)

    def test_edit_then_stale_button(self):
        ctx, api = T.mkctx("full")
        built = {"cand": T.item(), "fields": T.GOOD, "text": T.SRC, "post": P.render(T.GOOD, T.item())}
        did = B.deliver_draft(ctx, built); api.calls.clear()
        B.handle_update(ctx, T.cbq(f"edit:{did}")); B.handle_update(ctx, self.edit_msg("Заг\nТекст"))
        self.assertEqual([b["callback_data"][:4] for b in api.of("sendMessage")[-1]["reply_markup"]["inline_keyboard"][0]], ["pub:", "redo"])
        api.calls.clear(); B.handle_update(ctx, T.cbq(f"edit:{did}"))                     # кнопка старого, уже заменённого поста
        self.assertIn("уже обработан", api.of("sendMessage")[-1]["text"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
