import asyncio, io, logging, os, tempfile, time
from contextlib import suppress
from pathlib import Path
import httpx, imageio_ffmpeg
from dotenv import load_dotenv
from pymongo import AsyncMongoClient
from pyrogram import filters
from pyrogram.errors import FloodWait
from ui import sc

load_dotenv()
env = os.environ
TOKEN, GROQ = env["BOT_TOKEN"], env["GROQ_API_KEY"]
DEEPGRAM = env.get("DEEPGRAM_API_KEY", "")  # optional backup
OWNERS = {int(x) for x in env.get("ALLOWED_USERS", "").split(",") if x.strip()}
MAX_BYTES = 40 * 1024 * 1024
mongo = AsyncMongoClient(env["MONGO_URI"])["transcribe_bot"]
pending, jobs = mongo["pending"], mongo["jobs"]
users, access = mongo["users"], mongo["access"]
ADDED = set()
SLOTS = asyncio.Semaphore(2)  # files processed at once (free server)
LOCKS, TASKS, BATCH = {}, {}, {}  # per user
http = httpx.AsyncClient(timeout=600)

def has(*ids):
    return not OWNERS or any(i in OWNERS or i in ADDED for i in ids)

allowed = filters.create(lambda _, __, m: bool(m.from_user) and has(m.from_user.id, m.chat.id))
owner = filters.create(lambda _, __, m: bool(m.from_user) and m.from_user.id in OWNERS)

async def get(uid):
    return await users.find_one({"_id": uid}) or {}

async def put(uid, **data):
    await users.update_one({"_id": uid}, {"$set": data}, upsert=True)

async def api(method, files=None, **data):
    """Bot API call: resolves private channels without a cached MTProto peer."""
    for _ in range(5):
        r = (await http.post(f"https://api.telegram.org/bot{TOKEN}/{method}", data=data, files=files)).json()
        if r["ok"]:
            return r["result"]
        wait = r.get("parameters", {}).get("retry_after")
        if not wait:
            break
        await asyncio.sleep(wait + 1)
    raise RuntimeError(r.get("description", "telegram error"))

class Status:
    """One message showing the real current step, percent, speed and time."""
    def __init__(self, msg):
        self.msg, self.job, self.head, self.provider = msg, "", "", ""
        self.set("waiting in queue")

    def set(self, step, pct=None, speed=""):
        if step != self.head:
            self.head, self.since = step, time.time()
        self.pct, self.speed = pct, speed

    def text(self):
        out = f"{self.job}\n{self.head}"
        if self.pct is not None:
            out += f"\n{'▰' * (self.pct // 10)}{'▱' * (10 - self.pct // 10)} {self.pct}%  {self.speed}"
        return sc(f"{out}\ntime: {int(time.time() - self.since)}s\n/stop to cancel")

    async def run(self):
        self.note = await self.msg.reply_text(self.text())
        self.loop = asyncio.create_task(self.refresh())

    async def refresh(self):
        while True:
            await asyncio.sleep(4)
            with suppress(Exception):
                await self.note.edit_text(self.text())

    async def close(self):
        self.loop.cancel()
        with suppress(Exception):
            await self.note.delete()

async def compress(src, out):
    proc = await asyncio.create_subprocess_exec(
        imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-i", src, "-vn", "-ac", "1",
        "-ar", "16000", "-b:a", "32k", "-compression_level", "9", out)
    try:
        if await proc.wait():
            raise RuntimeError("could not convert this audio")
    finally:
        if proc.returncode is None:
            proc.kill()

GROQ_BLOCKED = 0.0  # time until which Groq's free limit is exhausted

async def deepgram(blob, lang, status):
    status.set("listening via deepgram")
    status.provider = "deepgram"
    for model in ("nova-3", "nova-2"):
        r = await http.post(
            "https://api.deepgram.com/v1/listen",
            params={"model": model, "language": lang or ("multi" if model == "nova-3" else "hi"),
                    "smart_format": "true", "punctuate": "true"},
            headers={"Authorization": f"Token {DEEPGRAM}", "Content-Type": "application/octet-stream"},
            content=blob)
        if r.status_code == 402:
            raise RuntimeError("deepgram credit finished")
        if r.status_code != 400:  # 400 = model does not support this language, try the next
            break
    if r.is_error:
        raise RuntimeError(f"deepgram error {r.status_code}: {r.text[:150]}")
    return r.json()["results"]["channels"][0]["alternatives"][0]["transcript"].strip()

async def groq(path, name, lang, status):
    global GROQ_BLOCKED
    data = {"model": "whisper-large-v3", "temperature": "0", "response_format": "text"}
    if lang:
        data["language"] = lang
    blob, fails = Path(path).read_bytes(), 0
    while True:
        if DEEPGRAM and time.time() < GROQ_BLOCKED:
            with suppress(RuntimeError):
                return await deepgram(blob, lang, status)
        status.set("listening via groq")
        try:
            r = await http.post("https://api.groq.com/openai/v1/audio/transcriptions",
                                headers={"Authorization": f"Bearer {GROQ}"}, data=data,
                                files={"file": (name, blob)})
        except httpx.HTTPError:
            r = None
        if r is not None and r.status_code == 429:
            wait = int(float(r.headers.get("retry-after", 60))) + 1
            GROQ_BLOCKED = time.time() + wait
            if DEEPGRAM:
                with suppress(RuntimeError):
                    return await deepgram(blob, lang, status)
            if wait > 3600:
                raise RuntimeError("daily free limit finished, try tomorrow")
            status.set(f"free limit reached, waiting {wait}s")
            await asyncio.sleep(wait)
            continue
        if r is None or r.status_code >= 500:
            fails += 1
            if fails > 3:
                raise RuntimeError("speech server is not responding")
            await asyncio.sleep(5)
            continue
        if r.is_error:
            raise RuntimeError(f"groq error {r.status_code}: {r.text[:150]}")
        status.provider = "groq"
        return r.text.strip()

async def bot_download(file_id, dest, progress):
    """Bot API download (20 MB max): no MTProto auth export, so no flood waits."""
    info = await api("getFile", file_id=file_id)
    done = 0
    async with http.stream("GET", f"https://api.telegram.org/file/bot{TOKEN}/{info['file_path']}") as r:
        r.raise_for_status()
        with open(dest, "wb") as out:
            async for chunk in r.aiter_bytes(262144):
                out.write(chunk)
                done += len(chunk)
                await progress(done, info.get("file_size") or done)
    return dest

async def script(client, msg, uid, status):
    """Return (file name, transcript bytes) for a Telegram media message."""
    media = msg.voice or msg.audio or msg.video or msg.video_note or msg.document
    if not media:
        return None
    if (media.file_size or 0) > MAX_BYTES:
        raise RuntimeError("file is over 40 mb")
    name = getattr(media, "file_name", None) or ("video.mp4" if msg.video or msg.video_note else "voice.ogg")
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    ext = ".ogg" if ext in (".oga", ".opus") else ext
    start = time.time()

    async def progress(done, total):
        speed = done / max(time.time() - start, 0.1) / 1048576
        status.set("downloading", min(100, done * 100 // max(total, 1)), f"{speed:.1f} MB/s")

    with tempfile.TemporaryDirectory() as tmp:
        status.set("downloading", 0)
        try:
            if (media.file_size or 0) <= 20 * 1024 * 1024:
                path = await bot_download(media.file_id, f"{tmp}/in{ext}", progress)
            else:
                path = await client.download_media(msg, file_name=f"{tmp}/in{ext}", progress=progress)
        except FloodWait as e:
            raise RuntimeError(f"skip: telegram blocks big downloads for {e.value}s")
        if not path:
            raise RuntimeError("download failed, send again")
        if os.path.getsize(path) > 24 * 1024 * 1024 or ext not in (".flac", ".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".ogg", ".wav", ".webm"):
            status.set("compressing audio")
            await compress(path, f"{tmp}/out.mp3")
            path, ext = f"{tmp}/out.mp3", ".mp3"
        text = await groq(path, "audio" + ext, (await get(uid)).get("lang"), status)
    if not text:
        raise RuntimeError("no speech found")
    return f"{stem}_{msg.id}.txt", text.encode("utf-8-sig")

def start_job(uid, msg, title, work):
    """One job per user at a time, later ones wait. work(status) does the job."""
    async def run():
        status = Status(msg)
        status.job = title
        try:
            await status.run()
            async with LOCKS.setdefault(uid, asyncio.Lock()):
                await work(status)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logging.exception("job failed")
            await msg.reply_text(sc(f"{title}: failed at {status.head}\nreason: {e}"))
        finally:
            if hasattr(status, "loop"):
                await status.close()

    task = asyncio.create_task(run())
    TASKS.setdefault(uid, {})[task] = title
    task.add_done_callback(lambda t: TASKS[uid].pop(t, None))
