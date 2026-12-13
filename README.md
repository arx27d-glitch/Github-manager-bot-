# Telegram GitHub Manager Bot

Telegram se apna GitHub control karo: repo banao, zip/files upload karo, purane repos edit karo.

## Features
- GitHub token add karo (message turant delete hota hai, token **encrypted** SQLite mein save)
- Repos list, repo info, branch switch, latest commits
- **Naya repo**: naam, description, public/private, phir ZIP ya files bhejo -> ek hi commit mein push
- **Purane repo mein upload**: ZIP extract + merge (ya "replace all"), caption se destination path
- File browser: folders, file preview, **edit** (text ya replacement file), download, delete
- Naya text file banao
- Rename, description change, public/private toggle
- Repo ZIP download
- Repo delete (poora naam type karke confirm)
- Premium emoji (messages + button icons), fallback automatic
- **Multi-user:** koi bhi apna GitHub token attach karke apna account control kar sakta hai (har user ka token alag, encrypted)
- **Admin Panel** (`/admin`): stats, users list/search, ban/unban, allow-list, user ka token remove, broadcast, access Open/Closed toggle, naye user ka alert

## Setup
```bash
pip install -r requirements.txt
cp .env.example .env     # BOT_TOKEN aur ADMIN_IDS bharo
python bot.py
```

## GitHub token permissions
- Classic token: `repo` (+ `delete_repo` agar repo delete karna ho)
- Fine-grained: Contents R/W, Administration R/W, Metadata R

## Premium emoji ke baare mein (zaroori)
- Messages mein custom emoji tab chalte hain jab bot ke paas **Fragment par extra username** ho
  (Telegram ki rule). Warna Telegram unhe normal emoji dikhata hai — bot crash nahi hota.
- Button icons ke liye bot owner ke paas Telegram Premium hona chahiye. Na ho to bot khud
  icons band kar deta hai (ya `.env` mein `BUTTON_ICONS=0`).
- Naye emoji jodne ke liye `emoji.py` mein line add karo:
  `"name": ("custom_emoji_id", "fallback")` aur code mein `e("name")` use karo.

## Limits
- Telegram bot sirf **20MB** tak ki file download kar sakta hai (ZIP bhi). Badi files ke liye local Bot API server chahiye.
- Zip extract limit: 3000 files / 60MB.
- Token kabhi kisi ko mat do; server par `data/` folder private rakho.

## Heroku deploy
Bot ek **worker** dyno hai (web nahi). `Procfile` mein `worker: python bot.py`.

```bash
heroku create my-gh-bot
heroku addons:create heroku-postgresql:essential-0      # token storage (paid, ~$5/mo)
heroku config:set BOT_TOKEN=xxxx ADMIN_IDS=123456789
heroku config:set ENCRYPTION_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
git init && git add . && git commit -m "init"
heroku git:remote -a my-gh-bot
git push heroku HEAD:main
heroku ps:scale web=0 worker=1
heroku logs --tail
```
- **ENCRYPTION_KEY zaroori hai** aur kabhi change mat karna, warna saved tokens decrypt nahi honge.
- Heroku ka filesystem ephemeral hai, isliye tokens Postgres mein save hote hain (SQLite nahi).
- Web dyno band rakho (`web=0`), warna "no web process" / R10 error aayega.

## Admin & privacy notes
- `ADMIN_IDS` mein jin IDs ho unhe Admin Panel milta hai. Panel se tokens **dikhte nahi**, sirf remove ho sakte hain.
- Closed mode mein sirf admins aur "Allow" kiye hue users chalte hain. Bot sirf private chat mein kaam karta hai.
- Bot-host technically encrypted tokens + key dono rakhta hai, isliye users ko fine-grained / limited-scope token dene ko kaho aur host par bharosa rakho.
