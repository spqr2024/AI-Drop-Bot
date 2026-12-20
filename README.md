# AI Drop Bot

**An autonomous Telegram publishing bot with a human in the loop.** It finds AI news and developer tools, writes posts with an LLM,
**fact-checks them in code before anything is published**, and sends a draft to the owner who publishes with one tap.
It runs entirely on free tiers (GitHub Actions, Cloudflare Workers, Groq and Gemini free plans) and has no server to maintain.

It powers a real Russian-language channel about AI tools and vibe coding, with an English mode.

![Architecture](docs/architecture.svg)

## What it does

- **Collects** from 25 RSS feeds, Hacker News and GitHub search; removes duplicates (by URL, by title similarity, and "same story from another site" via the LLM); balances sources so no feed crowds out the rest.
- **Scores** candidates with an LLM, keeps a pool, and writes at most two posts a day on a schedule (slots are idempotent: re-runs never double-post).
- **Writes** posts in rotating formats (short news, breakdown, list, how-to, before/after, ...), in Russian or English, with an image taken from the source, an AI image, or a generated brand card.
- **Checks facts in code first**: every number and Latin product name in the post must exist in the source text, the language must match, the caption must fit Telegram's limit, links must be alive. Only then does an LLM fact-check run.
- **Repairs itself**: style problems (too long, no emoji, wrong language, cliches) go through an automatic LLM rewrite pass before the owner ever sees the draft.
- **Roundups on demand**: "best MCP servers" reads several sources and produces a post with one link per item. Links are taken from the found materials by number, so the model cannot invent a URL.
- **Owner control from Telegram**: `/new_post` (own topic or the bot's pick), `/auto_post`, `/lang`, and buttons under every draft: **Publish, Edit, Rewrite, Translate**.
- **Survives free-tier limits**: two LLM providers with failover, per-provider cooldown, bounded waiting, and plain messages such as "Groq: rate limit, lifts around 14:32 (in 1 min 30 s)".
- **Diagnoses itself**: `selfcheck` runs a live health check of Telegram, webhook, queue, LLMs, sources, images, and real writing in two languages, and reports to the owner's chat.

## Try it in one command (no keys, no network)

```
pip install -r requirements.txt
python examples/demo.py
```

The demo runs the **production code path** with a scripted fake LLM. Sample output:

```
2. Guardrails: invented facts are rejected, style problems are repaired
   candidate 1: the model invents '10 times faster'.  candidate 2: the model forgets emoji.

   - rejected candidate cc48437fadc8: ["numbers not from the source: ['10', '10']", "names not from the source: ['Bar']"]
   - auto-repair pass 1: ['no emoji in the body: add 1–2 that fit the meaning, not in a row']

   Draft sent to the owner for approval (Telegram HTML):

   <b>🧰 Foo 2.0 runs without the cloud</b>
   
   Foo 2.0 is out 🚀
   • open-source coding agent
   • 3 new commands
   • supports Python and Rust
   
   🔗 <a href="https://acme.dev/changelog">Original source</a>
   
   #AIDrop #AITools

3. Roundup from several sources: links come from the materials, not from the model
   - topic search 'best MCP servers': queries ['mcp server'], found 4, rated 4, relevant 4
   <b>🐙 3 MCP servers for coding agents</b>
   
   Agents need hands, here are three 🔌
   
   • <a href="https://github.com/acme/tool1"><b>Tool1</b></a> — open-source MCP server with 3 tools for agents
   • <a href="https://github.com/acme/tool2"><b>Tool2</b></a> — open-source MCP server with 3 tools for agents
   • <a href="https://github.com/acme/tool3"><b>Tool3</b></a> — open-source MCP server with 3 tools for agents
   
   #AIDrop #GitHub

   kind=digest  every link is one of the found materials: True

4. Free-tier limits: the owner learns which LLM is down, why, and when to retry
   ⏳ The AI is unavailable right now.
   • Groq: rate limit reached, it should lift around 16:05 Kyiv time (in 1 min 35 s).
   • Gemini: the service is overloaded on the provider's side, recovery time unknown (usually a few minutes).
   Try /new_post again not before 16:05 Kyiv time.

==============================================================================
```

## How the bot stays responsive without a server

Telegram sends updates to a **Cloudflare Worker** (`worker/worker.js`), which verifies a secret, answers menus instantly, stores the update in a
**D1 queue**, and triggers the GitHub Actions workflow. The workflow drains the queue, handles each update, and acknowledges it only after handling.
State lives in `data/state.json`, committed by the workflow. Details and trade-offs: [docs/ENGINEERING.md](docs/ENGINEERING.md).

## Repository layout

| Path | What is there |
|---|---|
| `aidrop/collect.py` | RSS, Hacker News, GitHub collection, source balancing, topic search |
| `aidrop/pipeline.py` | scoring, writing prompts (ru/en), lint, auto-repair, fact checks, roundups, rendering |
| `aidrop/bot.py` | commands, draft buttons, edit/rewrite/translate flows, `/new_post` |
| `aidrop/llm.py`, `limits.py` | provider failover, cooldown, waiting, human-readable limit messages |
| `aidrop/inbox.py`, `worker/` | webhook queue client and the Cloudflare Worker |
| `aidrop/images.py` | source image, AI image, generated brand card (Pillow) |
| `aidrop/selfcheck.py` | live self-diagnostics |
| `tests/` | 250 offline tests (no network, no keys), including an end-to-end scenario with state round-trips |
| `examples/` | offline demo, example workflow, example state |

## Setup (summary)

1. Create a Telegram bot with @BotFather and make it an admin of your channel.
2. Add the secrets from [`.env.example`](.env.example) to your GitHub repository (Settings, Secrets and variables, Actions). Use a **private** repository: the workflow commits `data/state.json`.
3. Copy `examples/aidrop.workflow.yml` to `.github/workflows/aidrop.yml`, push, then run it from the Actions tab with `mode=selfcheck`.
4. Optional, for instant replies: deploy `worker/worker.js` to Cloudflare (D1 binding `DB`, variables in `worker/wrangler.toml.example`), then run the workflow with `mode=setwebhook`.
5. In Telegram send `/auto_post` for scheduled posts or `/new_post` for one right now.

Workflow modes: `auto`, `collect`, `publish`, `poll`, `preview`, `status`, `selfcheck`, `sourcescheck`, `llmcheck`, `telegramcheck`, `queuecheck`, `imagecheck`, `setwebhook`, `delwebhook`.

## Tests

```
python -m unittest discover -s tests      # 250 tests, offline
cd worker && node --test                   # 11 tests for the Worker
```

## What this project demonstrates

Python automation and API integration (Telegram Bot API, GitHub, Cloudflare Workers and D1), LLM pipelines with deterministic guardrails instead of blind trust,
resilient handling of rate limits and flaky providers, serverless architecture on free tiers, idempotent scheduled jobs, test-first handling of non-deterministic systems, and CI.

## Known limitations

- Prompts, log lines and code comments are in Russian: the channel is Russian-speaking. The bot has an English mode; the documentation and demo are in English.
- Automatic fact checking (numbers, names, language, links, LLM verification) reduces errors but does not replace the owner's review. That is why the final step is a human tap.
- Free LLM tiers are volatile (rate limits, overloads); the bot reports these rather than hiding them.

## License

MIT, see [LICENSE](LICENSE).
