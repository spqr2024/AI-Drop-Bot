"""Отбор, написание, проверка. LLM подключается через ask (удобно мокать в тестах)."""
import re, html, hashlib, logging
import requests
from . import config as C
from .collect import normalize_url

log = logging.getLogger("pipeline")

# ---------- дедупликация ----------
def _tokens(t):
    return {w for w in re.findall(r"\w{3,}", t.lower())}

def is_duplicate(item, published):
    url = normalize_url(item["url"])
    ta = _tokens(item["title"])
    for p in published:
        if p["url"] == url or p.get("id") == item["id"] or url in (p.get("urls") or ()):      # urls: материалы, вошедшие в подборку
            return True
        tb = _tokens(p.get("title", ""))
        if ta and tb and len(ta & tb) / len(ta | tb) >= C.TITLE_DUP_JACCARD:
            return True
    return False

def dedupe(items, published):
    out, seen_t = [], []
    for it in items:
        if is_duplicate(it, published + seen_t):
            continue
        out.append(it); seen_t.append({"url": it["url"], "id": it["id"], "title": it["title"]})
    return out

# ---------- одна новость с разных сайтов ----------
DUP_PROMPT = """Ты редактор новостного канала. Определи, рассказывает ли НОВЫЙ МАТЕРИАЛ о том же событии, релизе или продукте,
о котором канал уже публиковал (даже если заголовок, сайт и формулировки другие).
Разные новости об одной компании — это НЕ дубль; дубль — тот же самый анонс, релиз, проект или история.
Верни JSON: {{"duplicate": true|false, "of": "заголовок совпавшей публикации или пусто"}}

УЖЕ ОПУБЛИКОВАНО:
{recent}

НОВЫЙ МАТЕРИАЛ:
{title} | {summary}"""

def same_story(cand, published, ask, last=25):
    """Название совпавшей публикации, если кандидат — та же новость, что уже была в канале (LLM). Иначе None."""
    recent = [p["title"] for p in published[-last:] if p.get("title")]
    if not recent: return None
    d = ask(DUP_PROMPT.format(recent="\n".join("- " + t for t in recent), title=cand["title"], summary=(cand.get("summary") or "")[:300]))
    if isinstance(d, dict) and d.get("duplicate") is True:
        return str(d.get("of") or "?")
    return None

# ---------- скоринг ----------
SCORE_PROMPT = """Ты редактор русскоязычного Telegram-канала AI Drop (ИИ, AI-инструменты, вайбкодинг, GitHub-проекты).
Аудитория — разработчики и энтузиасты, которые хотят сразу попробовать и применить.
Оцени каждого кандидата от 0 до 10 по одному вопросу: захочется ли читателю открыть, сохранить или переслать этот пост?

Высоко (8–10): бесплатный доступ, пробный период, новые лимиты и условия у популярных ИИ-сервисов (Claude, ChatGPT, Gemini, Cursor, Copilot и т.п.);
новая функция известного инструмента, которую можно попробовать сегодня; проект или инструмент, который решает понятную задачу и запускается за минуты;
крупный релиз модели с практическими последствиями для разработчика.
Средне (6–7): полезная, но нишевая библиотека; понятный гайд; исследование с практическим выводом.
Низко (0–5): узкие библиотеки и MCP-серверы для редких задач (отдельные редакторы, игры, экзотические форматы), научные статьи без применения,
мнения, слухи, раунды инвестиций, кадровые новости, кликбейт, реклама, мелкие патчи, всё, что нельзя объяснить в двух предложениях.
Для репозиториев GitHub смотри на звёзды (pts): мало звёзд и нишевая тема — не выше 6.
Бизнес-интеграции и корпоративные платформы (CRM, маркетинг, HR, отчётность) без применения для разработчиков и энтузиастов ИИ — не выше 5.
Материал, который предлагает обход правил сервиса (мультиаккаунты, взлом лимитов, пиратские ключи), — 0.
Категории: ai_news, vibe_coding, ai_tools, github.
Верни JSON: {{"items":[{{"id":"...","score":0-10,"category":"..."}}]}}

Кандидаты:
{lines}"""

def score(items, ask):
    if not items: return []
    lines = "\n".join(f'{i["id"]} | {i["source"]} | {i["title"]} | {i["summary"][:160]} | pts:{i["points"]}' for i in items)
    data = ask(SCORE_PROMPT.format(lines=lines))
    by = {i["id"]: i for i in items}
    out = []
    for r in data.get("items", []):
        it = by.get(r.get("id"))
        try: s = float(r.get("score", 0))
        except (TypeError, ValueError): continue
        if it and r.get("category") in C.CATEGORIES:
            out.append({**it, "score": s, "category": r["category"]})
    return sorted(out, key=lambda x: -x["score"])

# ---------- пост по теме (/new_post) ----------
TOPIC_QUERIES_PROMPT = """Тема поста для Telegram-канала об ИИ: «{topic}».
Дай 3 коротких поисковых запроса на английском (1–3 слова каждый), чтобы найти новости, статьи и GitHub-проекты по этой теме:
1) главные ключевые слова; 2) близкие названия или синонимы; 3) вариант с «awesome» или «list», если тема про подборку или набор инструментов.
Не используй слова best, top, лучшие, how, guide: поиск ищет по названиям и описаниям, и они только добавляют шум.
Верни JSON: {{"queries": ["...", "...", "..."]}}"""

TOPIC_RANK_PROMPT = """Ты редактор русскоязычного Telegram-канала AI Drop. Владелец просит пост на тему: «{topic}».
Для каждого кандидата поставь relevance от 0 до 10: насколько материал именно про эту тему и годится для поста (0 — не по теме).
Укажи категорию: ai_news, vibe_coding, ai_tools, github.
Верни JSON: {{"items":[{{"id":"...","relevance":0-10,"category":"..."}}]}}

Кандидаты:
{lines}"""

def topic_queries(topic, ask):
    """Поисковые запросы на английском по теме владельца (она может быть по-русски)."""
    d = ask(TOPIC_QUERIES_PROMPT.format(topic=topic))
    qs = [q.strip() for q in (d.get("queries") if isinstance(d, dict) else None) or [] if isinstance(q, str) and 2 <= len(q.strip()) <= 40]
    if not qs and re.fullmatch(r"[\x20-\x7e]+", topic): qs = [topic[:40]]      # без перевода годится только латиница
    return qs[:3]

def rank_by_topic(topic, items, ask, stats=None):
    """Оценка релевантности теме; возвращает кандидатов с relevance >= MIN_TOPIC_RELEVANCE, лучшие первыми (score = relevance)."""
    if not items: return []
    lines = "\n".join(f'{i["id"]} | {i["source"]} | {i["title"]} | {i["summary"][:160]} | pts:{i["points"]}' for i in items)
    data = ask(TOPIC_RANK_PROMPT.format(topic=topic, lines=lines))
    by, out = {i["id"]: i for i in items}, []
    if stats is not None: stats.update(rated=0, best=0.0, best_title="")
    for r in data.get("items", []) if isinstance(data, dict) else []:
        it = by.get(r.get("id"))
        try: rel = float(r.get("relevance", 0))
        except (TypeError, ValueError): continue
        if it and stats is not None:
            stats["rated"] += 1
            if rel > stats["best"]: stats["best"], stats["best_title"] = rel, it["title"][:60]
        if it and r.get("category") in C.CATEGORIES and rel >= C.MIN_TOPIC_RELEVANCE:
            out.append({**it, "score": rel, "category": r["category"]})
    return sorted(out, key=lambda x: (-x["score"], -(x.get("points") or 0)))

# ---------- написание ----------
FIELDS = ("headline", "body")

STYLES = {
    "молния": "Короткая новость в 2–3 предложения: сразу суть и самый яркий факт. Без списков и подзаголовков.",
    "инструкция": ("Что это и что даёт читателю (1–2 предложения), затем строка «**Как запустить:**» и 2–4 шага. "
                   "Каждый шаг пиши с новой строки и начинай с «> », например «> 1. Открываем настройки» (в Telegram это станет цитатой). "
                   "В конце одна строка про лимиты и условия (срок, нужна ли карта, платформы), если они есть в источнике. "
                   "Если шагов запуска в источнике нет, вместо блока дай 2–3 пункта «• » о том, что получает читатель."),
    "список": "Крючок и ровно 3 коротких пункта, каждый с новой строки и начинается с «• ». В пункте один конкретный факт или возможность. В конце одна фраза-вывод.",
    "вопрос": "Начни с вопроса или боли читателя («Надоело ...?»), затем покажи, как новость это решает. Финал — одна ёмкая фраза.",
    "до-после": "Контраст «раньше → теперь» в 2–3 строках, затем один вывод в конце.",
    "разбор": "Мини-разбор в 2 коротких абзаца: что случилось и что это меняет на практике. Без шаблонных подзаголовков.",
    "цифра": "Начни с самой яркой цифры или факта из источника, затем объясни, что за ним стоит и почему это важно.",
}
CATEGORY_STYLES = {
    "github": ["инструкция", "список", "молния", "вопрос", "цифра"],
    "ai_tools": ["инструкция", "список", "вопрос", "разбор", "цифра"],
    "ai_news": ["молния", "разбор", "до-после", "цифра", "вопрос"],
    "vibe_coding": ["инструкция", "вопрос", "список", "разбор", "молния"],
}
LINK_LABELS = ("Первоисточник", "Читать оригинал", "Подробности по ссылке", "Источник")
LINK_LABELS_EN = ("Original source", "Read the original", "More at the link", "Source")

STYLES_EN = {
    "молния": "A short news item in 2–3 sentences: the point and the most striking fact right away. No lists or subheadings.",
    "инструкция": ("What it is and what it gives the reader (1–2 sentences), then a line “**How to start:**” and 2–4 steps. "
                   "Put every step on its own line starting with “> ”, for example “> 1. Open the settings” (Telegram shows it as a quote). "
                   "Finish with one line about limits and conditions (period, whether a card is needed, platforms) if the source has them. "
                   "If the source has no steps, give 2–3 bullets starting with “• ” about what the reader gets instead of the block."),
    "список": "A hook and exactly 3 short bullets, each on its own line starting with “• ”. One concrete fact or capability per bullet. End with one takeaway sentence.",
    "вопрос": "Start with a question or a reader's pain (“Tired of ...?”), then show how the news solves it. End with one punchy sentence.",
    "до-после": "A “before → now” contrast in 2–3 lines, then one takeaway at the end.",
    "разбор": "A mini-breakdown in 2 short paragraphs: what happened and what it changes in practice. No template subheadings.",
    "цифра": "Start with the most striking number or fact from the source, then explain what is behind it and why it matters.",
}

def styles(lang="ru"):
    return STYLES_EN if lang == "en" else STYLES

def pick_style(item, published):
    """Формат поста: из подходящих категории, не повторяя три последних использованных."""
    allowed = CATEGORY_STYLES.get(item.get("category"), list(STYLES))
    recent = [p.get("style") for p in published[-3:] if p.get("style")]
    pool = [x for x in allowed if x not in recent] or allowed
    try: n = int(item["id"], 16)
    except (KeyError, ValueError, TypeError): n = len(item.get("title", ""))
    return pool[n % len(pool)]

WRITE_PROMPT = """Ты автор Telegram-канала AI Drop: живой, прямой тон, как будто рассказываешь коллеге-разработчику; обращайся на «ты». Напиши оригинальный пост на русском строго по ТЕКСТУ ИСТОЧНИКА.

ФОРМАТ ПОСТА — «{style}»: {style_desc}

Как думать: найди в источнике ОДНУ главную выгоду для читателя — что он сможет сделать, получить или перестать делать (поле angle). Остальное отбрось: не пересказывай README или пресс-релиз целиком.

Заголовок (до 70 символов) решает, откроют ли пост. Он обещает выгоду или результат и понятен без контекста. Шаблоны: «[Инструмент] делает [что-то] за тебя», «[Что] бесплатно: как подключить», «[Проблема] — и как её убрать».
Не описание технологии и не название раздела. Без точки в конце, не копия заголовка источника.
Плохо: «Калиброванный поиск в трендах для AI-агентов». Хорошо: «Агент сам смотрит Google Trends без ошибок 429» (только когда это есть в источнике).
Плохо: «Foo автоматизирует рабочие процессы и интегрируется с сервисами». Хорошо: «Foo собирает отчёт из Slack и Jira, пока ты пьёшь кофе». Это примеры формы, факты из них не переноси.
В заголовке нельзя: «и др.», «и т.д.» (назови 1–2 примера), «без усилий», «нового уровня», «простыми словами», а также «X автоматизирует/позволяет/предлагает …» — вместо этого напиши, что получит читатель.

Факты:
- Только то, что есть в источнике. Не добавляй числа, даты, названия, которых там нет. Названия продуктов, компаний и моделей пиши точно, как в источнике.
- Бесплатный доступ, пробный период, лимиты и цены упоминай только если они прямо названы в источнике; тогда укажи условия и срок. Не советуй обходить правила сервиса.
- Если в источнике есть и бесплатный, и платный план, назови оба и скажи, что именно бесплатно. Не пиши «бесплатно» рядом с ценой без пояснения.
- Маркетинговые «первый», «лучший», «революционный» не повторяй как факт; если это важно — пиши «по словам авторов».
- Не копируй предложения источника. Если материала мало для содержательного поста, верни {{"skip": true, "reason": "..."}}.

Структура и стиль:
- Первая фраза тела — крючок: проблема читателя, неожиданный факт или конкретная выгода. НЕ начинай с определения вида «X — это …».
- Дальше простым языком: что это даёт и как этим воспользоваться. Если в источнике есть условия или ограничения (срок, лимиты, платформы, нужна ли карта), добавь одну строку.
- Названия продуктов и команды запуска пиши точно, как в источнике; команду давай только если она есть в источнике. Имена файлов и адреса сайтов не пиши (ссылка добавится автоматически).
- Аббревиатуры и узкие термины (VLA, MoE, RAG и т.п.) либо расшифруй в нескольких простых словах, опираясь на источник, либо замени понятным описанием.
- Проверь грамматику: склонения, предлоги, числительные («на 60% меньше», «в два раза быстрее», «в десятки раз быстрее»).
- Не заканчивай пост общей фразой без фактов («если стандарты есть — примут, если нет — разработают»). Не пиши «крупные игроки», «ряд компаний»: называй тех, кто назван в источнике. Глаголы-обращения пиши правильно («меняй», а не «сменяй»).
- Не перечисляй больше трёх вещей подряд — выбери самые интересные. Короткие предложения, активные глаголы, конкретика вместо общих слов.
- Запрещены штампы: «в мире, где», «революция», «меняет правила игры», «стоит отметить», «данный», «осуществляет», «является», «открывает новые возможности».
- Эмодзи обязательны: 1–3 в теле, каждый к месту и по смыслу фразы (не подряд, один и тот же дважды не повторяй, вместо слов не ставь, в заголовке не нужны: значок категории ставится сам). Первый поставь в первой строке. Пост без эмодзи будет отклонён. Не больше одного восклицательного знака. Выдели **жирным** 1–3 ключевые фразы.
- Тело: до 700 символов, абзацы разделяй пустой строкой, не больше 4 блоков.
- Строки с «> » используй ТОЛЬКО в формате «инструкция» и только для шагов запуска. Не оформляй цитатой факты, условия тарифа и цитаты из источника. Не начинай строки с подписей вида «Интеграция:», «Что делает:».

Верни JSON: {{"angle": "главная выгода одним предложением", "headline": "...", "body": "...", "card_text": "...", "image_prompt": "..."}}
card_text — 2–5 слов для обложки (имя продукта или яркая мысль), НЕ повторяет заголовок.
image_prompt — описание иллюстрации на английском (2 предложения): конкретная визуальная метафора по сути поста. Без текста и надписей, без логотипов, брендов и реальных людей.

Заголовок источника: {title}
ТЕКСТ ИСТОЧНИКА:
{text}"""

WRITE_PROMPT_EN = """You are the author of the Telegram channel AI Drop: lively, direct tone, as if telling a fellow developer; address the reader as "you". Write an original post in English strictly based on the SOURCE TEXT.

POST FORMAT — "{style}": {style_desc}

How to think: find ONE main benefit for the reader in the source — what they will be able to do, get or stop doing (the angle field). Drop the rest: do not retell the README or the press release.

The headline (up to 70 characters) decides whether the post gets opened. It promises a benefit or a result and is clear without context. Templates: "[Tool] does [something] for you", "[Thing] for free: how to connect", "[Problem] — and how to get rid of it".
Not a description of the technology and not a section title. No trailing period, not a copy of the source headline. Sentence case, not Title Case.
Bad: "Calibrated search in trends for AI agents". Good: "Your agent reads Google Trends without 429 errors" (only when the source says so).
Bad: "Foo automates workflows and integrates with services". Good: "Foo builds a report from Slack and Jira while you drink coffee". These are examples of form; do not carry facts over from them.
Never in a headline: "and more", "etc.", "effortless", "next level", "in simple words", or "X automates/allows/offers/provides ..." — write what the reader gets instead.

Facts:
- Only what is in the source. Do not add numbers, dates or names that are not there. Write product, company and model names exactly as in the source.
- Mention free access, trial periods, limits and prices only if the source states them directly; then give the conditions and the period. Never advise bypassing a service's rules.
- If the source has both a free and a paid plan, name both and say exactly what is free. Do not write "free" next to a price without explanation.
- Do not repeat marketing "first", "best", "revolutionary" as fact; if it matters, write "according to the authors".
- Do not copy sentences from the source. If there is too little material for a substantive post, return {{"skip": true, "reason": "..."}}.

Structure and style:
- The first sentence of the body is a hook: the reader's problem, a surprising fact or a concrete benefit. Do NOT start with a definition like "X is ...".
- Then in plain language: what it gives and how to use it. If the source has conditions or limits (period, limits, platforms, whether a card is needed), add one line.
- Write product names and launch commands exactly as in the source; give a command only if the source has it. Do not write file names or website addresses (the link is added automatically).
- Abbreviations and narrow terms (VLA, MoE, RAG, etc.): either explain in a few simple words based on the source or replace with a plain description.
- Do not list more than three things in a row — pick the most interesting. Short sentences, active verbs, specifics instead of general words.
- Do not end the post with a generic sentence without facts. Do not write "major players" or "a number of companies": name the ones the source names.
- Banned clichés: "in a world where", "revolution", "revolutionary", "game-changer", "it is worth noting", "unlock", "seamless", "delve", "dive into", "opens up new possibilities".
- Emoji are required: 1–3 in the body, each fitting the meaning of its phrase (not in a row, never the same one twice, not replacing words, none in the headline: the category icon is added automatically). Put the first one in the first line. A post without emoji will be rejected. At most one exclamation mark. Highlight 1–3 key phrases in **bold**.
- Body: up to 700 characters, separate paragraphs with a blank line, at most 4 blocks.
- Lines starting with "> " ONLY in the "инструкция" (instruction) format and only for launch steps. Do not turn facts, plan conditions or quotes from the source into quotes. Do not start lines with labels like "Integration:" or "What it does:".

Return JSON: {{"angle": "the main benefit in one sentence", "headline": "...", "body": "...", "card_text": "...", "image_prompt": "..."}}
card_text — 2–5 words for the cover (a product name or a bright thought), does NOT repeat the headline.
image_prompt — an illustration description in English (2 sentences): a concrete visual metaphor for the point of the post. No text or lettering, no logos, brands or real people.

Source headline: {title}
SOURCE TEXT:
{text}"""

def write(item, text, ask, published=(), style=None, lang="ru"):
    style = style or pick_style(item, list(published))
    prompt = WRITE_PROMPT_EN if lang == "en" else WRITE_PROMPT
    d = ask(prompt.format(style=style, style_desc=styles(lang)[style], title=item["title"], text=text))
    if d.get("skip"):
        return None
    for k in FIELDS:
        if not isinstance(d.get(k), str) or not d[k].strip():
            return None
    out = {"headline": d["headline"].strip().rstrip("."), "body": d["body"].strip(), "style": style, "lang": lang}
    ip = d.get("image_prompt")
    if isinstance(ip, str) and 10 <= len(ip) <= 400:
        out["image_prompt"] = ip.strip()
    ct = d.get("card_text")        # короткая фраза для обложки: берём, только если в ней нет ничего «не из источника»
    if isinstance(ct, str) and 3 <= len(ct.strip()) <= 44:
        src = f"{item['title']}\n{text}"
        if not check_numbers(ct, src) and not check_names(ct, src, lang):
            out["card_text"] = ct.strip().rstrip(".")
    return out

# ---------- подборка из нескольких источников ----------
_DIGEST_WORDS = re.compile(r"(подборк|\bтоп\b|\bтоп-?\d|лучш|рейтинг|\bсписок\b|\bbest\b|\btop\b|awesome|round-?up|digest|\blist of\b|\d+\s+(?:best|top)\b)", re.I)

def wants_digest(topic):
    """«лучшие MCP-серверы», «топ-5 плагинов», «подборка …» -> подборка из нескольких источников, а не пост про один материал."""
    return bool(_DIGEST_WORDS.search(topic or ""))

DIGEST_PROMPT = """Ты автор Telegram-канала AI Drop: умный, живой, чуть ироничный тон, как будто рассказываешь коллеге-разработчику. Составь ПОДБОРКУ по теме «{topic}» строго по МАТЕРИАЛАМ ниже. Пиши по-русски, даже если тема и материалы на английском (названия инструментов и проектов оставляй как в материале).

Как работать:
- Выбери от {min} до {max} самых полезных материалов, которые действительно по теме. Лучше меньше, чем притягивать лишнее. Каждый пункт ссылается на материал по его номеру n.
- name — название инструмента, проекта или статьи ТОЧНО как в материале (до 28 символов). fact — одна короткая фраза (до 110 символов): что это и чем полезно разработчику. Только факты из текста материала: никаких выдуманных чисел, возможностей и названий.
- Маркетинговые «первый», «лучший», «революционный» не повторяй. Не сравнивай пункты друг с другом, если этого нет в материалах.
- intro — одна живая фраза-крючок про боль читателя (до 120 символов); не начинай с определения и не используй штампы («в мире, где», «революция», «меняет правила игры»). Эмодзи обязательны: один в intro по смыслу; в начале fact эмодзи допустимы, только если точно подходят к пункту (все разные, не в каждом пункте обязательно), всего не больше 5. Не больше одного восклицательного знака.
- headline до 70 символов, цепляющий, честный, без точки в конце. Если в нём есть число, оно равно числу пунктов.
- Аббревиатуры расшифруй в паре слов или замени понятным описанием.
- card_text — 2–5 слов для обложки (не повторяет заголовок). image_prompt — описание иллюстрации на английском (2 предложения): визуальная метафора по теме, без текста, логотипов, брендов и реальных людей.
Если по материалам нельзя собрать хотя бы {min} пункта по теме, верни {{"skip": true, "reason": "..."}}.
Верни JSON: {{"headline": "...", "intro": "...", "items": [{{"n": 1, "name": "...", "fact": "..."}}], "card_text": "...", "image_prompt": "..."}}

ТЕМА: {topic}

МАТЕРИАЛЫ:
{materials}"""

DIGEST_PROMPT_EN = """You write the Telegram channel AI Drop: smart, lively, a little ironic, like telling a fellow developer. Compose a ROUNDUP on the topic “{topic}” strictly from the MATERIALS below. Write in English, even if the topic or the materials are in another language (keep tool and project names as in the material).

How to work:
- Pick {min} to {max} of the most useful materials that are really on topic. Fewer is better than padding. Each item refers to a material by its number n.
- name is the name of the tool, project or article EXACTLY as in the material (up to 28 characters). fact is one short phrase (up to 110 characters): what it is and why it helps a developer. Only facts from the material text: no invented numbers, features or names.
- Do not repeat marketing “first”, “best”, “revolutionary”. Do not compare items with each other unless the materials do.
- intro is one lively hook about the reader's pain (up to 120 characters); do not start with a definition or use clichés (“in a world where”, “revolution”, “game changer”). Emoji are required: one in the intro that fits the meaning; at the start of a fact an emoji is allowed only if it truly fits that item (all different, not needed in every item), at most 5 in total. At most one exclamation mark.
- headline is up to 70 characters, catchy but honest, no trailing period. If it has a number, it equals the number of items.
- Spell out abbreviations in a few words or replace them with a plain description.
- card_text is 2–5 words for the cover (not a repeat of the headline). image_prompt is an illustration description in English (2 sentences): a visual metaphor for the topic, no text, logos, brands or real people.
If the materials cannot give at least {min} items on topic, return {{"skip": true, "reason": "..."}}.
Return JSON: {{"headline": "...", "intro": "...", "items": [{{"n": 1, "name": "...", "fact": "..."}}], "card_text": "...", "image_prompt": "..."}}

TOPIC: {topic}

MATERIALS:
{materials}"""

def write_digest(topic, cands, texts, ask, lang="ru"):
    """Подборка по материалам: (fields, использованные материалы) или None. Адреса берём из материалов по номеру n, сочинить их нельзя."""
    materials = "\n\n".join(f"[{i}] {c['title']} ({c['source']})\n{t}" for i, (c, t) in enumerate(zip(cands, texts), 1))
    d = ask((DIGEST_PROMPT_EN if lang == "en" else DIGEST_PROMPT).format(topic=topic, min=C.DIGEST_MIN_ITEMS, max=C.DIGEST_MAX_ITEMS, materials=materials))
    if not isinstance(d, dict) or d.get("skip"): return None
    head, intro, items = d.get("headline"), d.get("intro"), d.get("items")
    if not (isinstance(head, str) and head.strip() and isinstance(intro, str) and intro.strip() and isinstance(items, list)): return None
    used, lines, seen = [], [], set()
    for it in items:
        if not isinstance(it, dict): continue
        try: n = int(it.get("n"))
        except (TypeError, ValueError): continue
        name, fact = it.get("name"), it.get("fact")
        if n in seen or not 1 <= n <= len(cands) or not all(isinstance(x, str) and x.strip() for x in (name, fact)): continue
        seen.add(n); used.append(cands[n - 1])
        lines.append(f"• [**{re.sub(r'[][()*]', '', name).strip()}**]({cands[n - 1]['url']}) — {fact.strip().rstrip('.')}")
    if len(used) < C.DIGEST_MIN_ITEMS: return None
    used, lines = used[:C.DIGEST_MAX_ITEMS], lines[:C.DIGEST_MAX_ITEMS]
    out = {"headline": head.strip().rstrip("."), "body": intro.strip() + "\n\n" + "\n".join(lines), "style": "подборка", "lang": lang, "format": "digest"}
    ip = d.get("image_prompt")
    if isinstance(ip, str) and 10 <= len(ip) <= 400: out["image_prompt"] = ip.strip()
    ct = d.get("card_text")
    src = "\n".join(f"{c['title']}\n{t}" for c, t in zip(cands, texts))
    if isinstance(ct, str) and 3 <= len(ct.strip()) <= 44 and not check_numbers(ct, src) and not check_names(ct, src, lang):
        out["card_text"] = ct.strip().rstrip(".")
    return out, used

def digest_item(topic, used, lang="ru"):
    """«Материал» для подборки в формате обычного кандидата: так с ним работают редактор, перевод, история и проверки."""
    cats = [c["category"] for c in used]
    return {"id": hashlib.sha1("|".join(sorted(c["id"] for c in used)).encode()).hexdigest()[:12],
            "url": used[0]["url"], "urls": [c["url"] for c in used],
            "title": ("Digest: " if lang == "en" else "Подборка: ") + topic, "category": max(sorted(set(cats)), key=cats.count),
            "source": "Digest" if lang == "en" else "Подборка", "kind": "digest", "points": 0}

# ---------- «линтер» текста: ловит простыни и слабые места ----------
# Telegram превращает «itch.io», «setup.md» в ссылки, поэтому такие слова в тексте оборачиваем в <code>.
_DOMAIN = re.compile(r"\b[\w-]+\.(?:md|io|ai|py|js|ts|json|txt|yml|yaml|sh|toml|dev|app|com|org|net|co|xyz)\b", re.I)
# «Лишними» в тексте считаем только имена файлов; названия сервисов вроде Z.ai писать можно.
_FILE = re.compile(r"\b[\w-]+\.(?:md|py|js|ts|json|txt|yml|yaml|sh|toml)\b", re.I)
_TECH = {"node.js", "next.js", "vue.js", "react.js", "three.js", "nuxt.js", "express.js", "d3.js", "chart.js", "p5.js", "nest.js", "deno.js"}
_HEAD_BAD = re.compile(r"(\bи др\.?\s*$|\bи т\.?\s?[дп]\.?\s*$|без усили|нового уровня|на новый уровень|простыми словами|\s(?:автоматизирует|позволяет|предлагает|предоставляет)\s)", re.I)
_SUPERLATIVES = re.compile(r"(первый в мире|первый открыт|первая открыт|самый лучш|лучший в мире|революцион|уникальн|невероятн)", re.I)

_SUPERLATIVES_EN = re.compile(r"(world'?s first|first ever|the best|best[- ]in[- ]class|revolutionar|game[- ]chang|ground[- ]?breaking|unique|incredible|unprecedented|mind[- ]blowing)", re.I)
_HEAD_BAD_EN = re.compile(r"(\band more\s*$|\betc\.?\s*$|effortless|next[- ]level|in simple words|\s(?:automates|allows|offers|provides|enables)\s)", re.I)

LINT_MSG = {
    "ru": {"long": "тело слишком длинное ({n} символов, нужно до {max})", "blocks": "больше четырёх блоков", "para": "слишком длинный абзац",
           "sent": "слишком длинное предложение или перечисление", "files": "в тексте адреса сайтов или имена файлов",
           "superl": "маркетинговые превосходные степени",
           "head": "в заголовке штамп, обрыв («и др.») или «X автоматизирует/позволяет…» вместо выгоды для читателя",
           "list": "формат «список»: нужно ровно 3 пункта, каждый с новой строки и с «• »",
           "steps": "формат «инструкция»: нужны шаги «> 1. …» или хотя бы 2 пункта «• »",
           "quote": "строки «> » допустимы только в формате «инструкция»",
           "d_items": "в подборке нужно от {min} пунктов вида «• [название](ссылка) — факт»", "d_line": "слишком длинный пункт (до {max} символов)",
           "d_link": "у каждого пункта должна быть ссылка [название](адрес)", "d_len": "подборка длиннее {max} символов ({n}): сократи или убери самые слабые пункты",
           "d_num": "число в заголовке не совпадает с числом пунктов",
           "lang": "текст должен быть на русском языке (названия инструментов оставь как есть)",
           "emo0": "нет эмодзи в теле: добавь 1–2 по смыслу, к месту и не подряд", "emoN": "слишком много эмодзи ({n}): оставь не больше {max}",
           "emoDup": "один и тот же эмодзи повторяется: используй разные или оставь один", "emoHead": "эмодзи в заголовке не нужны: значок категории ставится сам"},
    "en": {"long": "the body is too long ({n} characters, it must be at most {max})", "blocks": "more than four blocks", "para": "a paragraph is too long",
           "sent": "a sentence or a list is too long", "files": "the text contains website addresses or file names",
           "superl": "marketing superlatives",
           "head": "the headline has a cliché, a cut-off (“and more”) or “X automates/allows…” instead of a benefit for the reader",
           "list": "format “list”: exactly 3 bullets are needed, each on its own line starting with “• ”",
           "steps": "format “instruction”: steps “> 1. …” or at least 2 bullets “• ” are needed",
           "quote": "lines starting with “> ” are allowed only in the “instruction” format",
           "d_items": "a roundup needs at least {min} items like “• [name](link) — fact”", "d_line": "an item is too long (at most {max} characters)",
           "d_link": "every item needs a link [name](address)", "d_len": "the roundup is longer than {max} characters ({n}): shorten it or drop the weakest items",
           "d_num": "the number in the headline does not match the number of items",
           "lang": "the text must be in English (keep tool names as they are)",
           "emo0": "no emoji in the body: add 1–2 that fit the meaning, not in a row", "emoN": "too many emoji ({n}): keep at most {max}",
           "emoDup": "the same emoji is repeated: use different ones or keep one", "emoHead": "no emoji in the headline: the category icon is added automatically"},
}

# Эмодзи: символы из блоков Unicode «Emoticons/Pictographs/Symbols»; стрелки и «•» сюда не входят (они нужны в форматах «до-после» и списках)
_E = r"[\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u231A\u231B\u23E9-\u23FA]"
_EMOJI_RE = re.compile(_E + r"\uFE0F?(?:\u200d" + _E + r"\uFE0F?)*")
_NO_EMOJI = re.compile(r"(без|убери\w*|удали\w*|не нужн\w*|не надо|no|remove|without|drop|delete)\s+(?:все\s+|всех\s+|эти\s+|the\s+|all\s+|these\s+)?(эмодзи|смайл\w*|emoji|emoticon\w*)", re.I)

def emojis(text):
    """Список эмодзи в тексте (без селектора формы U+FE0F, чтобы ❤ и ❤️ считались одним)."""
    return [m.group(0).replace("\uFE0F", "") for m in _EMOJI_RE.finditer(text or "")]

def _lint_lang(fields, M):
    """Текст на языке поста: нейросеть иногда отвечает на языке источника. Лучше заметить это здесь (автоправка исправит), чем отклонить пост позже."""
    ratio = cyrillic_ratio(plain(fields))
    return [M["lang"]] if (ratio > 0.2 if fields.get("lang") == "en" else ratio < 0.6) else []

def _lint_emoji(fields, M, limit):
    found, problems = emojis(fields["body"]), []
    if not found: problems.append(M["emo0"])
    elif len(found) > limit: problems.append(M["emoN"].format(n=len(found), max=limit))
    elif len(set(found)) < len(found): problems.append(M["emoDup"])
    if emojis(fields["headline"]): problems.append(M["emoHead"])
    return problems

def _put_emoji(body, emoji):
    """Эмодзи в конец первого абзаца (после текста, перед пустой строкой)."""
    first, sep, rest = body.partition("\n\n")
    return f"{first.rstrip()} {emoji}{sep}{rest}"

def ensure_emoji(fields, category):
    """Запасной путь: если нейросеть не поставила ни одного эмодзи, добавляем нейтральный по категории. Работает редко, обычно эмодзи ставит сама нейросеть."""
    if emojis(fields["body"]): return fields
    return {**fields, "body": _put_emoji(fields["body"], C.FALLBACK_EMOJI.get(category, "💡"))}

def keep_emoji(old_body, new_body, instruction=""):
    """После «Переписать» и «Перевести» эмодзи не пропадают (если владелец сам не попросил их убрать): возвращаем первый из прежнего текста."""
    old = emojis(old_body)
    if not old or emojis(new_body) or _NO_EMOJI.search(instruction or ""): return new_body
    return _put_emoji(new_body, old[0])

def _lint_digest(fields, M, sup, headbad):
    body = fields["body"]; shown = _strip_links(body).replace("**", "")
    bullets = [l.strip() for l in body.split("\n") if l.strip().startswith("•")]
    problems = []
    if len(bullets) < C.DIGEST_MIN_ITEMS: problems.append(M["d_items"].format(min=C.DIGEST_MIN_ITEMS))
    if any(len(_strip_links(b).replace("**", "")) > C.DIGEST_LINE_MAX for b in bullets): problems.append(M["d_line"].format(max=C.DIGEST_LINE_MAX))
    if sum(1 for b in bullets if _LINK.search(b)) < len(bullets): problems.append(M["d_link"])
    if len(shown) > C.DIGEST_BODY_MAX: problems.append(M["d_len"].format(n=len(shown), max=C.DIGEST_BODY_MAX))
    if sup.search(shown + " " + fields["headline"]): problems.append(M["superl"])
    if headbad.search(fields["headline"]): problems.append(M["head"])
    if (m := re.search(r"\d+", fields["headline"])) and bullets and int(m.group()) != len(bullets): problems.append(M["d_num"])
    return problems + _lint_lang(fields, M) + _lint_emoji(fields, M, C.DIGEST_EMOJI_MAX)

def lint(fields):
    """Список проблем текста (пустой — всё хорошо). Язык берётся из fields["lang"] (по умолчанию русский)."""
    lang = fields.get("lang", "ru"); M = LINT_MSG["en" if lang == "en" else "ru"]
    sup, headbad = (_SUPERLATIVES_EN, _HEAD_BAD_EN) if lang == "en" else (_SUPERLATIVES, _HEAD_BAD)
    if fields.get("format") == "digest": return _lint_digest(fields, M, sup, headbad)
    body = fields["body"].replace("**", "")
    problems = []
    if len(body) > C.BODY_MAX + 60: problems.append(M["long"].format(n=len(body), max=C.BODY_MAX))
    paras = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
    if len(paras) > 5: problems.append(M["blocks"])
    if any(len(p) > 420 for p in paras): problems.append(M["para"])
    for sent in re.split(r"(?<=[.!?])\s+", body):
        if len(sent) > 220 or sent.count(",") > 6:
            problems.append(M["sent"]); break
    if any(m.group(0).lower() not in _TECH for m in _FILE.finditer(body)):
        problems.append(M["files"])
    if sup.search(body + " " + fields["headline"]): problems.append(M["superl"])
    if headbad.search(fields["headline"]): problems.append(M["head"])
    lines = [l.strip() for l in fields["body"].split("\n")]
    bullets, steps = sum(l.startswith(("•", "- ", "– ")) for l in lines), sum(l.startswith(">") for l in lines)
    style = fields.get("style")
    if style == "список" and bullets < 3: problems.append(M["list"])
    if style == "инструкция" and steps < 2 and bullets < 2: problems.append(M["steps"])
    if style != "инструкция" and steps: problems.append(M["quote"])
    return problems + _lint_lang(fields, M) + _lint_emoji(fields, M, C.EMOJI_MAX)

def tighten(fields, problems, text, ask):
    """Один автоматический проход: просим сократить и убрать найденные проблемы. Возвращает новые поля или None."""
    if fields.get("format") == "digest":
        en = fields.get("lang") == "en"
        instr = (("Rewrite the roundup to remove these problems: " + "; ".join(problems) + f". Keep the format “• [name](link) — fact”, keep every link address unchanged, "
                  f"drop the weakest items if needed (at least {C.DIGEST_MIN_ITEMS} must remain) and make the number in the headline match the items. Keep or add at least one emoji. All text in English except tool names.") if en else
                 ("Перепиши подборку так, чтобы убрать проблемы: " + "; ".join(problems) + f". Формат «• [название](ссылка) — факт» и адреса ссылок сохрани, "
                  f"при необходимости убери самые слабые пункты (останется не меньше {C.DIGEST_MIN_ITEMS}), число в заголовке приведи в соответствие с пунктами. Эмодзи (хотя бы один) сохрани или добавь. Весь текст по-русски, кроме названий инструментов."))
        new = rewrite(fields, instr, text, ask)
        return {**fields, **new} if new else None
    if fields.get("lang") == "en":
        instr = ("Rewrite the post to remove these problems: " + "; ".join(problems) +
                 f". Keep one main idea and at most 4 short blocks (up to {C.BODY_MAX} characters). Pick the most interesting, "
                 "remove long lists, file names and marketing superlatives. Keep the format, the tone and a benefit-led headline. Keep or add 1–3 fitting emoji.")
    else:
        instr = ("Перепиши пост так, чтобы убрать проблемы: " + "; ".join(problems) +
                 f". Оставь одну главную мысль и не больше 4 коротких блоков (до {C.BODY_MAX} символов). Выбери самое интересное, "
                 "убери длинные перечисления, имена файлов, маркетинговые превосходные степени. Формат, тон и заголовок-выгоду сохрани. Эмодзи (1–3 по смыслу) оставь или добавь.")
    new = rewrite(fields, instr, text, ask)
    return {**fields, **new} if new else None

_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")

def link_urls(body):
    """Адреса ссылок вида [название](https://…) в тексте (подборки)."""
    return [m.group(2) for m in _LINK.finditer(body or "")]

def _strip_links(t):
    return _LINK.sub(r"\1", t)

def _quotes(t):
    """Подряд идущие строки «> ...» (после экранирования «&gt; ...») -> один <blockquote>."""
    out, buf = [], []
    for line in t.split("\n"):
        if line.startswith("&gt;"):
            buf.append(line[4:].lstrip())
            continue
        if buf:
            out.append("<blockquote>" + "\n".join(buf) + "</blockquote>"); buf = []
        out.append(line)
    if buf: out.append("<blockquote>" + "\n".join(buf) + "</blockquote>")
    return "\n".join(out)

def _code_domain(m):
    w = m.group(0)
    return w if w.lower() in _TECH else f"<code>{w}</code>"

def _fmt(text, quotes=True):
    """Экранируем HTML, затем строки «> » -> цитата (только если quotes), **жирный** -> <b>жирный</b>, адреса -> <code>."""
    links = []
    def stash(m): links.append((m.group(1), m.group(2))); return f"\x00{len(links) - 1}\x00"      # ссылки прячем: адрес внутри href не трогаем
    t = html.escape(_LINK.sub(stash, text.strip()))
    t = _quotes(t) if quotes else re.sub(r"(?m)^&gt;\s?", "", t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t, flags=re.S)
    t = _DOMAIN.sub(_code_domain, t).replace("**", "")
    def back(m):
        label, url = links[int(m.group(1))]
        lab = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(label)).replace("**", "")
        return f'<a href="{html.escape(url, quote=True)}">{lab}</a>'
    return re.sub(r"\x00(\d+)\x00", back, t)

def body_html(fields):
    """HTML тела поста: готовый (если владелец правил текст вручную, поле body_html) или из разметки модели."""
    if fields.get("body_html"): return fields["body_html"]
    return _fmt(fields["body"], quotes=fields.get("style") == "инструкция")

def render(fields, item):
    e = html.escape
    en = fields.get("lang") == "en"
    emoji, tag = (C.CATEGORIES_EN if en else C.CATEGORIES)[item["category"]]
    try: n = int(item["id"], 16)
    except (KeyError, ValueError, TypeError): n = 0
    labels = LINK_LABELS_EN if en else LINK_LABELS
    label = labels[n % len(labels)]
    if item.get("kind") == "digest":            # подборка: ссылка у каждого пункта, общего «первоисточника» нет
        return f"<b>{emoji} {e(fields['headline'])}</b>\n\n{body_html(fields)}\n\n#AIDrop {tag}"
    return (f"<b>{emoji} {e(fields['headline'])}</b>\n\n{body_html(fields)}\n\n"
            f"🔗 <a href=\"{e(item['url'], quote=True)}\">{label}</a>\n\n#AIDrop {tag}")

def visible_len(post_html):
    return len(html.unescape(re.sub(r"<[^>]+>", "", post_html)))

# ---------- проверка ----------
VERIFY_PROMPT = """Ты строгий фактчекер. Сравни ПУБЛИКАЦИЮ с ТЕКСТОМ ИСТОЧНИКА.
Каждое фактическое утверждение публикации должно прямо следовать из источника. Выводы «почему важно» допустимы,
только если они не добавляют новых фактов. Верни JSON: {{"supported": true|false, "issues": ["..."]}}
Замечания в issues пиши по-русски, кратко.

ТЕКСТ ИСТОЧНИКА:
{text}

ПУБЛИКАЦИЯ:
{post}"""

VERIFY_PROMPT_EN = """You are a strict fact-checker. Compare the PUBLICATION with the SOURCE TEXT.
Every factual claim of the publication must follow directly from the source. “Why it matters” conclusions are allowed
only if they add no new facts. Return JSON: {{"supported": true|false, "issues": ["..."]}}
Write the remarks in issues in English, briefly.

SOURCE TEXT:
{text}

PUBLICATION:
{post}"""

def plain(fields):
    return _strip_links("\n".join(fields.get(k, "") for k in FIELDS)).replace("**", "")      # заголовок и тело — отдельные строки (важно для разбора предложений)

# «five» в источнике и «5» в посте — одно и то же число (английские слова до 20 и десятки, русские до 10)
_NUM_WORDS = {1: "one|один|одна|одно|одного|одной", 2: "two|два|две|двух|двум", 3: "three|три|трёх|трех|трем", 4: "four|четыре|четырёх|четырех",
              5: "five|пять|пяти", 6: "six|шесть|шести", 7: "seven|семь|семи", 8: "eight|восемь|восьми", 9: "nine|девять|девяти", 10: "ten|десять|десяти",
              11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen", 15: "fifteen", 16: "sixteen", 17: "seventeen", 18: "eighteen", 19: "nineteen",
              20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty", 70: "seventy", 80: "eighty", 90: "ninety", 100: "hundred", 1000: "thousand"}

def _number_as_word(n, s1):
    return n.isdigit() and int(n) in _NUM_WORDS and bool(re.search(rf"\b(?:{_NUM_WORDS[int(n)]})\b", s1))

def check_numbers(post_text, source):
    """Число из поста должно быть в источнике (цифрами или словом). Учитываем десятичную запятую (2,9 = 2.9) и разделители тысяч."""
    s1 = source.lower()
    s2 = s1.replace(",", "").replace(" ", "")
    s3 = s1.replace(",", ".")
    bad = []
    for n in re.findall(r"\d+(?:[.,]\d+)?", post_text):
        variants = {n, n.replace(",", "."), n.replace(",", "")}
        if not any(v in s1 or v in s2 or v in s3 for v in variants) and not _number_as_word(n, s1):
            bad.append(n)
    return bad

def check_latin_names(post_text, source):
    src = source.lower()
    words = {w.rstrip(".-") for w in re.findall(r"[A-Za-z][A-Za-z0-9.+#-]{2,}", post_text)}
    return [w for w in words if len(w) >= 3 and w.lower() not in src]

_SENT_END = ".!?:"
_SKIP_BEFORE = "*>•-–—\"“”'’("

def check_names_en(post_text, source):
    """Английский текст: названия продуктов и имена (CamelCase, цифры, точки, ВЕРХНИЙ РЕГИСТР, заглавные не в начале предложения) должны быть в источнике."""
    src = source.lower(); text = post_text.replace("**", ""); bad = []
    for m in re.finditer(r"[A-Za-z][A-Za-z0-9.+#-]*", text):
        w = m.group(0).rstrip(".-")
        if len(w) < 3: continue
        raw = text[:m.start()]
        prefix = raw[raw.rfind("\n") + 1:]                       # только текущая строка: первое слово строки (в том числе после «• » и эмодзи) всегда начало предложения
        while prefix and (prefix[-1].isspace() or prefix[-1] in _SKIP_BEFORE or ord(prefix[-1]) > 0x2000): prefix = prefix[:-1]
        sentence_start = not prefix or prefix[-1] in _SENT_END
        product_like = bool(re.search(r"\d", w) or re.search(r"[a-z][A-Z]", w) or "." in w or "+" in w or "#" in w or (w.isupper() and len(w) >= 3))
        if (product_like or (w[0].isupper() and not sentence_start)) and w.lower() not in src and w not in bad:
            bad.append(w)
    return bad

def check_names(post_text, source, lang="ru"):
    return check_names_en(post_text, source) if lang == "en" else check_latin_names(post_text, source)

def cyrillic_ratio(t):
    letters = re.findall(r"[A-Za-zА-Яа-яЁёІіЇїЄє]", t)
    return (sum(1 for c in letters if re.match(r"[А-Яа-яЁёІіЇїЄє]", c)) / len(letters)) if letters else 0

def link_alive(url):
    try:
        r = requests.get(url, timeout=15, stream=True, headers={"User-Agent": C.UA})
        ok = r.status_code < 400 or r.status_code in (401, 403, 429)  # сайт есть, но не пускает ботов
        r.close()
        return ok
    except requests.RequestException:
        return False

def quick_checks(fields, item, source_text):
    """Дешёвые проверки без нейросети: длина, язык, числа, названия. Возвращает список причин (пустой — всё хорошо)."""
    reasons = []
    lang = fields.get("lang", "ru")
    urls = item.get("urls") or [item["url"]]
    src = f"{item['title']}\n{source_text}\n" + "\n".join(urls)
    body = plain(fields)
    post = render(fields, item)
    if len(source_text) < 300: reasons.append("источник слишком короткий" if lang != "en" else "the source is too short")
    if visible_len(post) > C.MAX_CAPTION:
        reasons.append(f"пост длиннее {C.MAX_CAPTION} символов" if lang != "en" else f"the post is longer than {C.MAX_CAPTION} characters")
    if lang == "en":
        if cyrillic_ratio(body) > 0.2: reasons.append("the text is not in English")
    elif cyrillic_ratio(body) < 0.6: reasons.append("мало кириллицы")
    if (n := check_numbers(body, src)): reasons.append(f"числа не из источника: {n}" if lang != "en" else f"numbers not from the source: {n}")
    if (l := check_names(body, src, lang)): reasons.append(f"названия не из источника: {l}" if lang != "en" else f"names not from the source: {l}")
    if fields.get("format") == "digest" and not link_urls(fields["body"]) and "<a href" not in (fields.get("body_html") or ""):
        reasons.append("в подборке нет ссылок (текст правили вручную без них)" if lang != "en" else "the roundup has no links (the text was edited by hand without them)")
    if fields.get("format") == "digest" and (bad := [u for u in link_urls(fields["body"]) if u not in urls]):
        reasons.append(f"ссылки не из найденных материалов: {bad}" if lang != "en" else f"links not from the found materials: {bad}")
    return reasons

def verify(fields, item, source_text, ask, link_check=link_alive):
    """Возвращает (ok, reasons). Это автоматическая проверка, а не полноценный фактчек."""
    en = fields.get("lang") == "en"
    reasons = quick_checks(fields, item, source_text)
    if reasons: return False, reasons          # дешёвые проверки первыми, экономим лимиты LLM
    for u in item.get("urls") or [item["url"]]:
        if not link_check(u): return False, [(f"the link is unavailable: {u}" if en else f"ссылка недоступна: {u}")]
    v = ask((VERIFY_PROMPT_EN if en else VERIFY_PROMPT).format(text=source_text, post=plain(fields)))
    if v.get("supported") is not True:
        return False, [("LLM check: " if en else "LLM-проверка: ") + "; ".join(map(str, v.get("issues", ["not confirmed" if en else "не подтверждено"])))]
    return True, []


# ---------- правки владельца ----------
REWRITE_PROMPT = """Ты редактор Telegram-канала AI Drop. Владелец канала просит исправить публикацию.
Правила: факты бери только из ТЕКСТА ИСТОЧНИКА или из ПРОСЬБЫ ВЛАДЕЛЬЦА (его собственные дополнения допустимы). Ничего не выдумывай.
Названия пиши точно. Язык — русский, живой тон без штампов. Меняй только то, о чём просят, остальное и формат сохрани.
Жирный текст помечай **так**, строки цитаты (шаги инструкции) начинай с «> ». Тело не длиннее 800 символов.
Ссылки вида [название](https://…) и пункты «• » сохраняй: адреса не меняй и не придумывай новые.
Эмодзи (1–3 по смыслу) сохраняй, если владелец не просит их убрать.
Верни JSON: {{"headline": "...", "body": "..."}}

ТЕКУЩАЯ ПУБЛИКАЦИЯ:
{current}

ПРОСЬБА ВЛАДЕЛЬЦА: {instruction}

ТЕКСТ ИСТОЧНИКА:
{text}"""

REWRITE_PROMPT_EN = """You are the editor of the Telegram channel AI Drop. The channel owner asks to fix a publication.
Rules: take facts only from the SOURCE TEXT or from the OWNER REQUEST (the owner's own additions are allowed). Invent nothing.
Write names exactly. Language: English, lively tone without clichés. Change only what is asked, keep the rest and the format.
Mark bold text **like this**, start quote lines (instruction steps) with "> ". The body is at most 800 characters.
Keep links like [name](https://…) and "• " items: never change the addresses or invent new ones.
Keep the emoji (1–3 that fit) unless the owner asks to remove them.
Return JSON: {{"headline": "...", "body": "..."}}

CURRENT PUBLICATION:
{current}

OWNER REQUEST: {instruction}

SOURCE TEXT:
{text}"""

def polish(fields, text, ask, category, passes=2):
    """Автоправка как в боевом конвейере: замечания линтера -> до `passes` проходов правки нейросетью -> запасной эмодзи.
    -> (fields, оставшиеся замечания). Общая для подборки и для самопроверки."""
    problems = lint(fields)
    for _ in range(passes):
        if not problems: break
        better = tighten(fields, problems, text, ask)
        if better and len(lint(better)) <= len(problems): fields, problems = better, lint(better)
        else: break
    if not emojis(fields["body"]):
        fields = ensure_emoji(fields, category); problems = lint(fields)
    return fields, problems

def rewrite(fields, instruction, text, ask):
    import json
    cur = json.dumps({k: fields.get(k, "") for k in FIELDS}, ensure_ascii=False)
    prompt = REWRITE_PROMPT_EN if fields.get("lang") == "en" else REWRITE_PROMPT
    d = ask(prompt.format(current=cur, instruction=instruction, text=text))
    if not all(isinstance(d.get(k), str) and d[k].strip() for k in FIELDS):
        return None
    out = {k: d[k].strip() for k in FIELDS}
    out["body"] = keep_emoji(fields.get("body", ""), out["body"], instruction)
    return out

TRANSLATE_PROMPT = """TRANSLATE POST. You translate a post of the Telegram channel AI Drop from {src} to {dst}.
Rules: keep every fact, number, product name, model name, command and file name exactly; add and remove no facts.
Use natural, lively {dst}, not word-for-word translation; address the reader as "you" (in Russian: «ты»). Adapt idioms.
Keep the structure: blank lines between blocks, **bold** markers, and lines that start with "• " or "> " keep that marker (and numbering). Keep the emoji.
Links like [name](https://…) stay as they are: translate nothing inside the brackets if it is a product name, and never change the address in the parentheses.
The headline is up to 70 characters, no trailing period. The body is up to 700 characters: if needed shorten the wording, never the facts.
Return JSON: {{"headline": "...", "body": "...", "card_text": "..."}} where card_text is the translated 2–5 words for the cover (empty if none).

POST:
{current}"""

LANG_NAMES = {"ru": "Russian", "en": "English"}

def translate(fields, target, ask):
    """Версия поста на другом языке: {headline, body[, card_text]} или None. Стиль, картинка и факты сохраняются."""
    import json
    cur = json.dumps({k: fields.get(k, "") for k in FIELDS} | ({"card_text": fields["card_text"]} if fields.get("card_text") else {}), ensure_ascii=False)
    d = ask(TRANSLATE_PROMPT.format(src=LANG_NAMES.get(fields.get("lang", "ru"), "Russian"), dst=LANG_NAMES[target], current=cur))
    if not isinstance(d, dict) or not all(isinstance(d.get(k), str) and d[k].strip() for k in FIELDS):
        return None
    out = {"headline": d["headline"].strip().rstrip("."), "body": keep_emoji(fields.get("body", ""), d["body"].strip())}
    ct = d.get("card_text")
    if isinstance(ct, str) and 3 <= len(ct.strip()) <= 44: out["card_text"] = ct.strip().rstrip(".")
    return out

_ALL_EXACT = re.compile(r"^\s*(?:переделай |изменить |поменять |измени |замени |redo |change |replace )?(?:все|всё|everything|all)(?: заново| полностью| целиком| again| completely)?[\s.!]*$", re.I)
_NEW_PHRASES = re.compile(r"(с нуля|новый пост|другой пост|новую новость|другую новость|напиши заново|переделай заново|полностью переделай|полностью новый|from scratch|new post|another post|different post|write it again)", re.I)

def wants_new_post(instruction):
    """«всё» / «с нуля» / «новый пост» (или all / from scratch / new post) -> писать новый пост, иначе правим текущий."""
    return bool(_ALL_EXACT.match(instruction) or _NEW_PHRASES.search(instruction))
