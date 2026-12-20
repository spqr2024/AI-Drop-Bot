// AI Drop: webhook Telegram -> очередь D1 -> запуск GitHub Actions.
// Состояние бота живёт по-прежнему в data/state.json; здесь только очередь апдейтов.
// Переменные: OWNER_ID, REPO ("owner/name"). Секреты: BOT_TOKEN, WEBHOOK_SECRET, QUEUE_SECRET, GH_PAT. D1: DB.

const SCHEMAS = [
  "CREATE TABLE IF NOT EXISTS queue (update_id INTEGER PRIMARY KEY, body TEXT NOT NULL)",
  "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
];

// Язык ответов Worker совпадает с языком бота (/lang): Python присылает его в POST /lang при каждой смене.
// Тексты np* дублируют aidrop/i18n.py (np_choose, np_btn_*, np_ask_topic, np_placeholder): первые шаги /new_post Worker делает сам.
const TEXTS = {
  ru: { ok: "⏳ Принял, отвечу через 1–2 минуты", fail: "⚠️ Сохранил, но запуск не стартовал. Выполню при почасовом запуске",
        npChoose: "Пост по запросу. Выбери тему:", npTopic: "✍️ Своя тема", npAuto: "🎲 Выбери сам",
        npAsk: "✍️ Напиши тему поста (можно по-русски), например: «агенты для кода». Для подборки добавь слово «лучшие» или «топ»: «лучшие MCP-серверы».", npPlaceholder: "Тема поста" },
  en: { ok: "⏳ Got it, I'll reply in 1–2 minutes", fail: "⚠️ Saved, but the run did not start. I'll handle it at the next scheduled run",
        npChoose: "Post on demand. Choose a topic:", npTopic: "✍️ My topic", npAuto: "🎲 Pick for me",
        npAsk: "✍️ Send the topic of the post, e.g. “coding agents”. For a roundup add “best” or “top”: “best MCP servers”.", npPlaceholder: "Post topic" },
};
const getSetting = async (env, key) => (await env.DB.prepare("SELECT value FROM settings WHERE key = ?").bind(key).first())?.value ?? null;
const putSetting = (env, key, value) => env.DB.prepare("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)").bind(key, value).run();
const delSetting = (env, key) => env.DB.prepare("DELETE FROM settings WHERE key = ?").bind(key).run();
async function getLang(env) {
  const v = await getSetting(env, "lang");
  return TEXTS[v] ? v : "ru";
}

const tg = (env, method, payload) =>
  fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });

const tgJson = async (env, method, payload) => (await tg(env, method, payload)).json();
const removeKeyboard = (env, cb) => cb.message?.message_id
  ? tg(env, "editMessageReplyMarkup", { chat_id: env.OWNER_ID, message_id: cb.message.message_id, reply_markup: { inline_keyboard: [] } }).catch(() => {})
  : null;

// /new_post: меню и запрос темы не требуют Python, поэтому отвечаем сразу (без запуска Actions). Остальное уходит в очередь.
// Ответ владельца на запрос темы помечаем update.np_topic: Python по этой метке понимает, что это тема поста.
async function instant(env, update, T) {
  const cb = update.callback_query, msg = update.message, text = (msg?.text || "").trim();
  if (msg && /^\/new[ _]?post(@\w+)?$/i.test(text)) {
    await delSetting(env, "np_prompt");
    await tg(env, "sendMessage", { chat_id: env.OWNER_ID, text: T.npChoose, reply_markup: { inline_keyboard: [[
      { text: T.npTopic, callback_data: "np:topic" }, { text: T.npAuto, callback_data: "np:auto" }]] } });
    return true;
  }
  if (cb?.data === "np:topic") {
    await tg(env, "answerCallbackQuery", { callback_query_id: cb.id });
    await removeKeyboard(env, cb);
    const r = await tgJson(env, "sendMessage", { chat_id: env.OWNER_ID, text: T.npAsk,
      reply_markup: { force_reply: true, input_field_placeholder: T.npPlaceholder } });
    if (r.ok) await putSetting(env, "np_prompt", String(r.result.message_id));
    return true;
  }
  if (cb?.data === "np:auto") await removeKeyboard(env, cb);             // дальше в очередь: пост делает Python
  if (msg?.text && !text.startsWith("/") && msg.reply_to_message) {
    const pid = await getSetting(env, "np_prompt");
    if (pid && String(msg.reply_to_message.message_id) === pid) { update.np_topic = true; await delSetting(env, "np_prompt"); }
  }
  return false;
}

// Секреты сравниваем за постоянное время (без утечки по времени ответа).
const safeEqual = (a, b) => {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
};
const readJson = async (request) => { try { return await request.json(); } catch { return null; } };

// mode=auto, а не poll: GitHub держит только один ожидающий запуск в группе concurrency,
// и новый вытесняет старый. auto читает очередь и догоняет слоты, поэтому замена безопасна.
const dispatch = (env) =>
  fetch(`https://api.github.com/repos/${env.REPO}/actions/workflows/aidrop.yml/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GH_PAT}`, Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "aidrop-worker", "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref: "main", inputs: { mode: "auto", dry_run: "false" } }),
  });

async function onUpdate(env, update) {
  const cb = update.callback_query, msg = update.message;
  const from = cb ? cb.from?.id : msg?.chat?.id;
  if (String(from) !== String(env.OWNER_ID) || !Number.isInteger(update.update_id)) return; // чужих молча игнорируем

  const T = TEXTS[await getLang(env).catch(() => "ru")];
  try { if (await instant(env, update, T)) return; } catch { /* не вышло — пусть обработает Python через очередь */ }

  const res = await env.DB.prepare("INSERT OR IGNORE INTO queue (update_id, body) VALUES (?, ?)")
    .bind(update.update_id, JSON.stringify(update)).run();
  if (!res.meta.changes) return; // повторная доставка

  let started = false;
  try { started = (await dispatch(env)).ok; } catch { /* апдейт в очереди, заберёт почасовой запуск */ }
  const text = started ? T.ok : T.fail;
  try {
    if (cb) await tg(env, "answerCallbackQuery", { callback_query_id: cb.id, text });
    else await tg(env, "sendMessage", { chat_id: env.OWNER_ID, text });
  } catch { /* уведомление не критично */ }
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    const h = request.headers;
    const isTelegram = pathname === "/telegram" && request.method === "POST";
    const allowed = isTelegram
      ? env.WEBHOOK_SECRET && safeEqual(h.get("X-Telegram-Bot-Api-Secret-Token"), env.WEBHOOK_SECRET)
      : env.QUEUE_SECRET && safeEqual(h.get("Authorization"), `Bearer ${env.QUEUE_SECRET}`);
    if (!allowed) return new Response("forbidden", { status: 403 });

    for (const q of SCHEMAS) await env.DB.prepare(q).run();
    if (isTelegram) {
      const update = await readJson(request);
      if (!update) return new Response("bad json", { status: 400 });
      await onUpdate(env, update);
      return new Response("ok");
    }
    if (pathname === "/queue" && request.method === "GET") {
      const { results } = await env.DB.prepare("SELECT body FROM queue ORDER BY update_id LIMIT 50").all();
      return Response.json({ updates: results.map((r) => JSON.parse(r.body)) });
    }
    if (pathname === "/ack" && request.method === "POST") {
      const body = await readJson(request);
      if (!body) return new Response("bad json", { status: 400 });
      for (const id of (Array.isArray(body.ids) ? body.ids : []).filter(Number.isInteger).slice(0, 100)) await env.DB.prepare("DELETE FROM queue WHERE update_id = ?").bind(id).run();
      return Response.json({ ok: true });
    }
    if (pathname === "/lang" && request.method === "POST") {
      const lang = (await readJson(request))?.lang;
      if (!TEXTS[lang]) return new Response("bad lang", { status: 400 });
      await env.DB.prepare("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)").bind("lang", lang).run();
      return Response.json({ ok: true });
    }
    return new Response("not found", { status: 404 });
  },
};
