# Telegram GitHub Manager Bot

Control GitHub from Telegram. Multi-user, 4 languages (English, Hindi, Russian, Arabic), premium emoji, MongoDB storage.

## Features
- **Language picker** on first /start; every message and button follows the chosen language (change anytime from Home).
- **Multi-user:** anyone connects their own GitHub token (encrypted, per user).
- **Repositories:** list/search, create (with ZIP/files), files browser/edit/delete/upload, branches (create/delete), commits,
  README, star/fork, settings (rename, description, topics, visibility, archive, delete), collaborators, releases, ZIP download.
- **Issues & Pull requests:** list, view, create, comment, close/reopen, approve, merge (merge/squash/rebase).
- **Actions:** runs (re-run, cancel, delete), workflows (run, enable/disable).
- **Profile & social:** profile edit, followers/following, follow/unfollow, starred repos, user search, organizations, gists.
- **GitHub inbox:** unread notifications, mark read.
- **Copilot (organizations):** plan/billing summary, seats list, add/remove seats (needs `manage_billing:copilot`).
- **Notifications to Telegram:** inbox events (issues, PRs, mentions, review requests, CI, invitations), new followers/unfollows,
  new stars, new forks. Toggle each type; optionally notify your co-admins too.
- **Co-admins (per user):** Account -> Co-admins lets someone else operate *your* GitHub account via the bot
  (they cannot see the token or delete repositories). They pick it from Home -> Shared with me.
- **Bot admin panel** (`/admin`, English): stats, users, ban/allow, remove token, broadcast, Open/Closed access,
  add/remove bot admins, logger. `ADMIN_IDS` = owners; other admins live in MongoDB.
- **Logger group:** `/setlog` inside a group -> activity and errors are logged there (tokens are never logged).

## Setup
```bash
pip install -r requirements.txt
cp .env.example .env     # fill BOT_TOKEN, ADMIN_IDS, MONGODB_URI, ENCRYPTION_KEY
python bot.py
```

## MongoDB Atlas
Create a free M0 cluster -> database user -> Network Access `0.0.0.0/0` (Heroku IPs change) -> copy the connection string into `MONGODB_URI`.

## Heroku
```bash
heroku create my-gh-bot
heroku config:set BOT_TOKEN=xxxx ADMIN_IDS="111,222" MONGODB_URI="mongodb+srv://..."
heroku config:set ENCRYPTION_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
git init && git add . && git commit -m "init"
heroku git:remote -a my-gh-bot
git push heroku HEAD:main
heroku ps:scale web=0 worker=1
heroku logs --tail
```

## Token scopes
Classic: `repo`, `workflow`, `gist`, `notifications`, `user`, `read:org` (+ `delete_repo`, `manage_billing:copilot` when needed).
Fine-grained tokens work for repository features.

## Notes
- Notifications are polled (GitHub has no webhook for personal accounts). Default every 120 s, followers/stars/forks every ~6 min.
  GitHub's inbox does not include stars/follows, so those are detected by comparing counts.
- Personal Copilot subscriptions have no public API; only organization Copilot is managed here.
- Telegram bots can download files up to 20 MB. ZIP extract limit: 3000 files / 60 MB.
- The bot host technically holds encrypted tokens plus the key: tell users to grant minimal scopes.
- Premium emoji in messages need a bot with an extra Fragment username; otherwise normal emoji are shown. Set `BUTTON_ICONS=0` to disable button icons.
