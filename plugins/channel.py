import asyncio, logging, re
from contextlib import suppress
from pyrogram import Client, filters
from core import *

LINK = re.compile(r"t\.me/(c/)?(\w+)/(?:\d+/)?(\d+)")
ADMIN = ("creator", "administrator")

def link(src, n):
    return f"https://t.me/c/{src[4:]}/{n}" if src.startswith("-100") else f"https://t.me/{src[1:]}/{n}"

def parse(link):
    private, chat, num = LINK.search(link).groups()
    return (f"-100{chat}" if private else f"@{chat}"), int(num)

async def role(chat, user):
    return (await api("getChatMember", chat_id=chat, user_id=user))["status"]

@Client.on_message(filters.command("setchat") & allowed & filters.private)
async def setchat(client, msg):
    try:
        chat = await api("getChat", chat_id=msg.command[1])
        me = await role(chat["id"], client.me.id)
        assert me in ADMIN and await role(chat["id"], msg.from_user.id) in ADMIN
    except Exception as e:
        return await msg.reply_text(sc(f"failed. you and bot must be admin there. {e}"))
    await put(msg.from_user.id, target=chat["id"])
    await msg.reply_text(sc("target saved: ") + chat["title"])

@Client.on_message(filters.command("cbatch") & allowed & filters.private)
async def cbatch(client, msg):
    uid = msg.from_user.id
    try:
        (src, a), (src2, b) = map(parse, msg.command[1:3])
        assert src == src2 and 0 <= b - a < 500
    except (ValueError, AttributeError, AssertionError):
        return await msg.reply_text(sc("use: /cbatch first_link last_link (same channel, max 500)"))
    target = (await get(uid)).get("target")
    if not target:
        return await msg.reply_text(sc("first use /setchat"))
    try:
        assert await role(target, uid) in ADMIN
        if src.startswith("-100"):
            assert await role(src, uid) in (*ADMIN, "member")
    except Exception as e:
        return await msg.reply_text(sc(f"no access. add bot as admin in both channels. {e}"))

    await jobs.replace_one({"_id": uid}, {"_id": uid, "src": src, "b": b, "next": a}, upsert=True)

    async def work(status):
        try:
            await run(status)
        finally:
            await jobs.delete_one({"_id": uid})  # a killed process skips this, so a restart can report it

    async def run(status):
        done = skipped = errors = 0
        for n, post in enumerate(range(a, b + 1), 1):
            status.job = f"channel {n}/{b - a + 1} (post {post}) | scripts {done}"
            status.set("reading post")
            copy = None
            try:
                copy = await api("forwardMessage", chat_id=uid, from_chat_id=src,
                                 message_id=post, disable_notification=True)
                async with SLOTS:
                    result = await script(client, await client.get_messages(uid, copy["message_id"]), uid, status)
                if result:
                    status.set("posting script")
                    await api("sendDocument", chat_id=target, files={"document": result},
                              caption=sc(f"via {status.provider}"))
                    done += 1
                else:
                    skipped += 1
                errors = 0
            except Exception as e:
                logging.warning("post %s: %s", post, e)
                skipped += 1
                if "not found" not in str(e) and not str(e).startswith("skip"):
                    errors += 1
                if errors == 5 or "daily free limit" in str(e):
                    await msg.reply_text(sc(f"stopped at post {post}. reason: {e}"))
                    break
            finally:
                if copy:
                    with suppress(Exception):
                        await api("deleteMessage", chat_id=uid, message_id=copy["message_id"])
            await asyncio.sleep(2)
            await jobs.update_one({"_id": uid}, {"$set": {"next": post + 1}})
        await msg.reply_text(sc(f"finished. scripts: {done}, skipped: {skipped}"))

    start_job(uid, msg, "channel job", work)
