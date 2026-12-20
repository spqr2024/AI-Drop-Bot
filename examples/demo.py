"""Offline demo of the real pipeline with a scripted fake LLM: no network, no API keys, no Telegram.

    python examples/demo.py

What it shows (all of it is the production code path; only the LLM and the web are replaced by stubs):
  1. candidate scoring
  2. fact-check guardrails: a post with an invented number is rejected, a post without emoji is repaired automatically
  3. a multi-source roundup ("best MCP servers") whose links come from the found materials, never from the model
  4. what the owner sees when the free-tier LLM quota is exhausted
  5. the Telegram buttons under every draft
"""
import os, re, sys, logging, datetime as dt
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from aidrop import collect as CO, pipeline as P, main as M, llm, limits, bot

class Decisions(logging.Handler):
    """Print the pipeline's own decision messages in English. (Log lines and code comments in the source are Russian: the channel is Russian-speaking.)"""
    RULES = [(re.compile(r"^отклонено (\w+): (.*)$"), "rejected candidate {0}: {1}"),
             (re.compile(r"^текст требует правки \(попытка (\d)\): (.*)$"), "auto-repair pass {0}: {1}"),
             (re.compile(r"^тема «(.*)»: запросы (.*), найдено (\d+), оценено (\w+), подходящих (\d+), лучшая (.*)$"), "topic search '{0}': queries {1}, found {2}, rated {3}, relevant {4}")]
    def emit(self, record):
        if record.name != "main" or record.levelno != logging.INFO: return
        for rx, fmt in self.RULES:
            if m := rx.match(record.getMessage()): print("   - " + fmt.format(*m.groups())); return
logging.getLogger().addHandler(Decisions()); logging.getLogger().setLevel(logging.INFO)

NOW = dt.datetime.now(dt.timezone.utc)
def item(title, url, source="Blog", pts=0, kind="news", cat="ai_tools", score=9):
    return {**CO.mk(title, url, source, NOW, "summary", pts, kind), "category": cat, "score": score}
def state(pool): return {"published": [], "pool": pool, "runs": {}, "alerts": {}, "lang": "en"}
def show(title): print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")
def indent(text): return "   " + text.replace("\n", "\n   ")

SOURCE = ("Acme released Foo 2.0, an open-source coding agent that runs locally and needs no cloud account. The release adds 3 new commands, "
          "supports Python and Rust, and keeps all project files on the developer's machine. Maintainers say setup takes about five minutes. " * 2)

# 1 ------------------------------------------------------------------ scoring
show("1. LLM scoring decides what is worth a post")
cands = [item("Acme releases Foo 2.0", "https://acme.dev/foo", "Acme Blog"), item("Funding round for BarCorp", "https://bar.dev/round", "News")]
scores = lambda prompt: {"items": [{"id": cands[0]["id"], "score": 9, "category": "ai_tools"}, {"id": cands[1]["id"], "score": 3, "category": "ai_news"}]}
for c in P.score(cands, scores): print(f"   score {c['score']:>4}   {c['category']:<10} {c['title']}")

# 2 ------------------------------------------------------------------ guardrails
show("2. Guardrails: invented facts are rejected, style problems are repaired")
INVENTED = {"headline": "Foo 2.0 is 10x faster", "body": "Foo 2.0 is out 🚀\n• open-source coding agent\n• runs 10 times faster than Bar\n• supports Python and Rust"}
NO_EMOJI = {"headline": "Foo 2.0 runs without the cloud", "body": "Foo 2.0 is out\n• open-source coding agent\n• 3 new commands\n• supports Python and Rust"}
REPAIRED = {"headline": "Foo 2.0 runs without the cloud", "body": "Foo 2.0 is out 🚀\n• open-source coding agent\n• 3 new commands\n• supports Python and Rust"}
writes = [INVENTED, NO_EMOJI]                                   # what the "model" answers to the first and second writing request
def post_llm(prompt):
    if "fact-checker" in prompt: return {"supported": True}     # LLM fact-check step
    if "OWNER REQUEST" in prompt: return REPAIRED               # auto-repair pass
    return writes.pop(0)
pool = [item("Acme releases Foo 2.0", "https://acme.dev/foo", "Acme Blog"), item("Foo 2.0 changelog", "https://acme.dev/changelog", "Acme Blog", score=8)]
print("   candidate 1: the model invents '10 times faster'.  candidate 2: the model forgets emoji.\n")
built = M.build_post(state(pool), "2026-01-01", ask=post_llm, fetch=lambda it: SOURCE, link_check=lambda u: True, cap=False)
print("\n   Draft sent to the owner for approval (Telegram HTML):\n")
print(indent(P.render(built["fields"], built["cand"])))

# 3 ------------------------------------------------------------------ roundup
show("3. Roundup from several sources: links come from the materials, not from the model")
tools = [item(f"Tool{n} server", f"https://github.com/acme/tool{n}", "GitHub", 300, "github", "github") for n in (1, 2, 3, 4)]
texts = {c["id"]: f"{c['title']} is an open-source MCP server with 3 tools for coding agents. " * 8 for c in tools}
def roundup_llm(prompt):
    if "search queries" in prompt or "поисковых запроса" in prompt: return {"queries": ["mcp server"]}
    if "relevance" in prompt: return {"items": [{"id": c["id"], "relevance": 9, "category": "github"} for c in tools]}
    if "ROUNDUP" in prompt:
        return {"headline": "3 MCP servers for coding agents", "intro": "Agents need hands, here are three 🔌",
                "items": [{"n": n, "name": f"Tool{n}", "fact": "open-source MCP server with 3 tools for agents"} for n in (1, 2, 3)],
                "card_text": "Three MCP servers", "image_prompt": "a robot hand plugging cables into a rack, isometric style"}
    return {"supported": True}
digest = M.build_topic_post(state([]), "2026-01-01", "best MCP servers", ask=roundup_llm, fetch=lambda it: texts[it["id"]],
                            link_check=lambda u: True, search=lambda q, t=None: tools)
print(indent(P.render(digest["fields"], digest["cand"])))
print(f"\n   kind={digest['cand']['kind']}  every link is one of the found materials: {all(u in digest['cand']['urls'] for u in P.link_urls(digest['fields']['body']))}")

# 4 ------------------------------------------------------------------ limits
show("4. Free-tier limits: the owner learns which LLM is down, why, and when to retry")
err = llm.LLMError("all providers failed", [
    {"provider": "groq", "model": "gpt-oss-120b", "kind": "rate", "code": 429, "until": NOW + dt.timedelta(seconds=95), "err": None},
    {"provider": "gemini", "model": "gemini-2.5-flash", "kind": "overload", "code": 503, "until": None, "err": None}])
print(indent(limits.message(err, "en", "llm_again_np")))

# 5 ------------------------------------------------------------------ buttons
show("5. The Telegram buttons under every draft")
for row in bot.keyboard("d1", "en", "en")["inline_keyboard"]: print("   [ " + "  |  ".join(b["text"] for b in row) + " ]")
print("\nEvery step above ran offline on the production code. See tests/ for 250 more scenarios.")
