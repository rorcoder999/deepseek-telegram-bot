# DeepSeek × Telegram × Render

A mode-driven Telegram bot on DeepSeek V4, deployed as a single Render Web
Service in webhook mode with SQLite on a mounted Disk.

**Status: all ten build steps are complete.** 140 tests, no known gaps.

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
| `/mode` · `/mode <key>` | inline keyboard, or switch directly |
| `/reset` · `/reset all` | clear this mode's history, or every mode's |
| `/settings` | the active engine, thinking level, memory, spend |
| `/stats` | token spend today and over 7 days, broken down by model |
| `/engine` | ⚡ Flash or 🔬 Pro |
| `/effort` | Off / Low / High / XHigh / Max |
| `/temp <0.0–2.0>` | sampling temperature — refused while thinking is on |
| `/pin` | keep overrides across mode switches |
| `/clear` | drop all overrides |
| `/stream` | toggle live-updating replies |
| `/reasoning` | toggle the collapsed chain-of-thought block |
| `/header` | toggle the reply header |
| `/sysprompt <text>` | your own prompt (`custom` mode); `/sysprompt clear` removes it |
| `/broadcast <text>` | admin only, with a confirm step |
| `/id` | your Telegram user id — you need this for the allowlist |
| `/help` | everything |

### Overrides and why they expire

An override changes one axis without leaving the mode. They are **dropped on a
mode switch** unless you `/pin` them — that rule is enforced in `set_mode`'s SQL,
not in Python, so no code path can bypass it. Without it you get silent state
bleed: someone sets `max` effort in Deep Reason, forgets, switches to Chat, and
burns pro-tier reasoning tokens on "hey".

When an override is active the reply header gains a `✎`, so an unusual bill
always has a visible cause.

`/temp` is **refused** while thinking is on, with an explanation, rather than
accepted and quietly discarded by the API. And when `/effort off` lands on a mode
that never had a temperature of its own (Deep Reason), resolution falls back to
1.0 rather than sending nothing.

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

   **Use Blueprint, not New → Web Service.** The Web Service flow ignores
   `render.yaml` entirely — it prompts for a start command and creates the
   service with *no* env vars, so the first boot dies on `Field required` for
   the three required secrets. If you go that route you must set all fourteen
   variables, the disk, `healthCheckPath`, and `PYTHON_VERSION` by hand.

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
The Disk mounts at `/var/data` and `DB_PATH` points into it, so the SQLite file
survives restarts and redeploys. The two values must agree; if `DB_PATH` points
somewhere the Disk isn't, you get a working bot with amnesia and no error.

### Running on the free tier

Free works. You give up durable storage, and that costs more than just chat
history. Three changes:

1. **Delete the `disk:` block** from `render.yaml` (or don't add a disk, if you
   created the service by hand). Free instances reject the mount.
2. **Set `DB_PATH=/tmp/bot.db`.** Leaving it at `/var/data/bot.db` is ambiguous:
   depending on container permissions the app either creates a plain ephemeral
   directory there and says nothing, or fails the write probe in
   `resolve_db_path` and falls back to a temp file with a loud banner. Same
   outcome, but only one of them tells you. `/tmp` is honest.
3. **Keep `ALLOWED_USER_IDS` set.** See below for why it matters more here.

**Everything in SQLite resets on each restart, redeploy and spin-down** — not
just history. `user_state` and `usage_log` are in the same file, so mode
selection, pinned overrides, `/stream` and `/header` toggles, and `/stats` all
go back to defaults.

The consequence worth understanding: **`DAILY_BUDGET_USD` is computed from
`usage_log`**, so a wipe re-arms the cap at zero. Across several cold starts a
user can spend past the daily ceiling. On the free tier the allowlist — not the
budget — is your real spend protection.

Free also spins down after ~15 min idle. Telegram retries the webhook so nothing
is lost, but the first reply after idle takes 30–60 s. See
[Keeping it awake](#keeping-it-awake) — and note it burns ~730 of the 750 free
instance-hours per month.

Moving to Starter later is a config change, not a code change: add the disk, set
`DB_PATH` back to `/var/data/bot.db`.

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
| Telegram | edit flood control | `RetryAfter` honoured, next tick carries the text |
| Bot | unauthorized user | one flat decline, allowlist never echoed |
| Bot | flooding | per-user token bucket (4 burst, 12/min) |
| Bot | daily budget hit | refused with the number and the reset time |

`sendChatAction("typing")` is refreshed every 4 s while generating — Telegram
expires it after ~5 s, and long pro calls look dead without it.

## Streaming

Replies update live in one message. Edits are throttled on **both** axes — at
least 1.2 s apart *and* at least 60 new characters. Time alone is not enough: a
slow trickle would still burn an edit per token and hit flood control.

When a reply outgrows 4096 characters mid-stream the current message is frozen
and a new one opens. If the cut lands inside a code fence, the fence is **closed
in the finished message and reopened in the next** — otherwise Telegram renders
the orphaned half as literal backticks. `split_for_stream` binary-searches for
the largest prefix that fits, then backs off to a paragraph or line boundary
within the last 25%, so cuts land somewhere sensible instead of wherever the
first boundary happened to be.

On thinking modes, `reasoning_content` streams into the placeholder as a live
`💭` preview and is replaced the moment real content starts. With `/reasoning`
on, the finished reply carries it as a collapsed `<blockquote expandable>`.
It is **never written to history** — the API discards it on replay in the
no-tool-call path, so storing it would inflate every later prompt for nothing.

`/stream` turns all of this off per user; `STREAM_ENABLED=false` turns it off
service-wide.

## Budget

`DAILY_BUDGET_USD` (default 1.0) is a per-user ceiling on `usage_log` spend,
checked before each call and reset at 00:00 UTC. Set 0 to disable. `/stats` shows
what is left.

This exists because pro at `max` effort is genuinely dangerous: reasoning tokens
bill as output, and an unattended loop can spend real money in minutes.

The ceiling is only as durable as the database. On a deployment without a
mounted Disk, `usage_log` is wiped on every restart and the cap re-arms at zero —
see [Running on the free tier](#running-on-the-free-tier). Durable storage is
what makes this a real limit rather than a best-effort one.

## Keeping it awake

Free instances spin down after ~15 min idle, and the first message back takes
30–60 s. Telegram retries the webhook so nothing is lost, but the reply feels
broken. Point a free external cron at the health endpoint every 10 minutes:

```
https://<service>.onrender.com/healthz
```

cron-job.org or UptimeRobot both do this. Note the arithmetic: an always-on
service burns ~730 of the 750 free instance-hours per month, so this works for
exactly one service with no headroom for a second.

`LOG_FORMAT=json` emits one JSON object per line, which makes Render's log search
usable — `render.yaml` sets it by default.

## Tests

```bash
pytest -q
```

140 tests. The suite is isolated from `.env`: `conftest.py` populates the
environment itself and disables `env_file`, so results never depend on which
token happens to be sitting in a local file.

Coverage concentrates on the parts that break in production rather than the
parts that are easy to test:

| File | What it pins down |
|---|---|
| `test_telegram_fmt.py` | escaping, chunk boundaries, fences never torn, no content lost |
| `test_stream_split.py` | mid-stream splits close and reopen fences, splitting always makes progress |
| `test_streaming_flow.py` | the edit loop end to end against a fake client — throttling, spill into new messages, reasoning preview |
| `test_overrides.py` | thinking is never paired with a temperature, on any mode, under any override |
| `test_config.py` | every way a bad env var can stop the service booting |
| `test_db.py` | per-mode history isolation, trimming, pinned vs unpinned overrides |
| `test_usage.py` | spend windows, per-user isolation, column allowlisting |
| `test_webhook.py` | both secrets, and that junk payloads still return 200 |
