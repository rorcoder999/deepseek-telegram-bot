# DeepSeek × Telegram × Render

A mode-driven Telegram bot on DeepSeek V4, deployed as a single Render Web
Service in webhook mode with SQLite on a mounted Disk.

**Status: steps 1–5 of the build plan are complete and tested.** Streaming,
`/engine` `/effort` `/temp` `/pin` overrides, `/stats` and budget caps are the
next pass — see [Not built yet](#not-built-yet).

---

## The model that replaced "pick a model"

`deepseek-chat` and `deepseek-reasoner` were retired on 2026-07-24 with no
fallback. The live models are `deepseek-v4-flash` and `deepseek-v4-pro`, and the
axes that actually matter now are:

```
MODE (persona)  ×  ENGINE (flash | pro)  ×  THINKING (off | low | high | xhigh | max)
```

A mode bundles all three plus a memory depth, so `/mode aero` is one decision
instead of four. Two API behaviours shape the code:

- **Thinking is on by default.** Turning it off requires
  `extra_body={"thinking": {"type": "disabled"}}` — there is no "don't think" flag.
- **Sampling params are silently ignored in thinking mode.** No error is raised.
  So `Mode.temperature` is `None` on every thinking mode and the client simply
  does not send it. A test enforces this invariant
  (`tests/test_modes.py::test_temperature_is_none_exactly_when_thinking_is_on`).

## Modes

| `/mode` | Label | Engine | Thinking | Temp | Memory |
|---|---|---|---|---|---|
| `chat` | 💬 General Chat | flash | off | 1.3 | 12 turns |
| `reason` | 🧠 Deep Reason | pro | high | — | 6 turns |
| `code` | 👨‍💻 Code | flash | low | — | 10 turns |
| `quickcode` | ⚡ Quick Code | flash | off | 0.0 | 6 turns |
| `study` | 📚 Study Tutor | flash | low | — | 12 turns |
| `aero` | 🚀 Aerospace | pro | high | — | 10 turns |
| `translate` | 🌐 Translate | flash | off | 1.3 | stateless |
| `summarize` | 📝 Summarize | flash | off | 1.0 | stateless |
| `creative` | ✨ Creative | flash | off | 1.5 | 12 turns |
| `custom` | 🔧 Custom | flash | off | 1.0 | 12 turns |

Three ways to switch, all landing on the same setter:

1. `/mode` — inline keyboard, two columns, current mode marked `●`
2. `/mode code` — direct, no keyboard round-trip
3. the reply header (`🚀 Aerospace · pro · think:high`) tells you what answered
   you; toggle it with `/header`

**History is keyed by (user, mode).** Switching from Aerospace to Creative does
not drag orbital mechanics into a poem. On a keyboard switch you get an explicit
**Keep context / Fresh start** choice rather than a silent assumption.

## Commands

| Command | Does |
|---|---|
| `/mode` | inline keyboard |
| `/mode <key>` | switch directly |
| `/reset` | clear this mode's history |
| `/reset all` | clear every mode's history |
| `/settings` | show the active engine, thinking level, memory, stored turns |
| `/header` | toggle the reply header |
| `/sysprompt <text>` | set your own prompt (applies in `custom` mode); `/sysprompt clear` removes it |
| `/id` | your Telegram user id — you need this for the allowlist |
| `/help` | everything |

---

## Local run

```bash
python -m venv .venv && .venv/Scripts/activate
pip install -r requirements-dev.txt
cp .env.example .env    # then fill it in
pytest
```

For a local webhook you need a public URL — run `ngrok http 8000` and set
`PUBLIC_BASE_URL` to the https address it prints:

```bash
uvicorn app.main:app --reload --port 8000
```

Without `PUBLIC_BASE_URL` (or Render's `RENDER_EXTERNAL_URL`) the service still
boots and serves `/healthz`, but logs a loud error and ignores Telegram — that is
deliberate, so a misconfigured deploy is visible rather than mysterious.

## Deploy to Render

1. Push this repo to GitHub.
2. Render → **New → Blueprint** → point at the repo. `render.yaml` declares a
   Web Service with a 1 GB Disk at `/var/data` and health check `/healthz`.
3. Set the five secret env vars in the dashboard (they are `sync: false` in the
   blueprint, so Render prompts for them):

   | Var | Where from |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | @BotFather → `/newbot` |
   | `DEEPSEEK_API_KEY` | platform.deepseek.com → API keys |
   | `WEBHOOK_SECRET` | `openssl rand -hex 24` |
   | `ALLOWED_USER_IDS` | your id from `/id`, comma-separated |
   | `ADMIN_USER_ID` | your id |

4. Deploy. On startup the app calls `setWebhook` itself — nothing to register by
   hand. Confirm with:

```bash
curl -s https://<service>.onrender.com/healthz
```

`{"status":"ok","webhook":true}` means Telegram is wired up. `"webhook":false`
means `setWebhook` failed — check the logs; the service stays up precisely so
you can read them.

### Webhook security

The secret appears in **two** places: the URL path and the
`X-Telegram-Bot-Api-Secret-Token` header. Render logs full request URLs, so the
path alone is not a secret you can rely on. Mismatch on either → 403.

Anything that gets past the secret always returns **200**, even for junk
payloads. A non-2xx makes Telegram retry the same update forever.

### The `ALLOWED_USER_IDS` default

Empty means **open to anyone who finds the bot**, and they spend your API
balance. Send `/id` to your bot, put the number in `ALLOWED_USER_IDS`, redeploy.
Rejected users get one flat line — the bot never hints at who is on the list.

### Persistence

`render.yaml` uses `plan: starter` because **a Disk requires a paid instance**.
On the free plan the mount is rejected, and the app falls back to a temp file and
logs a banner warning that history dies on every restart. It will run; it just
forgets. Free tier also spins down after ~15 min idle — Telegram retries the
webhook so nothing is lost, but the first reply after idle takes 30–60 s.

---

## Cost

Flash, thinking off, ~800 in / ~500 out: **~$0.00025 per message**, about 4,000
messages per dollar.

Pro at `max` effort is a different animal. Reasoning tokens bill as output at
$0.87/1M and a hard problem can emit tens of thousands, so a single query can
plausibly run $0.02–0.10. Every call is already written to `usage_log` with token
counts and computed cost — `/stats` reads that table in the next pass.

Peak pricing (2× during 09:00–12:00 and 14:00–18:00 Beijing = 06:30–09:30 and
11:30–15:30 IST) is announced but not live. `PEAK_PRICING_ENABLED=false` flips it
on as a config change, not a code change.

## Layout

```
app/
├── main.py          FastAPI app, lifespan, webhook route, /healthz
├── config.py        pydantic-settings; validates at boot, fails fast
├── modes.py         MODE_REGISTRY — the heart of the bot
├── llm.py           DeepSeek client: retries, usage accounting, pricing
├── db.py            aiosqlite schema + repo functions
├── memory.py        per-user/per-mode context assembly + trimming
├── telegram_fmt.py  markdown→HTML, 4096 chunking, code-fence-safe splits
├── ratelimit.py     per-user token bucket
└── handlers/        access, commands, callbacks, chat, errors
```

`telegram_fmt.py` is the part most likely to bite, so it is the most heavily
tested. The design: parse markdown into blocks, split blocks until each renders
under the limit, *then* render. Rendering last means every chunk is
independently well-formed HTML — you can never cut a tag in half. A code block
too long for one message becomes several **complete** fences, never a torn one.
Fragments of a hard-split line are emitted as their own messages so no separator
characters are injected into the user's content.

If Telegram still rejects the HTML, the reply is resent as plain text. A
formatting bug must never eat an answer.

## Failure handling

| Source | Failure | Behaviour |
|---|---|---|
| DeepSeek | 402 no balance | user sees "temporarily unavailable"; admin gets the real reason |
| DeepSeek | 429 / 5xx | 3 attempts, exponential backoff with jitter |
| DeepSeek | timeout | 120 s cap; a "still thinking…" notice appears at 20 s and is deleted on completion |
| Telegram | > 4096 chars | split on block boundaries, never inside a fence |
| Telegram | HTML parse error | resend as plain text |
| Telegram | "message is not modified" | caught and ignored |
| Bot | unauthorized user | one flat decline, allowlist never echoed |
| Bot | flooding | per-user token bucket (4 burst, 12/min) |

`sendChatAction("typing")` is refreshed every 4 s while generating — Telegram
expires it after ~5 s, and long pro calls look dead without it.

## Not built yet

Steps 6–10 of the plan, each independently additive:

- streaming with throttled edits (≥1.2 s and >60 new chars per edit)
- `/engine`, `/effort`, `/temp`, `/pin` overrides — the DB columns and the
  "unpinned overrides die on mode switch" logic are already in place and tested,
  only the commands are missing
- `/stats` over `usage_log`, per-user daily budget cap, admin broadcast
- `show_reasoning` display of `reasoning_content` (deliberately never stored —
  the API discards it on replay in the no-tool-call path, so persisting it would
  inflate every later prompt for nothing)
- cron keep-alive: point cron-job.org or UptimeRobot at `/healthz` every 10 min

## Tests

```bash
pytest -q
```

79 tests: markdown/HTML rendering and chunk-boundary safety, mode registry
invariants, pricing maths, per-mode history isolation and trimming, and webhook
auth including the junk-payload path.
