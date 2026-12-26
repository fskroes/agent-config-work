---
name: background-job
description: "Long-running jobs (batch, migration, backfill, scrape): progress log, snapshot, before/after report. Invoke on start and compaction."
---

# Background jobs and backfills

Invoke again after every compaction, and keep the job in the summary: name, status file path, what "done" looks like. A job that modifies data gets the full protocol; a read-only job (scrape, analysis) only the monitoring.

**Monitor.** Post progress at least every 5 minutes, faster near completion, when errors spike, or when the job moves fast. Print each update in the session and append it, timestamped, to `/tmp/<job-name>/progress.log`; on creation print `tail -f /tmp/<job-name>/progress.log`. Start with the event title, then percent done and time remaining, then rows / total, rate, errors, anomalies. A small monitor script computes these from the job's real state (row counts, log tail, checkpoint); never estimate them yourself, and flag what looks wrong.

**Snapshot first.** Save every row the job will modify to `/tmp/` before it runs. Above 100k rows or 100MB, ask Fernando first and do not start until Fernando answers.

**Report on completion:**
- Verdict with evidence: did it work?
- Any specific gap and its fix.
- A table of before/after examples per category.
- A full before/after CSV; print its exact path.

Keep everything under `/tmp/`. Tie the result to a measurable outcome (rows corrected, error rate moved, coverage gained).
