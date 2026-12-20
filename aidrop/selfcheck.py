"""Самопроверка (режим selfcheck): за один запуск проверяет всё, что можно проверить с сервера, и присылает итог в чат.
Каждая проверка изолирована: сбой одной не мешает остальным. Состояние бота не меняется."""
import functools, logging, datetime as dt
from . import config as C, i18n as I, llm, limits as LIM, pipeline as P, collect as CO, images as IM, inbox as IB, telegram as TG

log = logging.getLogger("selfcheck")
OK, WARN, FAIL = "✅", "⚠️", "❌"

def check_state(s, **_):
    out = [(OK, f"Версия кода {C.VERSION.split(' (')[0]}; режим: {s['mode']}, язык: {s.get('lang', C.DEFAULT_LANG)}; в пуле {len(s['pool'])}, в истории {len(s['published'])}")]
    if s["mode"] == "off": out.append((WARN, "Автопосты выключены (/auto_post включит); /new_post работает"))
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=24)).isoformat()
    stale = [d for d in s["drafts"].values() if d["status"] in ("pending", "rework", "editing") and d.get("ts", "") < old]
    if stale:
        t = stale[0]["item"].get("title", "") if isinstance(stale[0].get("item"), dict) else ""
        out.append((WARN, f"{len(stale)} черновиков ждут решения больше суток (например «{t[:50]}»): опубликуйте или переделайте кнопками"))
    if s.get("awaiting"): out.append((WARN, f"Бот ждёт ответа владельца: {s['awaiting']}"))
    return out

def check_telegram(token, channel, admin, **_):
    me = TG.api(token, "getMe", {})
    out = [(OK, f"Telegram: бот @{me.get('username')} отвечает")]
    m = TG.api(token, "getChatMember", {"chat_id": channel, "user_id": me["id"]})
    can = m.get("can_post_messages", m.get("status") == "creator")
    out.append((OK, f"Канал: бот {m['status']}, публиковать можно") if m["status"] in ("administrator", "creator") and can
               else (FAIL, f"Канал: статус бота {m['status']}, публиковать {'можно' if can else 'НЕЛЬЗЯ'}: сделайте бота администратором"))
    return out

def check_commands(token, lang, **_):
    have = {c["command"] for c in TG.api(token, "getMyCommands", {})}; want = {c["command"] for c in I.menu(lang)}
    return [(OK, f"Меню команд в Telegram: {len(want)} команд") if have == want
            else (WARN, f"Меню команд отличается (в Telegram {sorted(have)}, нужно {sorted(want)}): обновится при следующей обработке сообщения")]

def check_webhook(token, **_):
    info = TG.api(token, "getWebhookInfo", {}); url = info.get("url") or ""
    if not IB.from_env(): return [(WARN, "Очередь Worker не настроена (WORKER_URL/QUEUE_SECRET): бот читает сообщения через getUpdates")]
    out = [(OK, "Webhook Telegram указывает на Worker") if url.endswith("/telegram") else (FAIL, f"Webhook не установлен или чужой ({url or 'пусто'}): запустите mode=setwebhook")]
    if info.get("last_error_message"): out.append((WARN, f"Последняя ошибка доставки Telegram → Worker: {info['last_error_message']}"))
    if info.get("pending_update_count"): out.append((WARN, f"Telegram держит недоставленных сообщений: {info['pending_update_count']}"))
    return out

def check_worker(**_):
    ib = IB.from_env()
    if not ib: return []
    try: n = len(ib.fetch())
    except IB.InboxError as e: return [(FAIL, f"Worker недоступен или секрет не совпал: {e}")]
    return [(OK, "Worker отвечает, очередь пуста") if not n else (WARN, f"В очереди Worker ждут обработки: {n}")]

def check_llm(**_):
    res = llm.probe(); out = []
    if not res: return [(FAIL, "Не задан ни один ключ нейросети (GEMINI_API_KEY / GROQ_API_KEY)")]
    for d in res:
        name = LIM.NAMES.get(d["provider"], d["provider"])
        if d["kind"] == "ok": out.append((OK, f"{name} ({d['model']}) отвечает"))
        else:
            line = (LIM.describe(llm.LLMError("", [d]), "ru")[0] or [f"• {name}: сбой ({d['kind']})"])[0]
            out.append((WARN, line.lstrip("• ")))
    if not any(d["kind"] == "ok" for d in res): out[-1] = (FAIL, out[-1][1] + " — ни одна нейросеть не отвечает")
    return out

def check_sources(gh_token=None, **_):
    lines = CO.check_sources(gh_token)
    bad = [l[2:].split(":")[0] for l in lines if l.startswith("❌")]
    out = [(OK if not bad else WARN, lines[0] + (f"; не отвечают: {', '.join(bad)}" if bad else ""))]
    for label, prefix in (("Hacker News", "HN"), ("GitHub", "GitHub")):
        group = [l for l in lines if l.startswith(prefix + " ")]
        if not group: continue
        useful = [l for l in group if "HTTP 200" in l and "материалов 0" not in l and "репозиториев 0" not in l]
        # часть запросов без результата это норма (порог очков, окно 72 часа); тревога, только если не дал результата ни один
        out.append((OK, f"{label}: {len(useful)} из {len(group)} запросов дали материалы") if useful
                   else (WARN, f"{label}: ни один запрос не дал результата (источник недоступен или лимит запросов)"))
    return out

def check_images(**_):
    out = []
    card = IM.card("Самопроверка", "ai_news", 1, "AI Drop · тест")
    out.append((OK, f"Карточка-обложка собирается ({len(card) // 1024} КБ)") if card[:2] == b"\xff\xd8" else (FAIL, "Карточка-обложка не собралась"))
    g = IM.gemini_image(f"A glowing orange robot arm repairing a circuit board. {IM.BRAND}")
    out.append((OK, "Gemini-картинки работают") if g else (OK, "Gemini-картинки на этом ключе недоступны (для бесплатного ключа это нормально): используются картинки из источника и карточки"))
    return out

SAMPLE = ("Acme released Foo 2.0, an open-source coding agent that runs locally and needs no cloud account. The release adds 3 new commands, "
          "supports Python and Rust, and keeps all project files on the developer's machine. Maintainers say setup takes about five minutes. " * 2)
def _item(title, url, cat="ai_tools"): return {**CO.mk(title, url, "GitHub", dt.datetime.now(dt.timezone.utc), "sample", 100, "news"), "category": cat}

def check_writing(ask_write=None, **_):
    """Живая проверка написания на фиксированном образце: русский пост, английский пост, подборка. Проверяются формат, эмодзи, числа и названия."""
    ask_write = ask_write or functools.partial(llm.ask_json, temperature=0.85)
    out, item = [], _item("Acme releases Foo 2.0", "https://acme.dev/foo")
    try:
        for lang in ("ru", "en"):
            f = P.write(item, SAMPLE, ask_write, lang=lang)
            if not f: out.append((WARN, f"Пост ({lang}): нейросеть вернула пропуск")); continue
            f = {**f, "lang": lang}; first = P.lint(f)
            f, left = P.polish(f, SAMPLE, ask_write, item["category"])          # как в боевом конвейере: правка нейросетью, запасной эмодзи
            probs = left + P.quick_checks(f, item, SAMPLE); fixed = f"; автоправка исправила: {'; '.join(first)}" if first and not left else ""
            out.append((OK, f"Пост ({lang}): формат «{f['style']}», заголовок {len(f['headline'])} симв., эмодзи {len(P.emojis(f['body']))}, замечаний нет{fixed}")
                       if not probs else (WARN, f"Пост ({lang}): замечания остались и после автоправки: {'; '.join(probs)}"))
        cands = [_item(f"Tool{n} server", f"https://github.com/acme/tool{n}", "github") for n in (1, 2, 3)]
        texts = [f"Tool{n} server is an open-source MCP server with 3 tools for coding agents. " * 6 for n in (1, 2, 3)]
        topic = "лучшие MCP-серверы"                                          # как у владельца: тема по-русски, источники по-английски
        w = P.write_digest(topic, cands, texts, ask_write, "ru")
        if not w: out.append((WARN, "Подборка: нейросеть не смогла составить пункты из образца"))
        else:
            f, used = w; it = P.digest_item(topic, used); allt = "\n".join(texts); first = P.lint(f)
            f, left = P.polish(f, allt, ask_write, it["category"]); probs = left + P.quick_checks(f, it, allt)
            fixed = f"; автоправка исправила: {'; '.join(first)}" if first and not left else ""
            out.append((OK, f"Подборка: {len(used)} пункта(ов), ссылок {len(P.link_urls(f['body']))}, эмодзи {len(P.emojis(f['body']))}, замечаний нет{fixed}")
                       if not probs else (WARN, f"Подборка: замечания остались и после автоправки: {'; '.join(probs)}"))
    except llm.LLMError as e:
        out.append((WARN, "Проверка написания пропущена: " + LIM.message(e, "ru", "llm_again_slot", slot="selfcheck").replace("\n", " ")))
    return out

CHECKS = [("Состояние", check_state), ("Telegram", check_telegram), ("Команды", check_commands), ("Webhook", check_webhook),
          ("Worker", check_worker), ("Нейросети", check_llm), ("Источники", check_sources), ("Картинки", check_images), ("Написание", check_writing)]

def run(s, token, channel, admin, gh_token=None, checks=None):
    """-> [(значок, текст)] по всем проверкам; сбой проверки превращается в ❌, остальные выполняются."""
    results = []
    for title, fn in checks or CHECKS:
        try: results += fn(s=s, token=token, channel=channel, admin=admin, gh_token=gh_token, lang=s.get("lang", C.DEFAULT_LANG))
        except Exception as e:
            log.exception("selfcheck %s", title); results.append((FAIL, f"{title}: проверка упала ({type(e).__name__}: {str(e)[:120]})"))
    return results

def report(results):
    n = lambda icon: sum(1 for i, _ in results if i == icon)
    head = f"Самопроверка AI Drop: {OK} {n(OK)}  {WARN} {n(WARN)}  {FAIL} {n(FAIL)}"
    return "\n".join([head, ""] + [f"{i} {t}" for i, t in results])
