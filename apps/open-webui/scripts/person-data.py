"""One person's Open WebUI for leaving for good (apps/open-webui/hooks.py), Python on stdin.

exists <email>            exists=yes|no
export <email>            their chats (with folders), memories and notes as a JSON file in
                          data/mu3lab-exports, for the hooks to carry out
import <email> <name>     puts that file back on their new account (what is there stays; a repeat
                          adds nothing)
delete <email>            deletes their memories, notes and account (Open WebUI removes their chats)
clean <name>              removes data/mu3lab-exports/<name>
"""

import asyncio
import json
import os
import re
import secrets
import sys

from open_webui.models.chats import ChatImportForm, Chats
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.memories import Memories
from open_webui.models.notes import NoteForm, Notes
from open_webui.models.users import Users

PASSING = "/app/backend/data/mu3lab-exports"
GENERATED = ("pages", "pages_revision", "search_text")
step, email, name = [*sys.argv[1:], "", "", ""][:3]


def safe(file_name: str) -> str:
    if not re.fullmatch(r"[\w.-]+\.json", file_name or ""):
        raise ValueError("unexpected file")
    return os.path.join(PASSING, file_name)


async def main() -> None:
    user = await Users.get_user_by_email(email.strip().lower()) if email else None
    if step == "exists":
        print("MU3LAB_OUTPUT exists=" + ("yes" if user else "no"))
    elif step == "export":
        if user is None:
            print("MU3LAB_OUTPUT none=yes")
            return
        folders = {folder.id: folder.name for folder in await Folders.get_folders_by_user_id(user.id)}
        chats = []
        for chat_id in await Chats.get_chat_ids_by_user_id(user.id):
            chat = await Chats.get_chat_by_id(chat_id)
            if chat is None or (chat.meta or {}).get("internal"):
                continue
            chats.append(
                {
                    "chat": chat.chat,
                    "meta": chat.meta or {},
                    "pinned": bool(chat.pinned),
                    "archived": bool(chat.archived),
                    "folder": folders.get(chat.folder_id or "", ""),
                    "created_at": chat.created_at,
                    "updated_at": chat.updated_at,
                }
            )
        memories = [
            {
                "content": memory.content,
                "type": getattr(memory, "memory_type", None),
                "path": getattr(memory, "path", None),
            }
            for memory in await Memories.get_memories_by_user_id(user.id)
        ]
        notes = [
            {"title": note.title, "data": note.data, "meta": note.meta}
            for note in await Notes.get_notes_by_user_id(user.id)
        ]
        os.makedirs(PASSING, exist_ok=True)
        target = f"{secrets.token_hex(8)}.json"
        with open(safe(target), "w") as out:
            json.dump(
                {"chats": chats, "folders": sorted(set(folders.values())), "memories": memories, "notes": notes}, out
            )
        print(f"MU3LAB_OUTPUT file={target}")
        print(f"MU3LAB_OUTPUT count={len(chats)}")
    elif step == "import":
        if user is None:
            raise RuntimeError("NOT_YET they haven't opened Open WebUI yet")
        with open(safe(name)) as source:
            data = json.load(source)
        folders = {folder.name: folder.id for folder in await Folders.get_folders_by_user_id(user.id)}
        for folder in data.get("folders") or []:
            if folder not in folders:
                made = await Folders.insert_new_folder(user.id, FolderForm(name=folder))
                folders[folder] = made.id
        # A chat already there (an earlier try) has the same title and start time.
        have = set()
        for chat_id in await Chats.get_chat_ids_by_user_id(user.id):
            chat = await Chats.get_chat_by_id(chat_id)
            if chat is not None:
                have.add((chat.title, chat.created_at))
        forms = [
            ChatImportForm(
                chat=item["chat"],
                meta=item["meta"],
                pinned=item["pinned"],
                archived=item["archived"],
                folder_id=folders.get(item["folder"]) if item["folder"] else None,
                created_at=item["created_at"],
                updated_at=item["updated_at"],
            )
            for item in data.get("chats") or []
            if ((item["chat"] or {}).get("title", "New Chat"), item["created_at"]) not in have
        ]
        if forms:
            await Chats.import_chats(user.id, forms)
        known = {memory.content for memory in await Memories.get_memories_by_user_id(user.id)}
        for memory in data.get("memories") or []:
            if memory["content"] not in known:
                await Memories.insert_new_memory(
                    user.id, memory["content"], memory_type=memory.get("type"), path=memory.get("path")
                )
        titles = {note.title for note in await Notes.get_notes_by_user_id(user.id)}
        for note in data.get("notes") or []:
            if note["title"] not in titles:
                # Open WebUI builds a note's pages itself, and refuses them when one is created.
                data = {key: value for key, value in (note["data"] or {}).items() if key not in GENERATED}
                await Notes.insert_new_note(user.id, NoteForm(title=note["title"], data=data, meta=note["meta"]))
        os.remove(safe(name))
        print(f"MU3LAB_OUTPUT count={len(await Chats.get_chat_ids_by_user_id(user.id))}")
    elif step == "delete":
        if user is None:
            print("MU3LAB_OUTPUT none=yes")
            return
        await Memories.delete_memories_by_user_id(user.id)
        for note in await Notes.get_notes_by_user_id(user.id):
            await Notes.delete_note_by_id(note.id)
        if not await Users.delete_user_by_id(user.id):
            raise RuntimeError("Open WebUI didn't delete the account")
        print("MU3LAB_OUTPUT deleted=yes")
    elif step == "clean":
        target = safe(email)
        if os.path.exists(target):
            os.remove(target)
        print("MU3LAB_OUTPUT cleaned=yes")
    else:
        raise RuntimeError("unknown step")


try:
    asyncio.run(main())
except Exception as error:  # one plain line the engine understands
    print("MU3LAB_ERROR " + str(error).replace("\n", " "))
    sys.exit(1)
