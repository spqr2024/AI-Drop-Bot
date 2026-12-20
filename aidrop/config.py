"""Все настройки в одном месте. Секреты — только из переменных окружения."""
import os

VERSION = "2026-12-20-f22 (второй selfcheck: числа словами, проверка языка в линтере, общая автоправка, причина сетевых сбоев; f21: язык подборки)"
KYIV_TZ = "Europe/Kyiv"
# Слоты по киевскому времени. Cron в UTC запускается дважды (лето/зима),
# скрипт сам решает, что делать; повтор в том же слоте блокируется state["runs"].
SLOTS = {8: "collect", 12: "publish", 16: "collect", 19: "publish"}
SLOT_TOLERANCE_HOURS = 1          # (старое, используется только current_slot)
# GitHub Actions часто запускает cron с опозданием на часы, поэтому слот считается «к выполнению»
# с назначенного часа и ещё N часов после него (но не позже 23:00 по Киеву), если он ещё не выполнен.
SLOT_CATCHUP = {"collect": 3, "publish": 5}

MAX_POSTS_PER_DAY = 2
MIN_SCORE_TO_POOL = 6
MIN_SCORE_TO_PUBLISH = 7
MAX_CANDIDATES_PER_RUN = 5
NEWS_MAX_AGE_HOURS = 72
REPO_MAX_AGE_DAYS = 14
POOL_TTL_HOURS = 72
# Сбор: баланс источников (раньше брались первые 40 материалов подряд, и ленты вытесняли GitHub и Hacker News)
COLLECT_LIMIT = 70               # сколько материалов за сбор отдаём на оценку
SCORE_CHUNK = 30                 # за один вызов нейросети (лимит токенов Groq)
SOURCE_CAPS = {"Hacker News": 12, "GitHub": 14}   # сколько максимум материалов от одного источника
DEFAULT_SOURCE_CAP = 5
POOL_MAX = 40
HISTORY_KEEP = 500
TITLE_DUP_JACCARD = 0.6
# Окно ожидания ответа после отправки поста с кнопками (бот быстро опрашивает Telegram, пока есть неотвеченные черновики)
LISTEN_MINUTES = 30
LISTEN_EXTEND_MINUTES = 30       # окно закрывается через 30 минут после последнего действия владельца
LISTEN_MAX_MINUTES = 90
LONGPOLL_SECONDS = 25
DRAFT_OPEN_HOURS = 2             # черновик старше — не держит окно открытым
MAX_POST_CHARS = 1500             # (устарело)
MAX_CAPTION = 1000               # видимых символов: подпись к фото в Telegram — до 1024
BODY_MAX = 700                   # тело поста (без заголовка, ссылки и хэштегов); нужно места для шагов инструкции

# RSS. Часть URL не проверена из песочницы — недоступные ленты пропускаются с логом.
FEEDS = [
    # Не все URL проверены из песочницы: нерабочие ленты пропускаются с записью в лог. Проверка с реального сервера: режим sourcescheck.
    ("OpenAI", "https://openai.com/news/rss.xml"),
    ("Google AI", "https://blog.google/technology/ai/rss/"),
    ("Hugging Face", "https://huggingface.co/blog/feed.xml"),
    ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("The Verge AI", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
    ("MIT Tech Review", "https://www.technologyreview.com/topic/artificial-intelligence/feed"),
    # новости и разборы
    ("Ars Technica AI", "https://arstechnica.com/ai/feed/"),
    ("Wired AI", "https://www.wired.com/feed/tag/ai/latest/rss"),
    ("MarkTechPost", "https://www.marktechpost.com/feed/"),
    ("The Decoder", "https://the-decoder.com/feed/"),
    ("Last Week in AI", "https://lastweekin.ai/feed"),
    ("Import AI", "https://jack-clark.net/feed/"),      # substack-адрес отдавал 403; новый адрес не проверен (смотреть sourcescheck)
    ("Latent Space", "https://www.latent.space/feed"),
    # инструменты, вайбкодинг, практика
    ("Simon Willison", "https://simonwillison.net/atom/everything/"),
    ("GitHub Blog AI", "https://github.blog/ai-and-ml/feed/"),
    ("Dev.to AI", "https://dev.to/feed/tag/ai"),
    ("Dev.to MCP", "https://dev.to/feed/tag/mcp"),
    ("Dev.to Claude", "https://dev.to/feed/tag/claude"),
    ("Product Hunt AI", "https://www.producthunt.com/feed?category=artificial-intelligence"),
    # блоги компаний
    ("Google DeepMind", "https://deepmind.google/blog/rss.xml"),
    ("NVIDIA Developer", "https://developer.nvidia.com/blog/feed"),
    ("AWS Machine Learning", "https://aws.amazon.com/blogs/machine-learning/feed/"),
    ("Cloudflare AI", "https://blog.cloudflare.com/tag/ai/rss/"),
    # релизы ключевых инструментов (мелкие патчи скоринг занижает)
    ("Claude Code releases", "https://github.com/anthropics/claude-code/releases.atom"),
    ("Codex releases", "https://github.com/openai/codex/releases.atom"),
]
HN_QUERIES = ["Claude Code", "Claude", "AI agent", "vibe coding", "MCP server", "LLM", "Anthropic", "OpenAI", "Cursor", "Codex", "AI coding", "open source LLM", "agent framework"]
HN_MIN_POINTS = 80
GITHUB_QUERIES = ["topic:ai-agents", "topic:claude-code", "topic:mcp", "topic:mcp-server", "topic:llm", "topic:vibe-coding", "topic:ai-coding", "topic:agentic-ai", "topic:rag"]
# Пост по теме (/new_post): поиск материалов шире и глубже, чем плановый сбор
MIN_TOPIC_RELEVANCE = 6          # relevance (0–10) от нейросети: ниже — не по теме
TOPIC_MAX_AGE_DAYS = 60              # Hacker News по теме: подборки и «лучшее» живут дольше новостей
TOPIC_PUSHED_DAYS = 90           # GitHub по теме: репозиторий должен быть живым (был коммит за этот срок)
TOPIC_MAX_CANDIDATES = 40
TOPIC_HN_MIN_POINTS = 5
TOPIC_GITHUB_MIN_STARS = 20
# Подборка (/new_post: «лучшие …», «топ …», «подборка …»): пост из нескольких источников со ссылкой на каждый пункт
# Эмодзи в теле поста: обязательны, но в разумном количестве и к месту
EMOJI_MAX = 3
DIGEST_EMOJI_MAX = 5
FALLBACK_EMOJI = {"ai_news": "💡", "vibe_coding": "🚀", "ai_tools": "🛠", "github": "⭐"}   # только если нейросеть дважды не добавила свой
DIGEST_MIN_ITEMS = 3
DIGEST_MAX_ITEMS = 5
DIGEST_READ = 6                  # сколько лучших материалов читаем, чтобы выбрать из них пункты
DIGEST_TEXT = 1100               # символов текста от каждого материала в промпт
DIGEST_LINE_MAX = 170            # видимых символов в пункте
DIGEST_BODY_MAX = 860            # видимых символов в теле (пост с картинкой всё равно <= 1000)
TOPIC_MAX_LEN = 200              # длина темы, которую принимает бот
GITHUB_MIN_STARS = 100            # было 50: меньше нишевых репозиториев, которые никому не интересны

CATEGORIES = {
    "ai_news":     ("📰", "#AINews"),
    "vibe_coding": ("⚡", "#Вайбкодинг"),
    "ai_tools":    ("🧰", "#AITools"),
    "github":      ("🐙", "#GitHub"),
}

CATEGORIES_EN = {                # хэштеги категорий для английских постов (эмодзи те же)
    "ai_news":     ("📰", "#AINews"),
    "vibe_coding": ("⚡", "#VibeCoding"),
    "ai_tools":    ("🧰", "#AITools"),
    "github":      ("🐙", "#GitHub"),
}
DEFAULT_LANG = "ru"              # язык бота и постов по умолчанию; переключается командой /lang

def env(name, default=None):
    v = os.environ.get(name)
    return v if v else default

GEMINI_IMAGE_MODEL = env("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")   # проверьте командой imagecheck
# ai = картинка из источника -> Gemini -> фирменная карточка | source = источник -> карточка | gemini | card = только карточка
# | pollinations (только явно: на бесплатном тарифе остаётся водяной знак) | off
IMAGE_MODE = env("IMAGE_MODE", "ai")
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-3.5-flash")        # имя подсказал сам Google в ответе 404; можно переопределить переменной репозитория
GROQ_MODEL = env("GROQ_MODEL", "openai/gpt-oss-120b")          # в списке моделей Groq; можно переопределить переменной репозитория
# Лимиты нейросетей: если все провайдеры отказали, а самый ранний лимит снимется не позже чем через LLM_MAX_WAIT секунд,
# бот ждёт и повторяет (один раз за вызов); за весь запуск ждёт не больше LLM_WAIT_BUDGET секунд.
LLM_MAX_WAIT = 120
LLM_WAIT_BUDGET = 600
UA = "AIDropBot/0.1"
