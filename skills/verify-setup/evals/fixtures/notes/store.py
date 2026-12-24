import json
import os
import time

DATA = os.environ.get("NOTES_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
FILE = os.path.join(DATA, "notes.json")


def load():
    try:
        with open(FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def add(text):
    if not text.strip():
        raise ValueError("a note needs text")
    notes = load()
    note = {"id": len(notes) + 1, "text": text.strip(), "at": int(time.time())}
    notes.append(note)
    os.makedirs(DATA, exist_ok=True)
    with open(FILE, "w") as f:
        json.dump(notes, f)
    return note
