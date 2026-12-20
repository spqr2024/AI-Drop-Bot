import test from "node:test";
import assert from "node:assert/strict";
import worker from "./worker.js";

function setup(ghOk = true) {
  const rows = new Map(), calls = [], settings = new Map();
  const DB = { prepare(sql) {
    let args = [];
    return {
      bind(...a) { args = a; return this; },
      async run() {
        if (sql.startsWith("INSERT OR IGNORE")) { if (rows.has(args[0])) return { meta: { changes: 0 } }; rows.set(args[0], args[1]); }
        if (sql.startsWith("DELETE")) (sql.includes("settings") ? settings : rows).delete(args[0]);
        if (sql.startsWith("INSERT OR REPLACE")) settings.set(args[0], args[1]);
        return { meta: { changes: 1 } };
      },
      async first() { return settings.has(args[0]) ? { value: settings.get(args[0]) } : null; },
      async all() { return { results: [...rows].sort((a, b) => a[0] - b[0]).map(([, body]) => ({ body })) }; },
    };
  } };
  globalThis.fetch = async (url, o) => { calls.push({ url, body: JSON.parse(o.body) });
    return { ok: url.includes("github") ? ghOk : true, json: async () => ({ ok: true, result: { message_id: 900 } }) }; };
  const env = { DB, OWNER_ID: "42", REPO: "o/r", BOT_TOKEN: "t", WEBHOOK_SECRET: "w", QUEUE_SECRET: "q", GH_PAT: "p" };
  const hook = (u, secret = "w") => worker.fetch(new Request("https://x/telegram", {
    method: "POST", headers: { "X-Telegram-Bot-Api-Secret-Token": secret }, body: JSON.stringify(u) }), env);
  const api = (path, body, secret = "q") => worker.fetch(new Request("https://x" + path, {
    method: body ? "POST" : "GET", headers: { Authorization: `Bearer ${secret}` }, body: body && JSON.stringify(body) }), env);
  return { rows, calls, settings, hook, api, env };
}
const msg = (id, chat = 42) => ({ update_id: id, message: { chat: { id: chat }, text: "/status" } });

test("секреты обязательны", async () => {
  const s = setup();
  assert.equal((await s.hook(msg(1), "bad")).status, 403);
  assert.equal((await s.api("/queue", null, "bad")).status, 403);
  assert.equal(s.rows.size, 0);
});
test("чужой чат игнорируется", async () => {
  const s = setup(); await s.hook(msg(1, 7));
  assert.equal(s.rows.size + s.calls.length, 0);
});
test("очередь, один запуск на апдейт, ack", async () => {
  const s = setup(); await s.hook(msg(2)); await s.hook(msg(2)); await s.hook(msg(1));
  assert.equal(s.calls.filter((c) => c.url.includes("github")).length, 2);
  assert.deepEqual(s.calls[0].body.inputs, { mode: "auto", dry_run: "false" });
  const q = await (await s.api("/queue")).json();
  assert.deepEqual(q.updates.map((u) => u.update_id), [1, 2]);
  await s.api("/ack", { ids: [1] });
  assert.deepEqual([...s.rows.keys()], [2]);
});
test("кнопка при сбое GitHub остаётся в очереди", async () => {
  const s = setup(false);
  await s.hook({ update_id: 5, callback_query: { id: "c", from: { id: 42 }, data: "pub:d1" } });
  assert.equal(s.rows.size, 1);
  assert.match(s.calls.at(-1).body.text, /не стартовал/);
});

test("язык ответа задаётся ботом через /lang", async () => {
  const s = setup();
  await s.hook(msg(1));
  assert.match(s.calls.at(-1).body.text, /Принял/);              // по умолчанию русский
  assert.equal((await s.api("/lang", { lang: "en" })).status, 200);
  await s.hook(msg(2));
  assert.match(s.calls.at(-1).body.text, /Got it/);
  assert.equal((await s.api("/lang", { lang: "xx" })).status, 400);
  assert.equal((await s.api("/lang", { lang: "en" }, "bad")).status, 403);
  await s.api("/lang", { lang: "ru" });
  await s.hook(msg(3));
  assert.match(s.calls.at(-1).body.text, /Принял/);
});

const methods = (s) => s.calls.filter((c) => c.url.includes("telegram")).map((c) => c.url.split("/").pop());
const reply = (id, text, to) => ({ update_id: id, message: { chat: { id: 42 }, text, reply_to_message: { message_id: to } } });

test("/new_post: меню сразу, без очереди и запуска Actions", async () => {
  const s = setup(); await s.hook(msg(1)); s.calls.length = 0;
  await s.hook({ update_id: 2, message: { chat: { id: 42 }, text: "/new_post" } });
  const m = s.calls.at(-1).body;
  assert.match(m.text, /Выбери тему/);
  assert.deepEqual(m.reply_markup.inline_keyboard[0].map((b) => b.callback_data), ["np:topic", "np:auto"]);
  assert.equal(s.calls.filter((c) => c.url.includes("github")).length, 0);
  assert.equal(s.rows.has(2), false);
});
test("меню /new_post на языке бота", async () => {
  const s = setup(); await s.api("/lang", { lang: "en" });
  await s.hook({ update_id: 2, message: { chat: { id: 42 }, text: "/new post" } });
  assert.match(s.calls.at(-1).body.text, /Post on demand/);
});
test("np:topic: просим тему, запоминаем сообщение-запрос, в очередь не кладём", async () => {
  const s = setup();
  await s.hook({ update_id: 3, callback_query: { id: "c", from: { id: 42 }, data: "np:topic", message: { message_id: 55 } } });
  assert.deepEqual(methods(s), ["answerCallbackQuery", "editMessageReplyMarkup", "sendMessage"]);
  assert.equal(s.calls.at(-1).body.reply_markup.force_reply, true);
  assert.equal(s.settings.get("np_prompt"), "900"); assert.equal(s.rows.size, 0);
});
test("ответ на запрос темы помечается np_topic и уходит в очередь; чужие ответы и команды — нет", async () => {
  const s = setup(); s.settings.set("np_prompt", "900");
  await s.hook(reply(4, "/status", 900)); await s.hook(reply(5, "не тот", 123));
  assert.equal(JSON.parse(s.rows.get(4)).np_topic, undefined); assert.equal(JSON.parse(s.rows.get(5)).np_topic, undefined);
  assert.equal(s.settings.get("np_prompt"), "900");
  await s.hook(reply(6, "агенты для кода", 900));
  assert.equal(JSON.parse(s.rows.get(6)).np_topic, true); assert.equal(s.settings.has("np_prompt"), false);
  await s.hook(reply(7, "ещё текст", 900)); assert.equal(JSON.parse(s.rows.get(7)).np_topic, undefined);   // запрос одноразовый
});
test("np:auto: кнопки меню убираются, апдейт уходит Python и запускается Actions", async () => {
  const s = setup();
  await s.hook({ update_id: 8, callback_query: { id: "c", from: { id: 42 }, data: "np:auto", message: { message_id: 56 } } });
  assert.ok(methods(s).includes("editMessageReplyMarkup")); assert.equal(s.rows.has(8), true);
  assert.equal(s.calls.filter((c) => c.url.includes("github")).length, 1);
});

test("укрепление: неверный JSON даёт 400, секрет той же длины не проходит, ids только числа", async () => {
  const s = setup();
  const raw = (path, body, headers) => worker.fetch(new Request("https://x" + path, { method: "POST", headers, body }), s.env);
  assert.equal((await raw("/telegram", "{not json", { "X-Telegram-Bot-Api-Secret-Token": "w" })).status, 400);   // не 500: Telegram не будет слать повторы
  assert.equal((await raw("/ack", "{not json", { Authorization: "Bearer q" })).status, 400);
  assert.equal((await raw("/lang", "{not json", { Authorization: "Bearer q" })).status, 400);
  assert.equal((await s.hook(msg(1), "v")).status, 403);                                                        // та же длина, другое значение
  assert.equal((await s.hook(msg(1), "ww")).status, 403);                                                       // другая длина
  assert.equal((await s.hook(msg(1), "w")).status, 200);
  assert.equal(s.rows.has(1), true);
  assert.equal((await s.api("/ack", { ids: ["1; DROP TABLE queue", null, 1.5, 1] })).status, 200);
  assert.equal(s.rows.size, 0);                                                                                 // удалён только целый id=1
});
