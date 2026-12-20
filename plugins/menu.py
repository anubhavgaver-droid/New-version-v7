from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup as KB, InlineKeyboardButton as Btn
import asyncio
from core import *

HELP = """send audio and get the script (max 40 mb)

/batch then /done - up to 10 files
/cancel - single mode
/lang hi, en or auto
/keep - keep or delete your audio
/tasks - see running jobs
/stop - stop all your jobs
/stats /ping /id
/setchat @channel - target channel
/cbatch first_link last_link

for channels, add the bot as admin in source and target.
owner: /add id, /remove id, /users"""

@Client.on_message(filters.command("start"))
async def start(client, msg):
    rows = [[Btn(sc("developer"), url="https://t.me/kcxry")]]
    ok = has(msg.from_user.id, msg.chat.id)
    if ok:
        rows.append([Btn(sc("guide"), callback_data="guide")])
    body = "send me audio. see /help" if ok else "private bot. ask the developer for access."
    await msg.reply_text(sc(f"welcome!\n{body}\nyour id: {msg.from_user.id}\ncreated by @kcxry"), reply_markup=KB(rows))

@Client.on_callback_query(filters.regex("^guide$"))
async def guide(client, query):
    await query.answer()
    await query.message.reply_text(sc(HELP))

@Client.on_message(filters.command(["help", "guide", "ping", "id", "lang", "keep", "stats", "tasks", "stop"]) & allowed)
async def general(client, msg):
    cmd, uid = msg.command[0].lower(), msg.from_user.id
    user = await get(uid)
    if cmd in ("help", "guide"):
        out = HELP
    elif cmd == "ping":
        out = "bot is online"
    elif cmd == "id":
        out = str(uid)
    elif cmd == "lang":
        code = msg.command[1].lower() if len(msg.command) > 1 else ""
        if code != "auto" and not (len(code) == 2 and code.isalpha()):
            out = "use: /lang hi, en or auto"
        else:
            await put(uid, lang=None if code == "auto" else code)
            out = f"language: {code}"
    elif cmd == "keep":
        await put(uid, keep=not user.get("keep"))
        out = "audio will be deleted" if user.get("keep") else "audio will be kept"
    elif cmd == "stats":
        out = f"total files: {user.get('total', 0)}"
    elif cmd == "tasks":
        out = "\n".join(TASKS.get(uid, {}).values()) or "no running jobs"
    else:
        jobs = list(TASKS.get(uid, {}))
        for task in jobs:
            task.cancel()
        BATCH.pop(uid, None)
        await pending.delete_many({"uid": uid})
        await asyncio.gather(*jobs, return_exceptions=True)
        out = f"successfully stopped {len(jobs)} jobs" if jobs else "nothing is running"
    await msg.reply_text(sc(out))

@Client.on_message(filters.command(["add", "remove", "users"]) & owner)
async def admin(client, msg):
    cmd = msg.command[0].lower()
    if cmd == "users":
        return await msg.reply_text("\n".join(map(str, OWNERS | ADDED)))
    try:
        target = int(msg.command[1])
    except (IndexError, ValueError):
        return await msg.reply_text(sc(f"use: /{cmd} 123456789"))
    if cmd == "add":
        await access.update_one({"_id": target}, {"$setOnInsert": {"ok": True}}, upsert=True)
        ADDED.add(target)
    else:
        await access.delete_one({"_id": target})
        ADDED.discard(target)
    await msg.reply_text(sc(f"done: {cmd} {target}"))
