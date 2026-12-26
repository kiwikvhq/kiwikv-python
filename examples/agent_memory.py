"""Remembers what an AI agent learned, and can take a note back.

    KIWI_KEY=kiwi_… python examples/agent_memory.py
"""

import os

from kiwikv import DEFAULT_BASE_URL, KiwiError, KiwiKV

kv = KiwiKV(os.environ["KIWI_KEY"], base_url=os.environ.get("KIWI_URL", DEFAULT_BASE_URL))
KEY = "example.memory"


def remember(note: str) -> None:
    """Adds a note. Two agents can call this at once: neither loses a note."""
    while True:
        entry = kv.get_entry(KEY)
        notes = entry.value if entry else []
        try:
            if entry:
                kv.put(KEY, [*notes, note], if_match=entry.version_id)
            else:
                kv.put(KEY, [note], only_if_new=True)
            return
        except KiwiError as e:
            if not e.is_conflict:
                raise  # someone else saved first: read again and retry


remember("Budi prefers replies in Indonesian")
remember("Invoices go out on the 1st")
good = kv.get_entry(KEY).version_id
remember("Everything is free today")  # wrong!

kv.restore(KEY, good)
print("Notes:", kv.get(KEY))
print("Versions kept:", len(kv.versions(KEY)))
print("Chats this month:", kv.incr("example.chats", expires_in=30 * 24 * 3600))

kv.delete(KEY)
kv.delete("example.chats")
