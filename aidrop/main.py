from urllib.parse import urlsplit
import sys, copy, logging, functools, datetime as dt
from zoneinfo import ZoneInfo
from . import config as C, state as ST, collect as CO, pipeline as P, llm, telegram as TG, bot, images, inbox as IB, i18n as I, limits as LIM

log = logging.getLogger("main")

def current_slot(now_utc):
    k = now_utc.astimezone(ZoneInfo(C.KYIV_TZ))
    for h, mode in C.SLOTS.items():
        if k.hour in range(h, h + 1 + C.SLOT_TOLERANCE_HOURS):
            return k.strftime("%Y-%m-%d"), h, mode
    return k.strftime("%Y-%m-%d"), None, None

def due_slots(now_utc, done_runs):
    """Слоты сегодняшнего дня (по Киеву), которые уже наступили, ещё не выполнены и не просрочены."""
    k = now_utc.astimezone(ZoneInfo(C.KYIV_TZ)); today = k.strftime("%Y-%m-%d"); out = []
    for h, mode in sorted(C.SLOTS.items()):
        end = min(h + C.SLOT_CATCHUP[mode], 23)
        key = f"{today}:{h}:{mode}"
        if h <= k.hour < end and key not in done_runs:
            out.append((h, mode, key))
    return today, out

def do_collect(s, token=None, ask=llm.ask_json, items=None):
    items = items if items is not None else CO.collect_all(token)
    fresh = P.dedupe(items, s["published"])
    pooled = {p["id"] for p in s["pool"]}
    fresh = CO.balance([i for i in fresh if i["id"] not in pooled])
    scored = []
    for k in range(0, len(fresh), C.SCORE_CHUNK):                 # пачками: лимит токенов у Groq
        scored += [x for x in P.score(fresh[k:k + C.SCORE_CHUNK], ask) if x["score"] >= C.MIN_SCORE_TO_POOL]
    cutoff = (ST.now_utc() - dt.timedelta(hours=C.POOL_TTL_HOURS)).isoformat()
    s["pool"] = [p for p in s["pool"] if p.get("added", "") >= cutoff] + [{**x, "added": ST.now_utc().isoformat()} for x in scored]
    s["pool"].sort(key=lambda x: -x["score"])
    s["pool"] = s["pool"][:C.POOL_MAX]
    log.info("pool size %d (+%d)", len(s["pool"]), len(scored))
    for p in s["pool"][:10]:
        log.info("  %.1f %s | %s", p["score"], p["source"], p["title"][:80])

def build_post(s, today, ask=llm.ask_json, fetch=None, link_check=P.link_alive, gh_token=None, cap=True, ask_write=None,
               candidates=None, min_score=None, raise_llm=False):
    """Берёт лучшего кандидата (из пула или из переданного списка), пишет и проверяет пост. Возвращает dict или None.
    Ничего не отправляет. candidates/min_score нужны для постов по теме: кандидаты не из пула в пул не возвращаются.
    raise_llm=True: при лимитах нейросети пробрасываем LLMError (запрошенный владельцем пост должен сказать об этом, а не «материалов нет»)."""
    if cap and ST.published_today(s, today) >= C.MAX_POSTS_PER_DAY:
        log.info("лимит постов на сегодня исчерпан"); return None
    fetch = fetch or (lambda it: CO.get_source_text(it, gh_token))
    tried, bad_domains, fallback = 0, set(), None      # fallback: первый пост с неисправленными замечаниями стиля (берём, только если чистых нет)
    from_pool = {p["id"] for p in s["pool"]}
    threshold = C.MIN_SCORE_TO_PUBLISH if min_score is None else min_score
    def drop(c): s["pool"] = [p for p in s["pool"] if p["id"] != c["id"]]
    def give_back(c):
        if c["id"] in from_pool and all(p["id"] != c["id"] for p in s["pool"]): s["pool"].append(c)
    for cand in list(s["pool"] if candidates is None else candidates):
        if cand["score"] < threshold: continue
        if P.is_duplicate(cand, s["published"]):
            drop(cand); continue
        dom = urlsplit(cand["url"]).netloc
        if dom in bad_domains: continue      # сайт уже отказал в этом запуске
        if tried >= C.MAX_CANDIDATES_PER_RUN: break
        if fallback and tried >= 3: break          # уже пробовали несколько кандидатов — довольно
        tried += 1
        drop(cand)
        try:
            same = P.same_story(cand, s["published"], ask)
            if same:                                # та же новость с другого сайта: помним, чтобы не вернулась при следующем сборе
                log.info("дубль новости %s (уже было: %s)", cand["id"], same[:60])
                s["published"].append({"id": cand["id"], "url": cand["url"], "title": cand["title"], "category": cand.get("category"),
                                       "ts": ST.now_utc().isoformat(), "message_id": None, "status": "skipped_duplicate", "counted": False})
                continue
            text = fetch(cand)
            fields = P.write(cand, text, ask_write or ask, published=s["published"], lang=s.get("lang", C.DEFAULT_LANG))
            if not fields:
                log.info("skip %s: недостаточно материала", cand["id"]); continue
            problems = P.lint(fields)
            for attempt in (1, 2):                          # простыня, штампы в заголовке, не тот формат -> до двух проходов правки
                if not problems: break
                log.info("текст требует правки (попытка %d): %s", attempt, problems)
                better = P.tighten(fields, problems, text, ask_write or ask)
                if better and len(P.lint(better)) < len(problems):
                    fields = better; problems = P.lint(fields)
            if not P.emojis(fields["body"]):                # нейросеть так и не добавила эмодзи: нейтральный по категории
                fields = P.ensure_emoji(fields, cand["category"]); problems = P.lint(fields)
            ok, why = P.verify(fields, cand, text, ask, link_check)
            if not ok:
                log.info("отклонено %s: %s", cand["id"], why); continue
        except llm.LLMError as e:
            give_back(cand)                     # виноват лимит/перегрузка LLM, а не материал
            log.warning("LLM недоступен, останавливаем запуск: %s", e)
            if raise_llm: raise
            break
        except Exception as e:
            log.warning("кандидат %s (%s): %s", cand["id"], dom, e); bad_domains.add(dom); continue
        built = {"cand": cand, "fields": fields, "text": text, "post": P.render(fields, cand), "lint_left": problems}
        if problems:                                # стиль не исправлен: пробуем следующего, этот оставляем про запас
            if fallback is None: fallback = built
            else: give_back(cand)
            continue
        if fallback: give_back(fallback["cand"])            # запасной не понадобился — возвращаем в пул
        return built
    if fallback:
        log.info("чистых по стилю постов нет — берём лучший из доступных: %s", fallback["lint_left"]); return fallback
    log.info("достойных материалов нет — публикация пропущена")
    return None

def build_digest(s, topic, ranked, ask=llm.ask_json, fetch=None, link_check=P.link_alive, gh_token=None, ask_write=None, report=None):
    """Подборка из нескольких найденных материалов: читаем лучшие, нейросеть выбирает 3–5 пунктов, ссылка у каждого пункта.
    Возвращает built (как build_post) или None; причину неудачи пишет в report["digest_note"]. Лимиты нейросети пробрасываются наверх."""
    lang = s.get("lang", C.DEFAULT_LANG); fetch = fetch or (lambda it: CO.get_source_text(it, gh_token))
    note = lambda key, **kw: report.__setitem__("digest_note", I.t(lang, key, **kw)) if report is not None else None
    cands, texts = [], []
    for cand in ranked:
        if len(cands) >= C.DIGEST_READ: break
        try: texts.append(fetch(cand)[:C.DIGEST_TEXT]); cands.append(cand)
        except llm.LLMError: raise
        except Exception as e: log.info("подборка: %s пропущен (%s)", cand["url"], e)
    if len(cands) < C.DIGEST_MIN_ITEMS:
        note("dg_few", n=len(cands), min=C.DIGEST_MIN_ITEMS); return None
    written = P.write_digest(topic, cands, texts, ask_write or ask, lang)
    if not written:
        note("dg_fail"); return None
    fields, used = written
    item = P.digest_item(topic, used, lang)
    text = "\n\n".join(f"[{i}] {c['title']}\n{c['url']}\n{texts[cands.index(c)]}" for i, c in enumerate(used, 1))
    first = P.lint(fields)
    if first: log.info("подборка требует правки: %s", first)
    fields, problems = P.polish(fields, text, ask_write or ask, item["category"])
    ok, why = P.verify(fields, item, text, ask, link_check)
    if not ok:
        log.info("подборка отклонена: %s", why); note("dg_verify", why="; ".join(why)); return None
    return {"cand": item, "fields": fields, "text": text, "post": P.render(fields, item), "lint_left": problems}

def build_topic_post(s, today, topic, ask=llm.ask_json, fetch=None, link_check=P.link_alive, gh_token=None, ask_write=None, search=None, report=None):
    """Пост на тему владельца: запросы на английском -> поиск материалов (HN, GitHub, RSS, пул) -> оценка релевантности ->
    обычный конвейер написания и проверки фактов. Возвращает dict или None (по теме ничего подходящего)."""
    search = search or CO.search_topic
    queries = P.topic_queries(topic, ask)
    found = search(queries, gh_token) if queries else []
    items = list({i["id"]: i for i in found + list(s["pool"])}.values())
    items = [i for i in items if not P.is_duplicate(i, s["published"])][:C.TOPIC_MAX_CANDIDATES]
    stats = {}
    ranked = P.rank_by_topic(topic, items, ask, stats)
    log.info("тема «%s»: запросы %s, найдено %d, оценено %s, подходящих %d, лучшая %s", topic[:60], queries, len(items),
             stats.get("rated"), len(ranked), stats.get("best"))
    if report is not None:                                      # для сообщения владельцу, если ничего не нашлось
        by_src = {}
        for i in found: by_src[i["source"]] = by_src.get(i["source"], 0) + 1
        report.update(queries=queries, found=by_src, pool=len(s["pool"]), rated=stats.get("rated", 0),
                      best=stats.get("best", 0.0), best_title=stats.get("best_title", ""))
    if not ranked: return None
    if P.wants_digest(topic):                                   # «лучшие …», «топ …»: подборка; не вышла — обычный пост по лучшему материалу
        built = build_digest(s, topic, ranked, ask, fetch, link_check, gh_token, ask_write, report)
        if built: return built
    return build_post(s, today, ask=ask, fetch=fetch, link_check=link_check, gh_token=gh_token, cap=False, ask_write=ask_write,
                      candidates=ranked, min_score=C.MIN_TOPIC_RELEVANCE, raise_llm=True)

def do_publish(s, today, dry=False, ask=llm.ask_json, fetch=None, link_check=P.link_alive, sender=None, gh_token=None):
    """Прямая публикация в канал (без одобрения). Основной сценарий теперь — bot.deliver_draft; это оставлено для dry-run и тестов."""
    b = build_post(s, today, ask, fetch, link_check, gh_token)
    if not b: return None
    if dry:
        print("----- DRY RUN -----\n" + b["post"] + "\n-------------------"); return b["post"]
    cand = b["cand"]
    mid = sender(b["post"])
    s["published"].append({"id": cand["id"], "url": cand["url"], "title": cand["title"], "category": cand["category"],
                           "ts": ST.now_utc().isoformat(), "message_id": mid})
    return b["post"]

def _build_auto(s, today, gh, ask_write):
    """Пост «на выбор бота»: лучший кандидат из пула (при пустом пуле собираем заново), без дневного лимита."""
    _ensure_pool(s, gh)
    return build_post(s, today, gh_token=gh, cap=False, ask_write=ask_write, raise_llm=True)

def _ensure_pool(s, gh):
    if not s["pool"] or all(p["score"] < C.MIN_SCORE_TO_PUBLISH for p in s["pool"]):
        do_collect(s, gh)

def _do_slot(slot, s, ctx, today, dry, gh, cap=True):
    """True — слот отработан (помечаем выполненным). False — режим выключен: слот догонится, когда включат."""
    gm = s["mode"]
    if slot == "collect":
        if gm != "off" or dry:
            do_collect(s, gh); return True
        log.info("режим выключен — сбор пропущен"); return False
    if slot == "publish":
        if dry:
            _ensure_pool(s, gh); do_publish(s, today, dry=True, gh_token=gh); return True
        if gm == "full":
            _ensure_pool(s, gh)
            b = build_post(s, today, ask=ctx.ask, fetch=ctx.fetch, link_check=ctx.link_check, gh_token=gh, cap=cap, ask_write=ctx.ask_write)
            if b:
                bot.deliver_draft(ctx, b)
                if b.get("lint_left"):
                    bot.say(ctx, I.t(bot.L(ctx), "lint_note", why="; ".join(b["lint_left"])))
            return True
        log.info("режим выключен — публикация пропущена (/auto_post)"); return False
    return True

def run(mode, dry=False, force=False, now=None):
    now = now or ST.now_utc()
    today, hour, slot_mode = current_slot(now)
    s = ST.load()
    token, chan, admin, gh = C.env("TELEGRAM_BOT_TOKEN"), C.env("TELEGRAM_CHANNEL_ID"), C.env("ADMIN_CHAT_ID"), C.env("GITHUB_TOKEN")
    guarded = mode == "auto"
    api = (lambda m, p=None, files=None: TG.api(token, m, p, files)) if token else None
    ask_write = functools.partial(llm.ask_json, temperature=0.85)      # для текстов постов — выше «творческая» температура
    ctx = bot.Ctx(s=s, api=api, channel=chan, owner=admin, ask=llm.ask_json, link_check=P.link_alive,
                  build=lambda: _build_auto(s, today, gh, ask_write),
                  build_topic=lambda topic, report=None: build_topic_post(s, today, topic, gh_token=gh, ask_write=ask_write, report=report),
                  ask_write=ask_write, image=images.make_image, inbox=IB.from_env())
    log.info("AI Drop bot %s | запуск: %s | режим бота: %s | черновиков за сегодня: %d",
             C.VERSION, mode, s["mode"], ST.published_today(s, today))
    try:
        if mode in ("auto", "poll", "publish", "collect") and api and admin and not dry:
            n = bot.poll(ctx)                    # сначала обрабатываем накопившиеся команды и кнопки
            log.info("обработано входящих: %d", n)
        if mode == "auto":
            _, due = due_slots(now, s["runs"])
            if not due: log.info("слотов к выполнению нет — выполнена только обработка сообщений")
            todo = [(slot, key) for _, slot, key in due]
        elif mode == "poll":
            todo = []
        else:
            todo = [(mode, None)]                    # ручной запуск publish/collect: без ключей и лимита
        for slot, key in todo:
            try:
                consumed = _do_slot(slot, s, ctx, today, dry, gh, cap=guarded)
                if guarded and not dry and consumed: s["runs"][key] = now.isoformat()
                if slot == "publish" and consumed and s["mode"] == "full" and not dry and api and not ctx.inbox:
                    bot.listen(ctx)                  # окно ожидания: только без Worker (с очередью кнопки обрабатываются отдельным запуском)
            except llm.LLMError as e:
                # лимиты/перегрузка нейросети — не авария: слот не помечаем выполненным, повторим при следующем запуске
                log.warning("LLM недоступен в слоте %s: %s", key or slot, e)
                if not dry: TG.alert(LIM.message(e, s.get("lang", C.DEFAULT_LANG), "llm_again_slot", slot=slot), token, admin)
    except Exception as e:
        TG.alert(I.t(s.get("lang", C.DEFAULT_LANG), "alert_fail", mode=mode, err=f"{type(e).__name__}: {e}"), token, admin)
        if not dry: ST.save(s)
        raise
    if not dry: ST.save(s)

def show_status():
    s = ST.load(); today = current_slot(ST.now_utc())[0]
    print("Версия кода:", C.VERSION)
    print("Режим бота:", s["mode"], "| язык:", s.get("lang", C.DEFAULT_LANG), "| offset:", s["offset"], "| ждём правку:", s["awaiting"])
    print("Показано в preview (preview_seen):", len(s.get("preview_seen", [])))
    print(f"Черновиков за сегодня: {ST.published_today(s, today)} из {C.MAX_POSTS_PER_DAY} | в пуле: {len(s['pool'])}")
    for did, d in list(s["drafts"].items())[-5:]:
        print(" ", did, d["status"], d.get("mode"), d.get("ts", "")[:16], "|", (d["item"].get("title") or "")[:60])
    if not s["drafts"]: print("  черновиков в памяти нет")

def _tg_ctx(s):
    token, admin = C.env("TELEGRAM_BOT_TOKEN"), C.env("ADMIN_CHAT_ID")
    api = lambda m, p=None, files=None: TG.api(token, m, p, files)
    ask_write = functools.partial(llm.ask_json, temperature=0.85)
    return bot.Ctx(s=s, api=api, channel=None, owner=admin, ask=llm.ask_json, link_check=P.link_alive,
                   build=lambda: None, ask_write=ask_write, image=images.make_image, inbox=IB.from_env()), ask_write

def _vary_preview(s, seen):
    """Предпросмотр не тратит кандидата, поэтому раньше показывал одно и то же (потом — случайные повторы). Теперь он помнит
    уже показанные id (seen) и идёт по подходящим материалам сверху вниз; когда показаны все — начинает новый круг."""
    ok = [p for p in s["pool"] if p["score"] >= C.MIN_SCORE_TO_PUBLISH]
    fresh = [p for p in ok if p["id"] not in seen]
    if not fresh:
        seen.clear(); fresh = list(ok)
    rest = [p for p in ok if p not in fresh]
    s["pool"] = fresh + rest + [p for p in s["pool"] if p not in ok]

def run_preview():
    """Пробный пост из текущего пула: приходит тебе в чат без кнопок, состояние НЕ сохраняется (кандидат не тратится)."""
    real = ST.load(); today = current_slot(ST.now_utc())[0]; gh = C.env("GITHUB_TOKEN")
    token, admin = C.env("TELEGRAM_BOT_TOKEN"), C.env("ADMIN_CHAT_ID")
    if token and admin:          # как и в других режимах: сначала команды и кнопки владельца (/lang, кнопки под черновиками); результат сохраняем
        try:
            ask_w = functools.partial(llm.ask_json, temperature=0.85)
            ctx0 = bot.Ctx(s=real, api=lambda m, p=None, files=None: TG.api(token, m, p, files), channel=C.env("TELEGRAM_CHANNEL_ID"), owner=admin,
                           ask=llm.ask_json, link_check=P.link_alive, ask_write=ask_w, image=images.make_image, inbox=IB.from_env(),
                           build=lambda: build_post(real, today, gh_token=gh, cap=False, ask_write=ask_w))
            log.info("обработано входящих: %d", bot.poll(ctx0))
        except Exception as e:
            log.warning("preview: не удалось обработать входящие: %s", e)
        ST.save(real)
    s = copy.deepcopy(real)
    ctx, ask_write = _tg_ctx(s)
    eligible = lambda: [p for p in s["pool"] if p["score"] >= C.MIN_SCORE_TO_PUBLISH]
    if len(eligible()) < 3: do_collect(s, gh)           # в пуле мало подходящего: освежаем сбором (состояние всё равно не сохраняется)
    seen = list(real.get("preview_seen", []))
    _vary_preview(s, seen)
    n_pool, n_ok = len(s["pool"]), len(eligible())
    lg = s.get("lang", C.DEFAULT_LANG)
    stat = I.t(lg, "preview_stat", pool=n_pool, min=C.MIN_SCORE_TO_PUBLISH, ok=n_ok, seen=len(seen), ver=C.VERSION.split()[0])
    b = build_post(s, today, ask=llm.ask_json, link_check=P.link_alive, gh_token=gh, cap=False, ask_write=ask_write)
    if not b:
        bot.say(ctx, I.t(lg, "preview_none", stat=stat)); return
    photo = images.make_image(b)
    bot.send_post(ctx, ctx.owner, b["post"], photo)
    real["preview_seen"] = (seen + [b["cand"]["id"]])[-40:]       # единственное, что preview записывает в состояние
    ST.save(real)
    bot.say(ctx, I.t(lg, "preview_ok", style=b["fields"].get("style"), source=b["cand"]["source"], img=b.get("image_source", "—"), stat=stat)
                 + (I.t(lg, "preview_lint", why="; ".join(b["lint_left"])) if b.get("lint_left") else ""))

def run_sourcescheck():
    """Какие источники реально работают с сервера GitHub Actions. Итог — в лог и в чат владельцу."""
    lines = CO.check_sources(C.env("GITHUB_TOKEN"))
    text = "\n".join(lines); print(text)
    token, admin = C.env("TELEGRAM_BOT_TOKEN"), C.env("ADMIN_CHAT_ID")
    if token and admin:
        chunk = ""
        for ln in lines + [None]:
            if ln is None or len(chunk) + len(ln) > 3500:
                TG.api(token, "sendMessage", {"chat_id": admin, "text": chunk}); chunk = ""
            if ln: chunk += ln + "\n"

def run_selfcheck():
    """Большая проверка всего с сервера GitHub Actions; итог в лог и в чат владельцу. Код возврата 1, если есть ❌."""
    from . import selfcheck as SC
    s = ST.load(); token, chan, admin = C.env("TELEGRAM_BOT_TOKEN"), C.env("TELEGRAM_CHANNEL_ID"), C.env("ADMIN_CHAT_ID")
    results = SC.run(s, token, chan, admin, C.env("GITHUB_TOKEN")); text = SC.report(results); print(text)
    if token and admin:
        for i in range(0, len(text), 3500): TG.api(token, "sendMessage", {"chat_id": admin, "text": text[i:i + 3500]})
    return not any(i == SC.FAIL for i, _ in results)

def run_imagecheck():
    """Проверка способов получить картинку: что работает из GitHub Actions. Результат — в лог и тебе в чат."""
    token, admin = C.env("TELEGRAM_BOT_TOKEN"), C.env("ADMIN_CHAT_ID")
    names = {"source": "Картинка из источника (README / og:image)", "gemini": f"Gemini ({C.GEMINI_IMAGE_MODEL})",
             "pollinations": "Pollinations (в постах не используется: водяной знак)", "card": "Фирменная карточка"}
    for key, data in images.check().items():
        line = f"{names[key]}: {'работает, ' + str(len(data) // 1024) + ' КБ' if data else 'НЕ РАБОТАЕТ'}"
        print(line)
        if data and token and admin:
            TG.api(token, "sendPhoto", {"chat_id": admin, "caption": line}, {"photo": (key + ".jpg", data, "image/jpeg")})

def cli():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = sys.argv[1:]
    if "status" in args:
        show_status(); return
    if "preview" in args:
        run_preview(); return
    if "selfcheck" in args:
        sys.exit(0 if run_selfcheck() else 1)
    if "sourcescheck" in args:
        run_sourcescheck(); return
    if "imagecheck" in args:
        run_imagecheck(); return
    if "llmcheck" in args:
        sys.exit(0 if llm.check() else 1)
    if "queuecheck" in args:
        sys.exit(0 if IB.check(C.env("TELEGRAM_BOT_TOKEN")) else 1)
    if "setwebhook" in args:
        sys.exit(0 if IB.set_webhook(C.env("TELEGRAM_BOT_TOKEN")) else 1)
    if "delwebhook" in args:
        sys.exit(0 if IB.delete_webhook(C.env("TELEGRAM_BOT_TOKEN")) else 1)
    if "telegramcheck" in args:
        sys.exit(0 if TG.check(C.env("TELEGRAM_BOT_TOKEN"), C.env("TELEGRAM_CHANNEL_ID"), C.env("ADMIN_CHAT_ID")) else 1)
    mode = next((a for a in args if a in ("auto", "collect", "publish", "poll")), "auto")
    run(mode, dry="--dry-run" in args, force="--force" in args)
