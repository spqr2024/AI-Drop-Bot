import hashlib, re, time, logging, datetime as dt
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
import requests, feedparser
from bs4 import BeautifulSoup
from . import config as C

log = logging.getLogger("collect")
S = requests.Session()
S.headers["User-Agent"] = C.UA

def normalize_url(u):
    p = urlsplit(u.strip())
    q = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith(("utm_", "ref", "fbclid", "gclid"))]
    host = p.netloc.lower().removeprefix("www.")
    return urlunsplit((p.scheme.lower(), host, p.path.rstrip("/"), urlencode(q), ""))

def item_id(url):
    return hashlib.sha1(normalize_url(url).encode()).hexdigest()[:12]

def _clean(h):
    return re.sub(r"\s+", " ", BeautifulSoup(h or "", "html.parser").get_text(" ")).strip()

def mk(title, url, source, published, summary="", points=0, kind="news", text=""):
    return {"id": item_id(url), "title": re.sub(r"\s+", " ", title).strip(), "url": normalize_url(url),
            "source": source, "published": published.isoformat(),
            "summary": re.sub(r"<[^>]+>", "", summary or "")[:400], "points": points, "kind": kind,
            "text": text[:4000]}

def get_feed(url):
    """Одна лента; при 429/503 (лимит запросов у сайта) ждём указанное время (до 10 с) и пробуем ещё раз."""
    r = S.get(url, timeout=20)
    if r.status_code in (429, 503):
        try: wait = min(float(r.headers.get("retry-after", 5)), 10)
        except (TypeError, ValueError): wait = 5
        time.sleep(wait); r = S.get(url, timeout=20)
    return r

def from_rss():
    out, cutoff = [], dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=C.NEWS_MAX_AGE_HOURS)
    for name, url in C.FEEDS:
        try:
            r = get_feed(url); r.raise_for_status()
            for e in feedparser.parse(r.content).entries[:25]:
                t = e.get("published_parsed") or e.get("updated_parsed")
                if not t or not e.get("link"): continue
                d = dt.datetime(*t[:6], tzinfo=dt.timezone.utc)
                if d >= cutoff:
                    body = _clean(" ".join(c.get("value", "") for c in e.get("content", [])) or e.get("summary", ""))
                    out.append(mk(e.get("title", ""), e["link"], name, d, e.get("summary", ""), text=body))
        except Exception as ex:
            log.warning("feed failed %s: %s", name, ex)
    return out

def from_hn():
    out = []
    since = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=C.NEWS_MAX_AGE_HOURS)).timestamp())
    for q in C.HN_QUERIES:
        try:
            r = S.get("https://hn.algolia.com/api/v1/search", timeout=20, params={
                "query": q, "tags": "story", "hitsPerPage": 15,
                "numericFilters": f"created_at_i>{since},points>{C.HN_MIN_POINTS}"})
            r.raise_for_status()
            for h in r.json().get("hits", []):
                if h.get("url"):
                    d = dt.datetime.fromtimestamp(h["created_at_i"], dt.timezone.utc)
                    out.append(mk(h["title"], h["url"], "Hacker News", d, "", h.get("points", 0)))
        except Exception as ex:
            log.warning("hn failed %s: %s", q, ex)
    return out

def from_github(token=None):
    out = []
    since = (dt.date.today() - dt.timedelta(days=C.REPO_MAX_AGE_DAYS)).isoformat()
    h = {"Accept": "application/vnd.github+json"}
    if token: h["Authorization"] = f"Bearer {token}"
    for q in C.GITHUB_QUERIES:
        try:
            r = S.get("https://api.github.com/search/repositories", headers=h, timeout=20, params={
                "q": f"{q} created:>{since} stars:>{C.GITHUB_MIN_STARS}", "sort": "stars", "per_page": 10})
            r.raise_for_status()
            for x in r.json().get("items", []):
                d = dt.datetime.fromisoformat(x["created_at"].replace("Z", "+00:00"))
                out.append(mk(x["full_name"], x["html_url"], "GitHub", d, x.get("description") or "",
                              x["stargazers_count"], kind="github"))
        except Exception as ex:
            log.warning("github failed %s: %s", q, ex)
    return out

def _topic_match(item, queries):
    """Грубый фильтр ленты RSS по словам запросов; точную релевантность потом оценивает нейросеть."""
    hay = f"{item['title']} {item['summary']}".lower()
    for q in queries:
        words = [w for w in re.findall(r"[a-z0-9+#.-]{3,}", q.lower())]
        if words and sum(1 for w in words if w in hay) >= (len(words) + 1) // 2: return True
    return False

def search_topic(queries, token=None, days=None):
    """Материалы по теме: Hacker News и GitHub по запросам + свежие записи RSS, подходящие по словам. Сбой источника не фатален."""
    days = days or C.TOPIC_MAX_AGE_DAYS
    now = dt.datetime.now(dt.timezone.utc)
    since_ts = int((now - dt.timedelta(days=days)).timestamp()); since_date = (now.date() - dt.timedelta(days=C.TOPIC_PUSHED_DAYS)).isoformat()
    h = {"Accept": "application/vnd.github+json"}
    if token: h["Authorization"] = f"Bearer {token}"
    out = []
    for q in queries:
        try:
            r = S.get("https://hn.algolia.com/api/v1/search", timeout=20, params={
                "query": q, "tags": "story", "hitsPerPage": 10,
                "numericFilters": f"created_at_i>{since_ts},points>{C.TOPIC_HN_MIN_POINTS}"})
            r.raise_for_status()
            for x in r.json().get("hits", []):
                if x.get("url"):
                    out.append(mk(x["title"], x["url"], "Hacker News", dt.datetime.fromtimestamp(x["created_at_i"], dt.timezone.utc), "", x.get("points", 0)))
        except Exception as ex:
            log.warning("topic hn failed %s: %s", q, ex)
        try:
            r = S.get("https://api.github.com/search/repositories", headers=h, timeout=20, params={
                "q": f"{q} in:name,description,topics pushed:>{since_date} stars:>{C.TOPIC_GITHUB_MIN_STARS}", "sort": "stars", "per_page": 10})   # без README: иначе в топе гиганты вроде public-apis
            r.raise_for_status()
            for x in r.json().get("items", []):
                d = dt.datetime.fromisoformat(x["created_at"].replace("Z", "+00:00"))
                out.append(mk(x["full_name"], x["html_url"], "GitHub", d, x.get("description") or "", x["stargazers_count"], kind="github"))
        except Exception as ex:
            log.warning("topic github failed %s: %s", q, ex)
    out += [i for i in from_rss() if _topic_match(i, queries)]
    seen, res = set(), []
    for it in out:
        if it["id"] not in seen: seen.add(it["id"]); res.append(it)
    log.info("по теме найдено %d материалов", len(res))
    return res

def balance(items, limit=None, caps=None):
    """Выбор для оценки: по кругу от каждого источника (лучшие/свежие первыми), с потолком на источник.
    Раньше брались первые 40 подряд: ленты занимали всё место, и до GitHub и Hacker News очередь не доходила."""
    limit, caps = limit or C.COLLECT_LIMIT, caps or C.SOURCE_CAPS
    groups = {}
    for it in items: groups.setdefault(it["source"], []).append(it)
    for src, g in groups.items():
        g.sort(key=lambda x: x["published"], reverse=True)
        g.sort(key=lambda x: -(x.get("points") or 0))                 # устойчивая сортировка: при равных очках свежее выше
        groups[src] = g[:caps.get(src, C.DEFAULT_SOURCE_CAP)]
    out = []
    for src in caps:                                  # агрегаторы (GitHub, Hacker News) богаче всего на инструменты: их доля зарезервирована
        out += groups.pop(src, [])
    for i in range(max((len(g) for g in groups.values()), default=0)):
        for g in groups.values():                     # остальное по кругу: ленты чередуются, ни одна не забирает всё место
            if i < len(g) and len(out) < limit: out.append(g[i])
    return out[:limit]

def check_sources(token=None):
    """Диагностика источников (режим sourcescheck): какие ленты отвечают и сколько в них свежего, сколько находят запросы HN и GitHub."""
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=C.NEWS_MAX_AGE_HOURS)
    lines, bad = [], 0
    for name, url in C.FEEDS:
        try:
            r = get_feed(url)
            entries = feedparser.parse(r.content).entries if r.status_code < 400 else []
            recent = sum(1 for e in entries if (t := e.get("published_parsed") or e.get("updated_parsed")) and dt.datetime(*t[:6], tzinfo=dt.timezone.utc) >= cutoff)
            ok = bool(entries); bad += not ok
            lines.append(f"{'✅' if ok else '❌'} {name}: HTTP {r.status_code}, записей {len(entries)}, свежих (за {C.NEWS_MAX_AGE_HOURS} ч) {recent}")
        except Exception as ex:
            bad += 1; lines.append(f"❌ {name}: {type(ex).__name__}")
    since = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=C.NEWS_MAX_AGE_HOURS)).timestamp())
    for q in C.HN_QUERIES:
        try:
            r = S.get("https://hn.algolia.com/api/v1/search", timeout=20, params={"query": q, "tags": "story", "hitsPerPage": 15,
                      "numericFilters": f"created_at_i>{since},points>{C.HN_MIN_POINTS}"})
            lines.append(f"HN «{q}»: HTTP {r.status_code}, материалов {len(r.json().get('hits', [])) if r.ok else 0}")
        except Exception as ex:
            lines.append(f"HN «{q}»: {type(ex).__name__}")
    h = {"Accept": "application/vnd.github+json"}
    if token: h["Authorization"] = f"Bearer {token}"
    day = (dt.date.today() - dt.timedelta(days=C.REPO_MAX_AGE_DAYS)).isoformat()
    for q in C.GITHUB_QUERIES:
        try:
            r = S.get("https://api.github.com/search/repositories", headers=h, timeout=20, params={
                "q": f"{q} created:>{day} stars:>{C.GITHUB_MIN_STARS}", "sort": "stars", "per_page": 10})
            lines.append(f"GitHub «{q}»: HTTP {r.status_code}, репозиториев {len(r.json().get('items', [])) if r.ok else 0}")
        except Exception as ex:
            lines.append(f"GitHub «{q}»: {type(ex).__name__}")
    lines.insert(0, f"Ленты: {len(C.FEEDS) - bad} из {len(C.FEEDS)} отвечают")
    return lines

def collect_all(token=None):
    seen, res = set(), []
    for it in from_rss() + from_hn() + from_github(token):
        if it["id"] not in seen:
            seen.add(it["id"]); res.append(it)
    log.info("collected %d unique items", len(res))
    return res

def fetch_source_text(item, token=None, limit=4500):
    """Текст первоисточника: README для репозиториев, иначе абзацы статьи."""
    from bs4 import BeautifulSoup
    if item["kind"] == "github":
        h = {"Accept": "application/vnd.github.raw+json"}
        if token: h["Authorization"] = f"Bearer {token}"
        repo = urlsplit(item["url"]).path.strip("/")
        r = S.get(f"https://api.github.com/repos/{repo}/readme", headers=h, timeout=20)
        r.raise_for_status()
        return (item["summary"] + "\n" + r.text)[:limit]
    r = S.get(item["url"], timeout=25); r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for t in soup(["script", "style", "nav", "footer", "header", "aside", "form"]): t.decompose()
    paras = [p.get_text(" ", strip=True) for p in soup.find_all(["p", "li", "h1", "h2", "h3"])]
    return "\n".join(p for p in paras if len(p) > 40)[:limit]


def get_source_text(item, token=None):
    """Страница -> при недоступности (403 и т.п.) текст из RSS. Иначе исключение: кандидат пропускается."""
    try:
        t = fetch_source_text(item, token)
        if len(t) >= 300:
            return t
    except requests.RequestException as e:
        log.info("страница недоступна (%s), пробуем текст из RSS", type(e).__name__)
    t = (item.get("summary", "") + "\n" + item.get("text", "")).strip()
    if len(t) >= 300:
        return t
    raise RuntimeError("нет доступного текста первоисточника")
