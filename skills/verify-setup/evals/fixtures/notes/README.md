# notes

A small notes app: a web server and a CLI over one JSON file.

    python3 server.py --port 8080        # http://127.0.0.1:8080/, /health, /api/notes?q=word
    python3 notes.py add "buy milk"      # add a note
    python3 notes.py list                # every note as JSON

Data lives in `NOTES_DATA` (default `./data`). Python 3 standard library only.
The routes are in `routes.py` (`ROUTES`); the server serves exactly those paths.
