#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ISCAS 2027 public paper-status scanner (anonymous access only).

epapers2 serves a paper's detail page to anonymous visitors only once the paper
has a public status (e.g. a final decision); every other id returns a
"please login" page.  This scanner therefore only records what the system
already shows to anyone.  It never logs in.

Output (default directory: docs/):
    papers.json  public papers only (id -> title, track, decision, ...).
                 Rewritten only when the public set changes, so git history
                 stays small even though a sweep runs every 10 minutes.
    status.json  per-run metadata (counts, timing).  Changes every run.

Usage:
    python scanner.py                                   # full sweep 1000..5000
    python scanner.py --start 1000 --end 1060 --out-dir DIR   # quick test

Environment: SCAN_WORKERS (default 5), SCAN_DELAY (seconds between requests per
worker, default 3.0).  One keep-alive HTTPS connection per worker; with these
defaults a full sweep of 4001 ids takes about 40 minutes from GitHub Actions.
"""
import argparse
import html
import http.client
import json
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime, timezone

HOST = "epapers2.org"
PATH = "/iscas2027/ESR/paper_details.php?paper_id="
BASE = "https://" + HOST + PATH
HERE = os.path.dirname(os.path.abspath(__file__))
UA = ("iscas2027-paper-status/1.0 (public-page monitor; "
      "https://github.com/yaoss96/iscas2027-paper-status)")

PAIR_RE = re.compile(
    r'<td class="FormLabelL"[^>]*>\s*<b>([^<]+?)\s*:\s*</b>\s*</td>\s*'
    r'<td class="FormLabelL"[^>]*>(.*?)</td>',
    re.S | re.I,
)
TAG_RE = re.compile(r"<[^>]+>")
REJECT_RE = re.compile(r"reject", re.I)
CHALLENGE_ABORT_AFTER = 20  # consecutive bot-challenge pages before giving up on a sweep


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean(s):
    s = html.unescape(TAG_RE.sub(" ", s)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def parse(body):
    """Classify one detail page: public paper, login wall, bot challenge, or unknown."""
    if "One moment, please" in body:  # anti-bot interstitial of the epapers2 proxy
        return {"status": "challenge"}
    if "Please login again" in body:
        return {"status": "not_public"}
    pairs = {clean(k).lower().rstrip(":"): clean(v) for k, v in PAIR_RE.findall(body)}
    if "paper title" in pairs:
        return {
            "status": "public",
            "title": pairs.get("paper title", ""),
            "track_id": pairs.get("track id", ""),
            "track": pairs.get("track name", ""),
            "secondary_track": pairs.get("secondary track name", ""),
            "decision": pairs.get("final decision", ""),
            "session": pairs.get("session name", ""),
        }
    return {"status": "unknown"}


class Fetcher:
    """One keep-alive HTTPS connection with reconnect + exponential-backoff retry."""

    def __init__(self, timeout, retries):
        self.timeout, self.retries, self.conn = timeout, retries, None

    def get(self, pid):
        delay, last = 1.0, None
        for attempt in range(self.retries + 1):
            try:
                if self.conn is None:
                    self.conn = http.client.HTTPSConnection(HOST, timeout=self.timeout)
                self.conn.request("GET", PATH + str(pid), headers={
                    "User-Agent": UA, "Accept": "text/html,*/*;q=0.8", "Connection": "keep-alive"})
                resp = self.conn.getresponse()
                body = resp.read().decode("utf-8", "replace")
                if resp.status != 200:
                    self.close()
                    return None, "HTTP %d" % resp.status
                return body, None
            except Exception as e:  # network layer: reconnect and retry
                last = e
                self.close()
                if attempt < self.retries:
                    time.sleep(delay)
                    delay *= 2
        return None, "%s: %s" % (type(last).__name__, last)

    def close(self):
        try:
            if self.conn:
                self.conn.close()
        except Exception:
            pass
        self.conn = None


def worker(a, jobs, results):
    f = Fetcher(a.timeout, a.retries)
    while True:
        pid = jobs.get()
        if pid is None:
            jobs.task_done()
            return
        body, err = f.get(pid)
        results.put((pid, body, err))
        jobs.task_done()
        time.sleep(a.delay)


def load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", type=int, default=1000)
    ap.add_argument("--end", type=int, default=5000)
    ap.add_argument("--workers", type=int, default=int(os.environ.get("SCAN_WORKERS", "5")))
    ap.add_argument("--delay", type=float, default=float(os.environ.get("SCAN_DELAY", "3.0")),
                    help="seconds between requests, per worker (3.0 x 5 workers is about "
                         "1.7 requests/second; a full sweep takes roughly 40 minutes)")
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--retries", type=int, default=4)
    ap.add_argument("--include-rejects", action="store_true",
                    help="also record papers whose public decision is a rejection")
    ap.add_argument("--out-dir", default=os.path.join(HERE, "docs"))
    a = ap.parse_args()

    ids = list(range(a.start, a.end + 1))
    ppath = os.path.join(a.out_dir, "papers.json")
    spath = os.path.join(a.out_dir, "status.json")
    prev = load_json(ppath).get("papers", {})
    if not isinstance(prev, dict):
        prev = {}

    jobs, results = queue.Queue(), queue.Queue()
    for pid in ids:
        jobs.put(pid)
    nworkers = max(1, min(a.workers, len(ids)))
    for _ in range(nworkers):
        jobs.put(None)
        threading.Thread(target=worker, args=(a, jobs, results), daemon=True).start()

    stats = dict(public=0, not_public=0, challenge=0, rejected_skipped=0, unknown=0, error=0)
    papers, error_ids, unknown_sample = {}, set(), None
    challenge_ids = set()
    consecutive_challenge, aborted = 0, False
    t0 = time.time()
    for i in range(1, len(ids) + 1):
        pid, body, err = results.get()
        if body is None:
            stats["error"] += 1
            error_ids.add(str(pid))
            print("[%d] error %s" % (pid, err), file=sys.stderr)
        else:
            p = parse(body)
            key = str(pid)
            status = p["status"]
            if status == "challenge":
                stats["challenge"] += 1
                challenge_ids.add(key)
                consecutive_challenge += 1
                if consecutive_challenge >= CHALLENGE_ABORT_AFTER:
                    # The site is answering every request with its browser check.
                    # Stop immediately instead of hammering it for the rest of the sweep.
                    aborted = True
                    print("bot challenge detected on %d consecutive ids; aborting sweep" % consecutive_challenge,
                          file=sys.stderr)
                    break
            else:
                consecutive_challenge = 0
                if status == "public":
                    if REJECT_RE.search(p.get("decision", "")) and not a.include_rejects:
                        stats["rejected_skipped"] += 1  # never republish rejected submissions
                    else:
                        stats["public"] += 1
                        rec = {k: v for k, v in p.items() if k != "status"}
                        rec["first_seen"] = (prev.get(key) or {}).get("first_seen", now_iso())
                        papers[key] = rec
                elif status == "not_public":
                    stats["not_public"] += 1
                else:
                    stats["unknown"] += 1
                    if unknown_sample is None:
                        unknown_sample = (pid, body[:300])
        if i % 500 == 0:
            print("progress %d/%d elapsed %.0fs %s" % (i, len(ids), time.time() - t0, json.dumps(stats)),
                  file=sys.stderr)

    # ids that got an error or a bot-challenge page say nothing about the paper:
    # keep whatever was last known for them instead of dropping it
    for key in error_ids | challenge_ids:
        if key in prev:
            papers[key] = prev[key]

    # alert codes are translated into user-facing text by docs/index.html
    alert = None
    if aborted or (stats["challenge"] > 0.2 * len(ids) and prev):
        alert = "challenge"
    elif stats["unknown"] > 0.5 * len(ids) and prev:
        alert = "unknown_layout"
    elif stats["error"] > 0.5 * len(ids) and prev:
        alert = "request_errors"
    elif not papers and prev:
        alert = "empty"
    if alert and prev:
        pass  # suspicious sweep: keep the previous papers.json untouched
    else:
        old = load_json(ppath)
        if old.get("papers") != papers:
            write_json(ppath, {"source": BASE, "range": [a.start, a.end], "updated_at": now_iso(),
                               "papers": papers})
    write_json(spath, {
        "updated_at": now_iso(), "range": [a.start, a.end],
        "last_run": dict(requests=sum(stats.values()), seconds=round(time.time() - t0, 1),
                         finished=now_iso(), aborted=aborted, workers=nworkers, delay=a.delay, **stats),
        "public_total": len(prev) if (alert and prev) else len(papers), "alert": alert,
    })

    print("requests=%d public=%d run=%s elapsed=%.0fs out=%s"
          % (sum(stats.values()), len(papers), json.dumps(stats), time.time() - t0, a.out_dir))
    if unknown_sample:
        print("[warn] unknown response id=%d: %r" % unknown_sample, file=sys.stderr)
    if alert:
        print("[alert] " + alert, file=sys.stderr)


if __name__ == "__main__":
    main()
