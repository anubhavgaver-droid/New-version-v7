import asyncio, json, logging, os
from pyrogram import Client, idle
from core import *
from plugins.channel import link

logging.basicConfig(level=logging.INFO)
for noisy in ("httpx", "pyrogram"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

app = Client("bot", api_id=int(env["API_ID"]), api_hash=env["API_HASH"], bot_token=TOKEN,
             in_memory=True, plugins={"root": "plugins"}, max_concurrent_transmissions=2)

async def health(reader, writer):
    await reader.read(1024)
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
    await writer.drain()
    writer.close()

async def keep_awake():
    """Ping ourselves while jobs run, so the free server does not sleep mid-job."""
    url = os.getenv("RENDER_EXTERNAL_URL")
    while url:
        await asyncio.sleep(300)
        if any(TASKS.values()):
            try:
                await http.get(url)
            except Exception:
                logging.warning("self ping failed")

async def notify_restart():
    """Tell people what a restart interrupted, with the exact command to continue."""
    told = set()
    async for job in jobs.find():
        told.add(job["_id"])
        if job["next"] <= job["b"]:
            cmd = f"/cbatch {link(job['src'], job['next'])} {link(job['src'], job['b'])}"
            await api("sendMessage", chat_id=job["_id"], text=sc("the bot restarted and your channel job stopped. to continue, send:\n") + cmd)
    await jobs.delete_many({})
    lost = {}
    async for p in pending.find():
        lost[p["uid"]] = lost.get(p["uid"], 0) + 1
    await pending.delete_many({})
    for uid, n in lost.items():
        await api("sendMessage", chat_id=uid, text=sc(f"the bot restarted. {n} file(s) were interrupted, please send them again."))
    for owner_id in OWNERS - told - set(lost):
        await api("sendMessage", chat_id=owner_id, text=sc("bot restarted"))

async def main():
    await asyncio.start_server(health, "0.0.0.0", int(os.getenv("PORT", 10000)))
    async for d in access.find():
        ADDED.add(d["_id"])
    await api("deleteWebhook")
    await app.start()
    await notify_restart()
    names = "start help batch done cancel lang keep tasks stop stats ping id setchat cbatch"
    await api("setMyCommands", commands=json.dumps([{"command": c, "description": sc(c)} for c in names.split()]))
    awake = asyncio.create_task(keep_awake())
    await idle()
    awake.cancel()
    await app.stop()

app.run(main())
