import html
import json

import store


def home(query):
    items = "".join(f"<li>{html.escape(n['text'])}</li>" for n in store.load())
    body = f"<!doctype html><html><head><title>Notes</title></head><body><h1>Notes</h1><ul>{items}</ul></body></html>"
    return 200, "text/html; charset=utf-8", body


def health(query):
    return 200, "application/json", json.dumps({"status": "ok"})


def list_notes(query):
    notes = store.load()
    if "q" in query:
        notes = [n for n in notes if query["q"].lower() in n["text"].lower()]
    return 200, "application/json", json.dumps({"notes": notes})


ROUTES = {
    "/": home,
    "/health": health,
    "/api/notes": list_notes,
}
