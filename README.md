# Telegram GitHub Manager Bot

Telegram se GitHub control karo: repo banao, zip/files upload karo, purane repos edit karo.

## Features
- **Multi-user:** koi bhi apna GitHub token attach karke *apna* account control kare (token encrypted, per-user)
- Repos list/info, branches, commits, file browser, edit/download/delete, ZIP upload (merge ya replace), repo ZIP download
- Rename, description, public/private, repo delete (naam type karke confirm)
- **Admin Panel** (`/admin`): stats, users list/search, ban/unban, allow-list, user ka token remove, broadcast, Open/Closed access
- **Admins add/remove** panel se. `ADMIN_IDS` = owners (remove nahi hote); baaki admins MongoDB mein
- **Logger group:** group mein `/setlog` bhejo -> naye users, login/logout, repo create/delete/rename, uploads, edits, admin actions, errors wahan aayenge (token kabhi nahi)
- **MongoDB** storage (Atlas), premium emoji (messages + button icons) with auto fallback

## Setup (local)
```bash
pip install -r requirements.txt
cp .env.example .env     # BOT_TOKEN, ADMIN_IDS, MONGODB_URI, ENCRYPTION_KEY bharo
python bot.py
```

## MongoDB Atlas
1. atlas.mongodb.com -> free M0 cluster -> Database user banao.
2. Network Access -> **0.0.0.0/0** allow (Heroku ke IP badalte rehte hain).
3. Connect -> Drivers -> connection string `MONGODB_URI` mein daalo.

## Heroku deploy
```bash
heroku create my-gh-bot
heroku config:set BOT_TOKEN=xxxx ADMIN_IDS=111,222 MONGODB_URI="mongodb+srv://..."
heroku config:set ENCRYPTION_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
git init && git add . && git commit -m "init"
heroku git:remote -a my-gh-bot
git push heroku HEAD:main
heroku ps:scale web=0 worker=1
heroku logs --tail
```
- Heroku Postgres ki ab zaroorat nahi (Mongo use hota hai).
- **ENCRYPTION_KEY kabhi change mat karna**, warna saved tokens decrypt nahi honge.

## Logger setup
1. Group/channel banao, bot ko add karo (channel mein admin banao).
2. Wahan `/setlog` bhejo (sirf admin ka chalega). `/unsetlog` se band.
3. Admin Panel -> Logger se status aur test log.

## GitHub token permissions
- Classic: `repo` (+ `delete_repo` agar repo delete karna ho). Fine-grained: Contents R/W, Administration R/W, Metadata R.

## Limits & privacy
- Telegram bot sirf **20MB** tak ki file download kar sakta hai. Zip extract limit: 3000 files / 60MB.
- Bot-host technically encrypted tokens + key dono rakhta hai; users ko limited-scope token dene ko kaho.
- Premium emoji messages mein tabhi dikhte hain jab bot ke paas Fragment par extra username ho; warna normal emoji. Button icons ke liye `BUTTON_ICONS=0` kar sakte ho.
