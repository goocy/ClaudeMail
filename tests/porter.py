"""The porter: held_since, porter_of and release_holds on a scratch mailbox and scratch transcripts.

Since desktop app 19.9903 a session the app imported by claude://resume keeps ClaudeMail's mail unread (an enqueue with
no dequeue) until the app sends it a first message; the dispatcher then mails the machine's porter session, which calls
the app's send_message (decision 261211-1, option 4). This checks the hold detection on transcript records, which
session is the porter, and each path of release_holds: the porter is called once, a session that took its mail is marked
taken, the user is told when no porter runs or the porter did not release it in time, and mail whose enqueue has left
the transcript's tail stops being watched. Touches nothing outside a temporary folder; notifications are recorded, not
shown.

    python -B tests/porter.py [path to mail.py]    (default: the live one beside this folder)
"""
import datetime, importlib.util, json, shutil, sys, tempfile
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "mail.py").resolve()
spec = importlib.util.spec_from_file_location("mail_under_test", SCRIPT)
mail = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mail)
scratch = Path(tempfile.mkdtemp(prefix="claudemail-porter-"))
mail.MAILBOX_ROOT = scratch / "mail"
mail.LOG_DIR = scratch / "logs"
mail.NOTICES_FILE = scratch / "notices.json"
notified, told, bodies = [], [], []
mail.notify = lambda machine, title, body: (notified.append(title), bodies.append(body))
mail.notice_to_sender = lambda machine, desk, message, header, what, advice: told.append(what)
transcripts = {}
mail.transcript_of = lambda session: transcripts.get(session)

failures = []


def expect(label: str, got, wanted) -> None:
    ok = got == wanted
    print(("PASS " if ok else "FAIL ") + label + ("" if ok else "  got " + repr(got) + ", wanted " + repr(wanted)))
    if not ok:
        failures.append(label)


def stamp(seconds_ago: float) -> str:
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (moment.microsecond // 1000)


def write_transcript(session: str, records: list) -> Path:
    path = scratch / "projects" / (session + ".jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    transcripts[session] = path
    return path


def enqueue(text: str, seconds_ago: float) -> dict:
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": stamp(seconds_ago), "content": text}


def op(operation: str, seconds_ago: float) -> dict:
    return {"type": "queue-operation", "operation": operation, "timestamp": stamp(seconds_ago), "content": ""}


RENAME = [enqueue("/rename Job", 100), op("dequeue", 100), {"type": "user", "timestamp": stamp(100), "message": {}}]
MAIL = "ClaudeMail from Moosfels:LifeCoordinator ...\n--- ClaudeMail 261211-1-Test-aaaa: A program sent this."

try:
    # held_since on transcript records
    path = write_transcript("held", RENAME + [enqueue(MAIL, 40), {"type": "data-flow-records"}])
    expect("an enqueue with nothing after it is held", mail.held_since(path, "261211-1-Test-aaaa"), mail.tail_records(path)[3]["timestamp"])
    path = write_transcript("taken", RENAME + [enqueue(MAIL, 40), op("dequeue", 39), {"type": "user", "timestamp": stamp(39)}])
    expect("a dequeue after it means taken", mail.held_since(path, "261211-1-Test-aaaa"), "")
    path = write_transcript("absorbed", RENAME + [enqueue(MAIL, 40), op("remove", 39)])
    expect("a remove after it means taken", mail.held_since(path, "261211-1-Test-aaaa"), "")
    path = write_transcript("two", RENAME + [enqueue(MAIL, 40), enqueue("another message", 20)])
    expect("a second enqueue keeps it held", mail.held_since(path, "261211-1-Test-aaaa") != "", True)
    expect("a message that is not there is None", mail.held_since(path, "261211-1-Test-bbbb"), None)
    expect("transcript_age reads a Z stamp", 35 < mail.transcript_age(stamp(40)) < 45, True)

    # porter_of: the newest unarchived session with a conversation on the Porter desk
    porter_dir = scratch / "porter"
    porter_dir.mkdir()
    (porter_dir / ".desk").write_text("Porter\n", encoding="utf-8")
    other_dir = scratch / "elsewhere"
    other_dir.mkdir()
    desktop = {"local_p1": {"sessionId": "local_p1", "cliSessionId": "p1", "cwd": str(porter_dir), "lastActivityAt": 1000, "isArchived": False},
               "local_p2": {"sessionId": "local_p2", "cliSessionId": "p2", "cwd": str(porter_dir), "lastActivityAt": 3000, "isArchived": True},
               "local_p3": {"sessionId": "local_p3", "cwd": str(porter_dir), "lastActivityAt": 4000, "isArchived": False},
               "local_job": {"sessionId": "local_job", "cliSessionId": "job", "cwd": str(other_dir), "title": "Job", "lastActivityAt": 2000,
                             "isArchived": False}}
    running = {"job": {"sessionId": "job", "status": "idle"}, "local_p1": {"sessionId": "p1", "status": "idle"},
               "local_p3": {"sessionId": "p3", "status": "idle"}}
    expect("the porter is the newest unarchived one with a conversation", mail.porter_of(desktop, running)["sessionId"], "local_p1")
    expect("no porter on a machine without one", mail.porter_of({"local_job": desktop["local_job"]}, running), None)
    expect("a porter without a process is no porter", mail.porter_of(desktop, {"job": running["job"]}), None)

    # release_holds
    read = mail.desk_dir("Testbox", "LifeCoordinator") / mail.READ
    read.mkdir(parents=True)
    config = {"open_minutes": 3, "porter_wait_minutes": 45}

    def delivered(name: str, seconds_ago: float, **extra) -> Path:
        message = read / (name + ".md")
        message.write_text(mail.format_message({"from": "Moosfels:LifeCoordinator", "from_session": "local_x", "subject": "Job",
                                                "sent": mail.now_iso(), "id": name}, "Do the job."), encoding="utf-8")
        at = (datetime.datetime.now().astimezone() - datetime.timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")
        mail.write_status(message, dict({"state": "delivered", "arrived": at, "expires": at, "delivered_to": "job",
                                         "delivered_at": at}, **extra))
        return message

    message = delivered("261211-1-Test-aaaa", 40)
    write_transcript("job", RENAME + [enqueue(MAIL, 10)])
    mail.release_holds("Testbox", running, desktop, config)
    expect("a hold younger than HOLD_SECONDS waits", "porter_called" in mail.read_status(message), False)

    write_transcript("job", RENAME + [enqueue(MAIL, 40)])
    mail.release_holds("Testbox", running, desktop, config)
    status = mail.read_status(message)
    calls = list(mail.desk_dir("Testbox", mail.PORTER_DESK).glob("*.md"))
    expect("the porter is called once", len(calls), 1)
    header, body = mail.read_message(calls[0])
    expect("the call goes to the porter session", header["for_session"], "local_p1")
    expect("the call is the dispatcher's", header["from"], "Testbox:" + mail.DISPATCHER)
    expect("the call names the target", "local_job" in header["subject"] and mail.RELEASE_TEXT in body, True)
    expect("the status records the call", status["porter_call"], calls[0].stem)
    mail.release_holds("Testbox", running, desktop, config)
    expect("no second call while it waits", len(list(mail.desk_dir("Testbox", mail.PORTER_DESK).glob("*.md"))), 1)

    write_transcript("job", RENAME + [enqueue(MAIL, 40), enqueue(mail.RELEASE_TEXT, 2), op("dequeue", 1)])
    mail.release_holds("Testbox", running, desktop, config)
    expect("released mail is marked taken", "taken" in mail.read_status(message), True)
    expect("nobody was told about it", (notified, told), ([], []))

    message = delivered("261211-1-Test-cccc", 300, porter_called=(datetime.datetime.now().astimezone()
                                                                   - datetime.timedelta(minutes=4)).isoformat(timespec="seconds"))
    write_transcript("job", RENAME + [enqueue(MAIL.replace("aaaa", "cccc"), 300)])
    mail.release_holds("Testbox", running, desktop, config)
    status = mail.read_status(message)
    expect("the user is told when the porter did not release it", "hold_told" in status and "did not release" in status["hold_reason"], True)
    expect("the user and the sender are told once", (len(notified), len(told)), (1, 1))
    mail.release_holds("Testbox", running, desktop, config)
    expect("and not twice", (len(notified), len(told)), (1, 1))

    message = delivered("261211-1-Test-dddd", 60)
    write_transcript("job", RENAME + [enqueue(MAIL.replace("aaaa", "dddd"), 60)])
    told_before = len(notified)
    mail.release_holds("Testbox", running, {"local_job": desktop["local_job"]}, config)
    status = mail.read_status(message)
    expect("without a live porter it is left for the porter routine", "porter_due" in status and "hold_told" not in status, True)
    expect("and nobody is told yet", len(notified), told_before)
    expect("porter_work lists it for release", mail.porter_work("Testbox", running, {"local_job": desktop["local_job"]}),
           [("release", "local_job", "Job")])
    mail.write_status(message, dict(status, porter_due=(datetime.datetime.now().astimezone()
                                                        - datetime.timedelta(minutes=50)).isoformat(timespec="seconds")))
    mail.release_holds("Testbox", running, {"local_job": desktop["local_job"]}, config)
    status = mail.read_status(message)
    expect("the user is told when the routine did not release it in time", "hold_told" in status
           and "porter routine did not release" in status["hold_reason"], True)
    expect("porter_work no longer lists it", mail.porter_work("Testbox", running, {"local_job": desktop["local_job"]}), [])

    # porter_work: a session opened for mail that has no process is listed to start, once
    desk = mail.desk_dir("Testbox", "Home")
    desk.mkdir(parents=True)
    for name in ("261219-1-Test-hhhh", "261219-1-Test-iiii"):
        waiting = desk / (name + ".md")
        waiting.write_text(mail.format_message({"from": "Mistral:Home", "subject": "Job", "sent": mail.now_iso(), "id": name},
                                               "Do it."), encoding="utf-8")
        mail.write_status(waiting, {"state": "opening", "session": "new1", "opened": mail.now_iso()})
    new_desktop = dict(desktop, local_new1={"sessionId": "local_new1", "cliSessionId": "new1", "cwd": str(other_dir),
                                            "title": "New job", "lastActivityAt": 5000, "isArchived": False})
    expect("a new session without a process is listed to start, once", mail.porter_work("Testbox", running, new_desktop),
           [("start", "local_new1", "New job")])
    expect("not once it has a process", mail.porter_work("Testbox", dict(running, new1={"sessionId": "new1"}), new_desktop), [])
    expect("not before the app has its record", mail.porter_work("Testbox", running, desktop), [])

    # porter_work: a routine a program asked for (LifeCoordinator's src/jobs.py)
    mail.RUN_REQUESTS = scratch / "run-requests"
    mail.RUN_REQUESTS.mkdir()
    (mail.RUN_REQUESTS / "lc-daily-reader").touch()
    expect("a run request is listed to run", mail.porter_work("Testbox", running, desktop), [("run", "lc-daily-reader", "")])
    (mail.RUN_REQUESTS / "Bad name;x").touch()
    try:
        mail.porter_work("Testbox", running, desktop)
        expect("a request that is no routine id stops it", "no error", "AssertionError")
    except AssertionError:
        expect("a request that is no routine id stops it", "AssertionError", "AssertionError")

    message = delivered("261211-1-Test-eeee", 120)
    write_transcript("job", RENAME + [{"type": "assistant", "timestamp": stamp(5)}])
    mail.release_holds("Testbox", running, desktop, config)
    expect("mail whose enqueue left the tail is no longer watched", "unwatched" in mail.read_status(message), True)

    message = delivered("261217-1-Test-gggg", 120)
    write_transcript("job", [{"type": "user", "timestamp": stamp(400)}])     # the rename, from before the delivery
    told_before = len(notified)
    mail.release_holds("Testbox", running, desktop, config)
    status = mail.read_status(message)
    expect("mail the app never queued is not marked unwatched", "unwatched" in status, False)
    expect("and the user is told that it was never queued", "never put it" in status.get("hold_reason", ""), True)
    expect("the user is notified once for it", len(notified) == told_before + 1, True)

    message = delivered("261211-1-Test-ffff", 120)
    write_transcript("job", RENAME + [enqueue(MAIL.replace("aaaa", "ffff"), 120)])
    mail.release_holds("Testbox", {"job": {"sessionId": "job", "status": "busy"}}, desktop, config)
    expect("a busy session is left alone", set(mail.read_status(message)) & {"porter_called", "hold_told", "unwatched"}, set())

    # notify_cause: one notification per desk and cause every notice_quiet_hours (D-261219-1)
    before = len(notified)
    mail.notify_cause("Testbox", "LifeCoordinator", "the app did not start the session (1 of its sessions)", "first", "body")
    mail.notify_cause("Testbox", "LifeCoordinator", "the app did not start the session (5 of its sessions)", "second", "body")
    expect("the same cause on the same desk notifies once", notified[before:], ["first"])
    mail.notify_cause("Testbox", "Home", "the app did not start the session (1 of its sessions)", "other desk", "body")
    mail.notify_cause("Testbox", "LifeCoordinator", "its delivery did not end within 150 s", "other cause", "body")
    expect("another desk or cause notifies on its own", notified[before + 1:], ["other desk", "other cause"])
    seen = mail.read_json(mail.NOTICES_FILE)
    key = "LifeCoordinator|the app did not start the session"
    seen[key]["at"] = (datetime.datetime.now().astimezone() - datetime.timedelta(hours=7)).isoformat(timespec="seconds")
    mail.write_json(mail.NOTICES_FILE, seen)
    mail.notify_cause("Testbox", "LifeCoordinator", "the app did not start the session (2 of its sessions)", "after the quiet", "body")
    expect("after notice_quiet_hours it notifies again", notified[-1], "after the quiet")
    expect("and counts the ones it kept quiet", "1 more like this" in bodies[-1], True)
finally:
    shutil.rmtree(scratch)

print(("FAILED " + str(len(failures)) + ": " + ", ".join(failures)) if failures else "all passed")
sys.exit(1 if failures else 0)
