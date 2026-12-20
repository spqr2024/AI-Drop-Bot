"""LLM-клиент с фолбэком: Gemini (основной) -> Groq. Оба имеют бесплатные тарифы;
лимиты и доступность в вашем регионе проверьте сами."""
import json, re, time, logging, datetime as dt
from zoneinfo import ZoneInfo
import requests
from . import config as C

log = logging.getLogger("llm")

class LLMError(Exception):
    """details: по одному разобранному отказу на провайдера: {provider, model, kind, code, until}.
    kind: rate (лимит в минуту), daily (лимит на день), overload (5xx), auth, config, network, bad_json, other.
    until — когда лимит снимется (datetime UTC) или None, если неизвестно."""
    def __init__(self, msg="", details=None):
        super().__init__(msg); self.details = details or []

def _now(): return dt.datetime.now(dt.timezone.utc)

_down = set()
_why = {}    # провайдер -> разобранный отказ в этом запуске (нужен, когда провайдера потом пропускаем)
_cool = {}   # провайдер -> до какого момента (UTC) у него лимит запросов; до этого момента его не трогаем, потом снова пробуем
_waited = 0.0   # сколько секунд за этот запуск прождали снятия лимитов
wait_hook = None   # (секунды, провайдер) -> None: бот сообщает владельцу, что идёт ожидание   # провайдеры, отказавшие в этом запуске: не тратим на них время повторно

def _key(name):
    v = C.env(name)
    return v.strip().strip('"').strip("'") if v else None   # частая ошибка: пробел/перевод строки/кавычки в секрете

def _gemini(prompt, key, temperature=0.3):
    return requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{C.GEMINI_MODEL}:generateContent",
        headers={"x-goog-api-key": key, "Content-Type": "application/json"}, timeout=45,
        json={"contents": [{"parts": [{"text": prompt}]}],
              "generationConfig": {"responseMimeType": "application/json", "temperature": temperature}})

def _gemini_text(j):
    return j["candidates"][0]["content"]["parts"][0]["text"]

def _groq(prompt, key, temperature=0.3):
    return requests.post("https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"}, timeout=90,
        json={"model": C.GROQ_MODEL, "temperature": temperature, "response_format": {"type": "json_object"},
              "messages": [{"role": "user", "content": prompt}]})

def _groq_text(j):
    return j["choices"][0]["message"]["content"]

def parse_json(text):
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    return json.loads(text)

def _describe(r):
    """Статус + начало тела ответа (ключ в ответах API не возвращается)."""
    body = (r.text or "")[:300].replace("\n", " ")
    return f"HTTP {r.status_code}: {body}"

def _retry_after(r):
    """Сколько ждать после 429: Groq «try again in 2h3m14.1s», Gemini «retry in 34s» / retryDelay, иначе заголовок retry-after."""
    text = r.text or ""
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)s)?", text)
    if m and any(m.groups()):
        return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + float(m.group(3) or 0) + 1
    m = re.search(r"retry in ([\d.]+)s", text) or re.search(r'"retryDelay":\s*"([\d.]+)s"', text)
    if m: return float(m.group(1)) + 1
    try: return float(r.headers.get("retry-after", 10)) + 1
    except (TypeError, ValueError, AttributeError): return 10

def _next_pacific_midnight(now):
    """Суточные квоты Gemini сбрасываются в полночь по тихоокеанскому времени (так сказано в документации Google)."""
    la = now.astimezone(ZoneInfo("America/Los_Angeles"))
    return (la + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(dt.timezone.utc)

def _detail(name, model, kind, code=None, until=None, err=None):
    return {"provider": name, "model": model, "kind": kind, "code": code, "until": until, "err": err}

def _classify(name, model, r):
    """Ответ с ошибкой -> разобранный отказ: что случилось и когда можно повторить."""
    code, body, now = r.status_code, r.text or "", _now()
    if code == 429:
        daily = bool(re.search(r"per ?day|tokens per day|requests per day|\bTPD\b|\bRPD\b", body, re.I))
        until = _next_pacific_midnight(now) if (daily and name == "gemini") else now + dt.timedelta(seconds=_retry_after(r))
        return _detail(name, model, "daily" if daily else "rate", code, until)
    if code in (500, 502, 503, 504): return _detail(name, model, "overload", code)
    if code in (401, 403): return _detail(name, model, "auth", code)
    if code in (400, 404): return _detail(name, model, "config", code)
    return _detail(name, model, "other", code)

def _remember(d):
    _why[d["provider"]] = d
    return d

def _mark_failed(name, d):
    """Отказал провайдер: лимит запросов -> «остывает» до момента снятия (потом снова пробуем), остальное -> не трогаем до конца запуска."""
    if d and d["kind"] in ("rate", "daily") and d.get("until"): _cool[name] = d["until"]
    else: _down.add(name)

def ask_json(prompt, tries=3, temperature=None):
    """Возвращает dict. 429/5xx — повтор с паузой; другие 4xx (ключ, модель, регион) — сразу следующий провайдер.
    Если отказали все, а лимит у кого-то снимется в пределах LLM_MAX_WAIT секунд, ждём и повторяем один раз."""
    global _waited
    providers = [("gemini", _gemini, _gemini_text, _key("GEMINI_API_KEY"), C.GEMINI_MODEL),
                 ("groq", _groq, _groq_text, _key("GROQ_API_KEY"), C.GROQ_MODEL)]
    order = [x.strip() for x in (C.env("LLM_ORDER", "groq,gemini")).split(",")]
    providers = sorted([p for p in providers if p[3]], key=lambda p: order.index(p[0]) if p[0] in order else 99)
    if not providers:
        raise LLMError("не задан ни GEMINI_API_KEY, ни GROQ_API_KEY")
    problems, details = [], []
    for round_no in (1, 2):
        for name, call, extract, key, model in providers:
            if name in _down:
                problems.append(f"{name}: пропущен (отказал ранее в этом запуске)")
                details.append(_why.get(name) or _detail(name, model, "other")); continue
            until = _cool.get(name)
            if until and until > _now():
                problems.append(f"{name}: пропущен (лимит запросов до {until:%H:%M:%S} UTC)")
                details.append(_why.get(name) or _detail(name, model, "rate", 429, until)); continue
            _cool.pop(name, None)
            infra_fail = False
            for attempt in range(tries):
                try:
                    r = call(prompt, key) if temperature is None else call(prompt, key, temperature)
                except requests.RequestException as e:
                    problems.append(f"{name}({model}): сеть {type(e).__name__}")
                    details.append(_remember(_detail(name, model, "network", err=type(e).__name__)))
                    infra_fail = True; time.sleep(3); continue
                if r.status_code == 200:
                    try:
                        return parse_json(extract(r.json()))
                    except Exception as e:
                        problems.append(f"{name}({model}): ответ не JSON ({type(e).__name__})")
                        details.append(_detail(name, model, "bad_json"))
                        continue
                desc = _describe(r)
                log.warning("%s(%s) %s", name, model, desc)
                problems.append(f"{name}({model}): {desc}"); infra_fail = True
                details.append(_remember(_classify(name, model, r)))
                if r.status_code in (429, 500, 502, 503, 504):
                    wait = _retry_after(r) if r.status_code == 429 else 5 * (attempt + 1)
                    if wait > 45: break            # слишком долго ждать здесь — к другому провайдеру (к этому вернёмся позже)
                    time.sleep(wait); continue
                break                      # 400/401/403/404: повтор бесполезен
            if infra_fail: _mark_failed(name, _why.get(name))    # битый JSON — не повод считать провайдера недоступным
        if round_no == 2: break
        names = {p[0] for p in providers}
        cooling = {n: u for n, u in _cool.items() if n in names and n not in _down}
        if not cooling: break
        target = min(cooling.values()); wait = max(1.0, (target - _now()).total_seconds())
        if wait > C.LLM_MAX_WAIT or _waited + wait > C.LLM_WAIT_BUDGET: break      # слишком долго: пусть владелец повторит позже
        first = min(cooling, key=cooling.get)
        log.warning("лимит нейросети (%s): жду %.0f с и повторяю", first, wait)
        if wait_hook:
            try: wait_hook(wait, first)
            except Exception: log.exception("wait_hook")
        time.sleep(wait); _waited += wait
        for n, u in cooling.items():
            if u <= target + dt.timedelta(seconds=1): _cool.pop(n, None)
    last = {}
    for d in details: last[d["provider"]] = d
    raise LLMError("все провайдеры недоступны | " + " | ".join(problems), list(last.values()))

def probe():
    """Пробный запрос к каждому провайдеру с ключом: [{provider, model, kind, code, until}], kind=ok при успехе.
    Не меняет состояние ask_json (остывание, список отказавших)."""
    out = []
    for name, call, key, model in (("groq", _groq, _key("GROQ_API_KEY"), C.GROQ_MODEL), ("gemini", _gemini, _key("GEMINI_API_KEY"), C.GEMINI_MODEL)):
        if not key: continue
        try:
            r = call('Верни JSON {"ok": true}', key)
            out.append(_detail(name, model, "ok", 200) if r.status_code == 200 else _classify(name, model, r))
        except requests.RequestException as e:
            out.append(_detail(name, model, "network", err=type(e).__name__))
    return out

def check():
    """Быстрая диагностика ключей и моделей: python -m aidrop llmcheck"""
    ok = False
    for name, call, extract, key, model in (("gemini", _gemini, _gemini_text, _key("GEMINI_API_KEY"), C.GEMINI_MODEL),
                                            ("groq", _groq, _groq_text, _key("GROQ_API_KEY"), C.GROQ_MODEL)):
        if not key:
            print(f"{name}: ключ не задан"); continue
        try:
            r = call('Верни JSON {"ok": true}', key)
            print(f"{name} ({model}, ключ длиной {len(key)}): {'OK' if r.status_code == 200 else _describe(r)}")
            ok = ok or r.status_code == 200
        except requests.RequestException as e:
            print(f"{name}: сеть {type(e).__name__}")
    # Списки доступных моделей — чтобы при смене имён сразу видеть, что подставить.
    try:
        k = _key("GEMINI_API_KEY")
        if k:
            r = requests.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=100",
                             headers={"x-goog-api-key": k}, timeout=30)
            names = [m["name"].removeprefix("models/") for m in r.json().get("models", [])
                     if "generateContent" in m.get("supportedGenerationMethods", [])]
            print("Gemini, доступные модели:", ", ".join(sorted(names)))
        k = _key("GROQ_API_KEY")
        if k:
            r = requests.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {k}"}, timeout=30)
            print("Groq, доступные модели:", ", ".join(sorted(m["id"] for m in r.json().get("data", []))))
    except Exception as e:
        print("не удалось получить списки моделей:", type(e).__name__)
    return ok
