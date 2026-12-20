from contextlib import suppress
import io
from pyrogram import Client, filters
from core import *

async def one(client, msg, status):
    uid = msg.from_user.id
    async with SLOTS:
        name, data = await script(client, msg, uid, status)
    status.set("sending your file")
    out = io.BytesIO(data)
    out.name = name
    await msg.reply_document(out, caption=sc(f"your script is ready | via {status.provider} | by @kcxry"), quote=False)
    await users.update_one({"_id": uid}, {"$inc": {"total": 1}}, upsert=True)
    if not (await get(uid)).get("keep"):
        with suppress(Exception):
            await msg.delete()

async def queue(client, msg):
    key = f"{msg.chat.id}:{msg.id}"  # remembered so a restart can be reported
    await pending.replace_one({"_id": key}, {"_id": key, "uid": msg.from_user.id}, upsert=True)

    async def work(status):
        try:
            await one(client, msg, status)
        finally:
            await pending.delete_one({"_id": key})

    start_job(msg.from_user.id, msg, "your file", work)

@Client.on_message((filters.voice | filters.audio | filters.video | filters.video_note | filters.document) & filters.incoming & allowed)
async def media(client, msg):
    if msg.document and not (msg.document.mime_type or "").startswith(("audio", "video")):
        return
    items = BATCH.get(msg.from_user.id)
    if items is None:
        return await queue(client, msg)
    if len(items) >= 10:
        return await msg.reply_text(sc("batch is full. send /done"))
    items.append(msg)
    await msg.reply_text(sc(f"added {len(items)}/10"))

@Client.on_message(filters.command(["batch", "done", "cancel", "single"]) & allowed)
async def batch(client, msg):
    cmd, uid = msg.command[0].lower(), msg.from_user.id
    if cmd == "batch":
        BATCH[uid] = []
        return await msg.reply_text(sc("send up to 10 files, then /done"))
    items = BATCH.pop(uid, None)
    if cmd != "done":
        return await msg.reply_text(sc("single mode on"))
    if not items:
        return await msg.reply_text(sc("no files. use /batch first"))
    for item in sorted(items, key=lambda m: m.id):
        await queue(client, item)
