import re
CAPS = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ")

def sc(text):
    return "".join(p if p.startswith(("/", "@", "http")) else p.lower().translate(CAPS)
                   for p in re.split(r"(https?://\S+|[/@]\w+)", str(text)))
