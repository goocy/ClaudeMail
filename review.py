"""Review what ClaudeMail carried over a stretch of days, from the synced mail record.

    python -B review.py                 # the past 7 days, from the mail folder beside this file
    python -B review.py --days 30       # a longer stretch
    python -B review.py --rows rows.json  # also write every message as JSON

Reads every message under mail/<Machine>/desks/<Desk>/ (and its read/ and held/
folders) with its .delivery.json, and the machines' newest ClaudeMail reports from
this machine's Postman spool. Writes nothing unless --rows is given.

What a message's outcome means:
  taken            the session took it from its inbox (recorded by release_holds)
  unwatched        delivered, but the dispatcher stopped watching before a take
                   was seen; it may well have been read (look for a reply)
  untracked        delivered and nothing recorded after (program jobs the porter
                   released end here; whether they ran is in the program's records)
  never-queued     delivered, but the app never put it in the session's inbox
  expired          never delivered before its expiry
  waiting-user     waiting for the user to open or start the session
  pending          no delivery record yet
"""

import argparse
import collections
import datetime
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def parse_args():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--days", type=float, default=7, help="how many days back from now (default 7)")
    p.add_argument("--mail", type=Path, default=HERE / "mail", help="the mail folder (default: mail/ beside this file)")
    p.add_argument("--rows", type=Path, help="also write every message with its outcome to this JSON file")
    return p.parse_args()


def header(md):
    text = md.read_text(encoding="utf-8")
    assert text.startswith("---"), f"no header in {md}"
    block = text.split("---", 2)[1]
    h = {}
    for line in block.splitlines():
        k, sep, v = line.partition(":")
        if sep:
            h[k.strip()] = v.strip()
    return h


def outcome(state, d):
    if d is None:
        return "pending"
    if state == "expired":
        return "expired"
    if state == "waiting for the user":
        return "waiting-user"
    assert state == "delivered", f"unknown state {state!r}"
    if "hold_told" in d:
        return "never-queued"
    if "taken" in d:
        return "taken"
    if "unwatched" in d:
        return "unwatched"
    return "untracked"


def kind(h):
    sender_desk = h["from"].partition(":")[2]
    if h["to"].partition(":")[2] == "Porter":
        return "porter call"
    if sender_desk == "dispatcher":
        return "ClaudeMail notice"
    if "from_session" in h:
        return "session, new" if "session_name" in h else "session"
    return "program job" if "session_name" in h else "program notice"


def load(mail, cutoff):
    first_day = (cutoff - datetime.timedelta(days=1)).strftime("%y%m%d")
    rows = []
    for md in mail.glob("*/desks/*/**/*.md"):
        prefix = md.name[:6]
        if not prefix.isdigit() or prefix < first_day:
            continue
        h = header(md)
        sent = datetime.datetime.fromisoformat(h["sent"])
        if sent < cutoff:
            continue
        rel = md.relative_to(mail).parts
        dj = md.with_name(md.name[:-3] + ".delivery.json")
        d = json.loads(dj.read_text(encoding="utf-8")) if dj.exists() else None
        state = d["state"] if d else ""
        r = dict(machine=rel[0], desk=rel[2], id=h["id"], conversation=h["conversation"], frm=h["from"], to=h["to"],
                 subject=h.get("subject", ""), sent=sent, kind=kind(h), outcome=outcome(state, d), delivery=d or {})
        rows.append(r)
    rows.sort(key=lambda r: r["sent"])
    return rows


def seconds(a, b):
    return (datetime.datetime.fromisoformat(b) - datetime.datetime.fromisoformat(str(a))).total_seconds()


def spread(xs):
    if not xs:
        return "none"
    xs = sorted(xs)
    return f"n {len(xs)}, median {xs[len(xs) // 2]:.0f} s, 90th percentile {xs[min(len(xs) - 1, int(len(xs) * 0.9))]:.0f} s, max {xs[-1]:.0f} s"


def table(title, counter_by_row):
    cols = sorted({c for row in counter_by_row.values() for c in row})
    print(f"\n## {title}\n")
    print("| | " + " | ".join(cols) + " |")
    print("|---" * (len(cols) + 1) + "|")
    for key in sorted(counter_by_row):
        print(f"| {key} | " + " | ".join(str(counter_by_row[key].get(c, "")) for c in cols) + " |")


def spool_state():
    if sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support" / "Postman" / "state"
    else:
        root = Path(os.environ["LOCALAPPDATA"]) / "Postman" / "state"
    assert root.is_dir(), f"no Postman spool at {root}"
    return root


def reports():
    print("\n## Machines, by their newest ClaudeMail report\n")
    for m in sorted(spool_state().iterdir()):
        f = m / "ClaudeMail.json"
        if not f.exists():
            print(f"- {m.name}: no ClaudeMail report")
            continue
        body = json.loads(f.read_text(encoding="utf-8"))
        body = body.get("body", body)
        und = body["undelivered"]
        print(f"- {m.name}: report of {body['updated'][:16]}, mail.py {body['version'].split('-')[1].split('+')[0]} bytes,"
              f" {und['count']} undelivered ({und['waiting_for_user']} waiting for the user), {len(body['sessions'])} sessions known"
              + (f", settings problem: {body['settings_problem']}" if body["settings_problem"] else "")
              + (", NEW CODE DOES NOT COMPILE" if body["new_code_does_not_compile"] else ""))


def main():
    a = parse_args()
    now = datetime.datetime.now().astimezone()
    cutoff = now - datetime.timedelta(days=a.days)
    rows = load(a.mail, cutoff)
    print(f"# ClaudeMail review, {cutoff:%Y-%m-%d %H:%M} to {now:%Y-%m-%d %H:%M}\n")
    print(f"{len(rows)} messages.")

    t = collections.defaultdict(collections.Counter)
    for r in rows:
        t[r["kind"]][r["outcome"]] += 1
    table("Outcome by kind", t)

    t = collections.defaultdict(collections.Counter)
    for r in rows:
        if r["kind"] != "porter call":
            t[r["machine"] + (", new session" if r["kind"] in ("session, new", "program job") else "")][r["outcome"]] += 1
    table("Outcome by receiving machine (porter calls left out)", t)

    t = collections.defaultdict(collections.Counter)
    for r in rows:
        if r["kind"] != "porter call":
            t[r["sent"].strftime("%Y-%m-%d")][r["outcome"]] += 1
    table("Outcome by day sent (porter calls left out)", t)

    print("\n## Timing\n")
    real = [r for r in rows if r["kind"] != "porter call"]
    print("- sent to delivered: " + spread([seconds(r["sent"], r["delivery"]["delivered_at"]) for r in real if "delivered_at" in r["delivery"]]))
    print("- delivered to taken: " + spread([seconds(r["delivery"]["delivered_at"], r["delivery"]["taken"]) for r in real if r["outcome"] == "taken"]))

    print("\n## Why mail failed\n")
    c = collections.Counter()
    for r in rows:
        if r["outcome"] in ("expired", "never-queued", "waiting-user"):
            d = r["delivery"]
            c[(r["machine"], r["outcome"], (d.get("hold_reason") or d.get("reason")).partition(" (")[0])] += 1
    for (machine, o, why), n in c.most_common():
        print(f"- {n} x {machine}, {o}: {why}")

    print("\n## Mail between sessions that got no reply from the receiving desk\n")
    by_conv = collections.defaultdict(list)
    for r in rows:
        by_conv[r["conversation"]].append(r)
    answered = collections.Counter()
    for r in rows:
        if r["kind"] not in ("session", "session, new"):
            continue
        replied = any(x["sent"] > r["sent"] and x["frm"] == r["to"] for x in by_conv[r["conversation"]])
        answered[replied] += 1
        if not replied and not r["subject"].startswith("Re:"):
            print(f"- {r['sent']:%m-%d %H:%M} {r['frm']} -> {r['to']} ({r['outcome']}): {r['subject'][:80]}")
    print(f"\n{answered[True]} of {answered[True] + answered[False]} messages between sessions got a reply in the record (replies that close a thread count as unanswered).")

    print("\n## Jobs sent more than once (same subject)\n")
    c = collections.Counter((r["machine"], r["subject"]) for r in rows if r["kind"] == "program job")
    for (machine, subject), n in c.most_common():
        if n > 1:
            last = [r for r in rows if r["kind"] == "program job" and r["subject"] == subject][-1]
            print(f"- {n} x {machine}: {subject[:80]} (last: {last['outcome']})")

    reports()

    if a.rows:
        a.rows.write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
        print(f"\nRows written to {a.rows}")


main()
