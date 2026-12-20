"""f20: эмодзи в постах обязательны, но в разумном количестве и к месту. Без сети."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import test_offline as T
import test_digest as D
from aidrop import pipeline as P, main as M, config as C

def fields(body, headline="Заголовок", **kw): return {"headline": headline, "body": body, **kw}

class DetectT(unittest.TestCase):
    def test_emojis_are_found_and_plain_symbols_are_not(self):
        self.assertEqual(P.emojis("Привет 🚀 мир ⚡ и ❤️ ещё ❤"), ["🚀", "⚡", "❤", "❤"])      # ❤️ и ❤ — один и тот же
        self.assertEqual(P.emojis("👨‍💻 пишет код"), ["👨‍💻"])                                        # составной эмодзи считается одним
        self.assertEqual(P.emojis("раньше → теперь • пункт – тире \"кавычки\" №5 © 2026"), [])      # стрелки, маркеры, знаки — не эмодзи
        self.assertEqual(P.emojis(""), []); self.assertEqual(P.emojis(None), [])

class LintT(unittest.TestCase):
    def probs(self, body, **kw): return P.lint(fields(body, **kw))
    def test_required(self):
        self.assertTrue(any("нет эмодзи" in p for p in self.probs("Короткий пост без эмодзи")))
        self.assertEqual(self.probs("Короткий пост 🚀"), [])
        en = P.lint(fields("Short post without emoji", lang="en")); self.assertTrue(any("no emoji" in p for p in en))

    def test_reasonable_amount_and_quality(self):
        self.assertEqual(self.probs("Раз 🚀 два ⚡ три 🔧"), [])                                    # до трёх — норма
        self.assertTrue(any("слишком много эмодзи (4)" in p for p in self.probs("Раз 🚀 два ⚡ три 🔧 четыре 🎯")))
        self.assertTrue(any("повторяется" in p for p in self.probs("Раз 🚀 два 🚀")))              # один и тот же дважды — плохо
        self.assertTrue(any("в заголовке" in p for p in self.probs("Пост 🚀", headline="Заголовок 🚀")))

    def test_digest_allows_more_but_not_too_many(self):
        f, _ = P.write_digest("MCP", D.CANDS, D.TEXTS, lambda p: D.digest_json())          # в intro один эмодзи
        self.assertEqual(P.lint(f), [])
        five = {**f, "body": f["body"] + " 🧰 🛠 🎯 🚀"}                                          # всего 5: предел подборки
        self.assertFalse(any("слишком много" in p for p in P.lint(five)))
        six = {**f, "body": f["body"] + " 🧰 🛠 🎯 🚀 ⭐"}
        self.assertTrue(any("слишком много эмодзи (6)" in p for p in P.lint(six)))
        self.assertTrue(any("нет эмодзи" in p for p in P.lint({**f, "body": f["body"].replace("🔌", "")})))

class FallbackT(unittest.TestCase):
    def test_ensure_emoji_adds_one_to_first_paragraph_only_when_missing(self):
        f = fields("Первая фраза.\n\nВторая фраза.")
        got = P.ensure_emoji(f, "github")
        self.assertEqual(got["body"], "Первая фраза. ⭐\n\nВторая фраза.")
        self.assertIs(P.ensure_emoji(fields("Уже есть 🚀"), "github")["body"].count("🚀"), 1)
        for cat in C.CATEGORIES: self.assertEqual(len(P.emojis(P.ensure_emoji(f, cat)["body"])), 1)
        self.assertEqual(len(P.emojis(P.ensure_emoji(f, "unknown")["body"])), 1)

    def test_build_post_never_sends_post_without_emoji(self):
        no_emoji = {"headline": "Acme выпустила Foo 2.0", "body": "Вышел **Foo 2.0** — локальный open-source агент для кода. Можно попробовать на Python и Rust, добавлено 3 команды."}
        def ask(p):
            if "фактчекер" in p: return {"supported": True}
            return no_emoji                                            # нейросеть упорно «забывает» эмодзи, в том числе при правке
        s = {"published": [], "pool": [{**T.item(), "score": 9}], "runs": {}, "alerts": {}}
        b = M.build_post(s, "2026-01-01", ask=ask, fetch=lambda i: T.SRC, link_check=lambda u: True, cap=False)
        self.assertIsNotNone(b); self.assertEqual(P.emojis(b["fields"]["body"]), ["⭐"]); self.assertEqual(P.lint(b["fields"]), [])
        self.assertIn("⭐", b["post"])                                                              # и в самом посте (категория github)

class KeepT(unittest.TestCase):
    def test_rewrite_and_translate_keep_the_emoji(self):
        f = fields("Вышел **Foo** 🚀\n\nУмеет 3 команды.")
        out = P.rewrite(f, "сделай короче", "src", lambda p: {"headline": "H", "body": "Вышел **Foo**. Умеет 3 команды."})
        self.assertEqual(P.emojis(out["body"]), ["🚀"]); self.assertTrue(out["body"].startswith("Вышел **Foo**."))
        tr = P.translate({**f, "lang": "ru"}, "en", lambda p: {"headline": "H", "body": "Foo is out. It has 3 commands."})
        self.assertEqual(P.emojis(tr["body"]), ["🚀"])
        kept = P.rewrite(f, "сделай короче", "src", lambda p: {"headline": "H", "body": "Вышел Foo ⚡"})
        self.assertEqual(P.emojis(kept["body"]), ["⚡"])                                          # своё эмодзи модели не заменяем

    def test_owner_can_remove_emoji(self):
        f = fields("Вышел **Foo** 🚀")
        for instr in ("убери эмодзи", "без эмодзи пожалуйста", "удали все эмодзи", "remove the emoji", "no emoji"):
            out = P.rewrite(f, instr, "src", lambda p: {"headline": "H", "body": "Вышел Foo"})
            self.assertEqual(P.emojis(out["body"]), [], instr)
        out = P.rewrite(f, "добавь эмодзи", "src", lambda p: {"headline": "H", "body": "Вышел Foo"})
        self.assertEqual(P.emojis(out["body"]), ["🚀"])                                           # просьба «добавь» не отключает защиту

class PromptT(unittest.TestCase):
    def test_prompts_demand_emoji(self):
        self.assertIn("Пост без эмодзи будет отклонён", P.WRITE_PROMPT); self.assertIn("A post without emoji will be rejected", P.WRITE_PROMPT_EN)
        self.assertIn("Эмодзи обязательны", P.DIGEST_PROMPT); self.assertIn("Emoji are required", P.DIGEST_PROMPT_EN)
        self.assertIn("Эмодзи (1–3 по смыслу) сохраняй", P.REWRITE_PROMPT); self.assertIn("Keep the emoji (1–3 that fit)", P.REWRITE_PROMPT_EN)

class PolishAndNumbersT(unittest.TestCase):
    def test_numbers_written_as_words_are_accepted(self):
        src = "Setup takes about five minutes. The tool has twenty plugins and three modes. Установка занимает пять минут, двух режимов хватает."
        self.assertEqual(P.check_numbers("Настройка за 5 минут, 20 плагинов, 3 режима, 2 режима", src), [])
        self.assertEqual(P.check_numbers("Ускорение в 7 раз и 45 плагинов", src), ["7", "45"])             # выдуманное по-прежнему ловится
        self.assertEqual(P.check_numbers("Рост на 5,5%", "five percent"), ["5,5"])                          # слово не оправдывает дробь

    def test_language_problem_goes_to_autofix_not_to_rejection(self):
        english_in_ru = fields("Tool is an open-source server that offers three utilities for agents 🚀", lang="ru")
        self.assertTrue(any("на русском" in p for p in P.lint(english_in_ru)))
        self.assertTrue(any("in English" in p for p in P.lint(fields("Инструмент для агентов с открытым кодом и тремя утилитами 🚀", lang="en"))))
        fixed, left = P.polish(english_in_ru, "src", lambda p: {"headline": "H", "body": "Open-source сервер с тремя утилитами для агентов 🚀"}, "ai_tools")
        self.assertEqual(left, []); self.assertIn("тремя утилитами", fixed["body"])

    def test_polish_fixes_repeated_emoji_then_adds_fallback(self):
        calls = []
        dup = fields("Сервер для агентов 🔌 и ещё 🔌 одна фраза")
        fixed, left = P.polish(dup, "src", lambda p: calls.append(1) or {"headline": "H", "body": "Сервер для агентов 🔌 и ещё одна фраза 🛠"}, "ai_tools")
        self.assertEqual((left, len(calls)), ([], 1))
        stubborn, left = P.polish(fields("Пост без эмодзи про агентов"), "src", lambda p: {"headline": "H", "body": "Пост без эмодзи про агентов"}, "github")
        self.assertEqual((left, P.emojis(stubborn["body"])), ([], ["⭐"]))

if __name__ == "__main__": unittest.main()
