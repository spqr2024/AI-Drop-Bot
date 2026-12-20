# Engineering notes

## Problem and constraints
A one-person channel needs a steady stream of accurate posts about fast-moving AI news and tools. Constraints that shaped the design:
zero hosting budget, no always-on server, free LLM tiers that rate-limit and fail, and a hard rule that **a wrong number must never reach the channel**.

## Key decisions

**GitHub Actions instead of a server.** Scheduled and on-demand runs cost nothing for a private repository within the free minutes.
The price is that nothing is "listening", so replies to the owner would be slow. That led to the next decision.

**Cloudflare Worker + D1 queue for responsiveness.** Telegram's webhook points at a Worker that authenticates the request (constant-time secret comparison),
answers menus instantly, stores the update in D1, and dispatches the workflow. The workflow drains the queue and acknowledges each update only after it was handled
(at-least-once delivery; an update offset in state makes a repeated delivery harmless). A pending workflow run can be replaced by a newer one, so the Worker always dispatches the
full `auto` mode, which also catches up scheduled slots, rather than a narrow "poll only" mode.

**State in git.** `state.json` (history, pool, drafts, offsets, run keys) is committed by the workflow. Run keys make slots idempotent; finished drafts are trimmed to keep the file small.

**Guardrails in code, then an LLM.** Cheap deterministic checks run first and short-circuit: caption length, language ratio, every number (including numbers written as words), every Latin product name, and link liveness.
The LLM fact-check runs only for posts that survived them. Style problems are routed to an automatic rewrite pass instead of rejecting the candidate.

**Roundups cannot invent links.** The model returns item numbers; the code maps them to the URLs of the materials it was given and rejects any URL not in that set.

**Free-tier resilience.** Two providers with ordered failover. A rate limit puts a provider on cooldown until the time it reports, instead of switching it off for the run;
if all providers are down and the earliest limit lifts within two minutes, the call waits once and retries (bounded per call and per run). Otherwise the owner gets a message naming each provider,
the reason (per-minute limit, daily limit, overload, bad key, network), and the earliest retry time in their time zone.

## Testing strategy
All 250 Python tests run offline: the LLM, Telegram and the web are replaced at module boundaries. Tests cover each guardrail, every button flow, the queue client, the Worker (11 Node tests with a fake D1),
and an end-to-end scenario that saves and reloads `state.json` between steps to catch serialization and lost-field bugs.
A live `selfcheck` mode complements the mocks by exercising real services from the production environment.

Bugs that this setup actually caught (kept as regression tests):
- the daily candidate list was truncated before scoring, so RSS feeds starved GitHub and Hacker News;
- GitHub topic search matched README text and ranked by stars, flooding results with unrelated giant repositories;
- the capitalised-word name check treated the first word after a bullet or emoji as a product name and rejected valid English posts;
- a source saying "five minutes" and a post saying "5 minutes" was flagged as an invented number;
- a roundup built from English sources came out in English until language was checked by the linter and repaired automatically;
- an instruction to "remove all emoji" was not recognised by the emoji-protection logic.

## Development process
The project was built iteratively by the owner together with AI coding assistants, driven by live feedback from a real Telegram channel.
The owner set requirements and architecture, reviewed behaviour in Telegram, and accepted changes only with tests passing. Test coverage and `selfcheck` exist precisely because LLM-written code and LLM output both need verification.

## Limitations and next steps
- Group "several sources are writing about this" into one story, and balance categories in scheduled posts.
- Reddit as a source (often blocked from cloud IP ranges, needs verification).
- Translate code comments and log lines to English.
- Optional: warn before limits are hit using provider rate-limit headers.
