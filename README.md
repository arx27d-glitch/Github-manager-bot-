# Telegram GitHub Manager Bot

Run your whole GitHub account from Telegram: with buttons, with `/commands`, or just by **telling the AI agent what you want**.
Multi-user, 4 languages (English, Hindi, Russian, Arabic), MongoDB storage, encrypted tokens.

## AI agent: say it, it does it

Write a normal message (any language, Hinglish works) and the agent runs the GitHub actions for you.

```
notes naam ka private repo bana do, README bhi daal dena
my-app ke saare open issues dikhao aur #4 close kar do
my-bot repo ki files arrange karo: handlers/ utils/ tests/ folders me, README aur .gitignore bhi add karo
fork torvalds/linux, star it, and tell me its default branch
CI ka last failed run dobara chalao
```

What it can do (58 tools): repositories (create, rename, describe, topics, visibility, archive, fork, star, delete), files
(read, write, move, delete, whole-repo tree, **many changes in one commit**), branches, commits, releases, collaborators,
issues, pull requests (create, review, merge), GitHub Actions (runs, re-run, cancel, trigger, enable/disable), gists,
inbox, profile, followers, organizations.

### Safety model

| What | How it is protected |
|---|---|
| Delete, merge, invite or remove people, make a repo public | The bot **always asks you with Yes / No buttons** first (`danger` tools). |
| Text written by other people (files, README, issues, PRs, comments) | Treated as data. After the AI reads any of it, **every change needs a tap**, so hidden instructions cannot silently change your account. |
| Co-admins | Cannot delete repositories, not even through the AI. |
| Secrets | Tokens and keys are redacted before text reaches the AI. The AI cannot read `.env` / `*.pem` / `*.key` files and refuses to commit anything that looks like a token. |
| Cost / loops | `AI_DAILY_LIMIT` per user, `AI_MAX_STEPS` model calls per request. |
| Audit | Every change the AI makes is listed under its answer and sent to the logger group. |

Tune it with `AI_CONFIRM` = `auto` (default), `always` or `danger`.

## Commands (work without an AI key)

| Command | Does |
|---|---|
| `/ai <request>` | Ask the AI agent (plain text messages work too) |
| `/repos [text]` | List / filter your repositories |
| `/new name [public] [description]` | Create a repository (private by default) |
| `/tree repo` · `/files repo [path]` · `/readme repo` | Browse a repository |
| `/issues repo [closed]` · `/issue repo title` | List / open issues |
| `/prs repo [closed]` · `/branches repo` · `/commits repo [branch]` | Pull requests, branches, commits |
| `/runs repo` | Latest GitHub Actions runs |
| `/star` · `/unstar` · `/fork` · `/delete repo` | Repository actions (`/delete` asks to confirm) |
| `/me` · `/search text` · `/inbox` | Account, public search, notifications |
| `/start` `/menu` `/cancel` `/help` | Menu, cancel, help |

`repo` can be `owner/name` or just `name` for your own repositories.

## Features (buttons)
- **Language picker** on first `/start`; every message and button follows the chosen language.
- **Multi-user:** anyone connects their own GitHub token (encrypted, per user).
- **Repositories:** list/search, create (with ZIP/files), files browser/edit/delete/upload, branches, commits,
  README, star/fork, settings (rename, description, topics, visibility, archive, delete), collaborators, releases, ZIP download.
- **Issues & Pull requests:** list, view, create, comment, close/reopen, approve, merge (merge/squash/rebase).
- **Actions:** runs (re-run, cancel, delete), workflows (run, enable/disable).
- **Profile & social:** profile edit, followers/following, follow/unfollow, starred repos, user search, organizations, gists.
- **AI helpers on files and PRs:** explain a file, find bugs, review a pull request.
- **GitHub inbox:** unread notifications, mark read.
- **Copilot (organizations):** plan/billing summary, seats list, add/remove seats (needs `manage_billing:copilot`).
- **Notifications to Telegram:** issues, PRs, mentions, review requests, CI, invitations, new followers/unfollows, stars, forks.
- **Co-admins (per user):** let someone else operate *your* GitHub account via the bot (they cannot see the token or delete repositories).
- **Bot admin panel** (`/admin`): stats, users, ban/allow, remove token, broadcast, Open/Closed access, bot admins, logger.
- **Logger group:** `/setlog` inside a group; activity and errors are logged there (tokens are never logged).

## Project structure

```
bot.py                  entry point (python bot.py)
ghbot/
  main.py               dispatcher setup, routers, bot command menu
  core.py               UI toolkit: keyboards, paging, access middleware, text-input framework
  github_api.py         async GitHub REST client (rate-limit aware, atomic multi-file commits)
  storage.py            MongoDB: encrypted tokens, profiles, admins, settings
  notifier.py           background polling -> Telegram notifications
  logger.py  emoji.py  i18n.py
  locales/              en.py hi.py ru.py ar.py  (UI strings)
  handlers/             one module per feature area
    account.py repos.py issues.py actions.py social.py copilot.py notify.py admin.py
    ai.py               AI chat entry, explain file, find bugs, PR review
    agent.py            AI agent: runs requests, confirmation buttons, plain-text catch-all
    commands.py         slash commands
    ai_common.py        daily limit, busy flag, message splitting
  agent/                the AI agent itself (no Telegram imports, fully unit-tested)
    tools.py            58 GitHub tools with read / write / danger levels
    runner.py           tool-calling loop, pause/resume for confirmations, prompt-injection guard
    safety.py           secret redaction, secret-path rules
    cmdspec.py          slash command table and parsers
    render.py           tool result -> plain text
tests/                  pytest suite (works without aiogram / MongoDB installed)
.github/workflows/      CI: compile + tests
```

Adding a tool for the AI (and for commands) is one decorated function in `ghbot/agent/tools.py`:

```python
@tool("star_repo", "Star a repository.", {"repo": REPO}, level=WRITE)
async def star_repo(c, a):
    await c.gh.star(_repo(c, a))
    return {"ok": True}
```

## Setup
```bash
pip install -r requirements.txt
cp .env.example .env     # fill BOT_TOKEN, ADMIN_IDS, MONGODB_URI, ENCRYPTION_KEY (+ AI_* for the agent)
python bot.py
```

**AI provider:** any OpenAI-compatible `/chat/completions` API that supports tool (function) calling. Set `AI_API_KEY`,
`AI_MODEL` and, for non-OpenAI providers, `AI_BASE_URL`. Without a key the buttons and `/commands` still work.

### MongoDB Atlas
Create a free M0 cluster -> database user -> Network Access `0.0.0.0/0` (Heroku IPs change) -> copy the connection string into `MONGODB_URI`.

### Heroku
```bash
heroku create my-gh-bot
heroku config:set BOT_TOKEN=xxxx ADMIN_IDS="111,222" MONGODB_URI="mongodb+srv://..."
heroku config:set ENCRYPTION_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
heroku config:set AI_API_KEY=sk-... AI_MODEL=your-model      # optional, enables the AI agent
git init && git add . && git commit -m "init"
heroku git:remote -a my-gh-bot
git push heroku HEAD:main
heroku ps:scale web=0 worker=1
heroku logs --tail
```

### Tests
```bash
pip install -r requirements-dev.txt
python -m pytest
```

## Token scopes
Classic: `repo`, `workflow`, `gist`, `notifications`, `user`, `read:org` (+ `delete_repo`, `manage_billing:copilot` when needed).
Fine-grained tokens work for repository features.

## Notes
- Notifications are polled (GitHub has no webhook for personal accounts). Default every 120 s, followers/stars/forks every ~6 min.
- Personal Copilot subscriptions have no public API; only organization Copilot is managed here.
- Telegram bots can download files up to 20 MB. ZIP extract limit: 3000 files / 60 MB.
- The AI sends your messages, and the GitHub data it reads, to the AI provider you configured. Tell users not to paste secrets.
- The bot host technically holds encrypted tokens plus the key: tell users to grant minimal scopes.
- Premium emoji in messages need a bot with an extra Fragment username; otherwise normal emoji are shown. Set `BUTTON_ICONS=0` to disable button icons.
