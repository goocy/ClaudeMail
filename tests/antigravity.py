"""Antigravity 2.0 support: whoami, sessions, hook, send --client antigravity, delivery, reply routing, and usage-limit bypass.

Runs on Windows and macOS using only the Python standard library, a local HTTPServer faking ConversationService,
a fake agentapi executable, and a scratch ResilioSync + home directory. Exit 0: passed.

    python -B tests/antigravity.py [path to mail.py]    (default: the live one beside this folder)
"""
import datetime
import http.server
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "mail.py").resolve()
HERE = Path(__file__).resolve().parent
failures = []


def expect(label: str, cond: bool, detail="") -> None:
    print(("PASS " if cond else "FAIL ") + label + ("" if cond else "  " + str(detail)))
    if not cond:
        failures.append(label)


def load_mail(script_path: Path):
    if str(script_path.parent) not in sys.path:
        sys.path.insert(0, str(script_path.parent))
    spec = importlib.util.spec_from_file_location("mail_under_test", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def file_uri(path: Path) -> str:
    return path.resolve().as_uri()


def make_fake_state():
    return {
        "projects": {},
        "conversations": {},
        "send_calls": [],
        "create_calls": [],
        "update_calls": [],
        "csrf": "test-csrf-token-123",
    }


def start_fake_server(state: dict):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            if self.headers.get("x-antigravity-csrf-token") != state["csrf"]:
                self.send_response(403)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            method = self.path.rsplit("/", 1)[-1]
            if method == "ListConversations":
                include_archived = bool(body.get("includeArchived"))
                items = [
                    c for c in state["conversations"].values()
                    if include_archived or not (c.get("annotations") or {}).get("archived")
                ]
                out = {"conversations": items, "nextPageToken": ""}
                code = 200
            elif method == "GetConversation":
                cid = body.get("conversationId", "")
                if cid in state["conversations"]:
                    out = state["conversations"][cid]
                    code = 200
                else:
                    out = {"code": "not_found", "message": "not_found: conversation " + cid + " not found"}
                    code = 404
            elif method == "CreateConversation":
                state["create_calls"].append(body)
                cid = str(uuid.uuid4())
                now = "2026-12-08T23:50:00.123456789Z"
                prompt_text = ""
                if body.get("prompt"):
                    prompt_text = body["prompt"][0].get("text", "")
                conv = {
                    "id": cid,
                    "metadata": {"createTime": now, "projectId": body.get("projectId") or "outside-of-project",
                                 "rootConversationId": cid},
                    "annotations": {"title": body.get("title", ""), "archived": False},
                    "state": {"summary": prompt_text[:80], "runState": "RUN_STATE_IDLE", "updateTime": now},
                }
                state["conversations"][cid] = conv
                out = {"conversation": conv}
                code = 200
            elif method == "UpdateConversation":
                state["update_calls"].append(body)
                cid = body["conversationId"]
                conv = state["conversations"][cid]
                conv["annotations"].update(body.get("annotations") or {})
                out = conv
                code = 200
            else:
                out = {"code": "unimplemented"}
                code = 404
            raw = json.dumps(out).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def main() -> None:
    scratch = Path(tempfile.mkdtemp(prefix="claudemail-ag-"))
    server = None
    try:
        root = scratch / "ResilioSync"
        svc = root / "Services" / "ClaudeMail"
        home = scratch / "home"
        appdata = home / "AppData" / "Roaming"
        localappdata = home / "AppData" / "Local"
        for d in [
            svc / "config",
            home / ".claude" / "sessions",
            home / ".claude" / "claudemail" / "logs",
            home / ".gemini" / "antigravity" / "daemon",
            home / ".gemini" / "config" / "projects",
            appdata / "Claude" / "claude-code-sessions" / "acct" / "org",
            localappdata / "Claude" / "logs",
        ]:
            d.mkdir(parents=True, exist_ok=True)
        (appdata / "Claude" / "config.json").write_text(json.dumps({"lastKnownAccountUuid": "acct"}), encoding="utf-8")

        proj_bar = root / "Services" / "Bar"
        proj_git = root / "Projects" / "260101 GitProj"
        proj_unreg = root / "Projects" / "260202 NoAgProject"
        proj_bar.mkdir(parents=True)
        proj_git.mkdir(parents=True)
        proj_unreg.mkdir(parents=True)

        shutil.copy(SCRIPT, svc / "mail.py")
        shutil.copy(SCRIPT.parent / "signed_mail.py", svc / "signed_mail.py")
        defaults_src = SCRIPT.parent / "config" / "defaults.json"
        if not defaults_src.is_file():
            defaults_src = HERE.parent / "config" / "defaults.json"
        cfg = json.loads(defaults_src.read_text(encoding="utf-8"))
        cfg["reports_via"] = "files"
        (svc / "config" / "defaults.json").write_text(json.dumps(cfg), encoding="utf-8")

        # Fake agentapi binary
        fake_py = scratch / "fake_agentapi.py"
        send_log = scratch / "agentapi_calls.jsonl"
        fake_py.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "assert args[:2] == ['agentapi', 'send-message'], args\n"
            "assert '--as-user' not in args, args\n"
            "assert 'ANTIGRAVITY_CONVERSATION_ID' not in os.environ, 'leaked sender id'\n"
            "assert os.environ.get('ANTIGRAVITY_LS_ADDRESS'), 'missing LS address'\n"
            "assert os.environ.get('ANTIGRAVITY_CSRF_TOKEN'), 'missing CSRF token'\n"
            "title = ''\n"
            "rest = []\n"
            "for a in args[2:]:\n"
            "    if a.startswith('--title='):\n"
            "        title = a[len('--title='):]\n"
            "    else:\n"
            "        rest.append(a)\n"
            "rec = {'title': title, 'recipient': rest[0], 'content': rest[1]}\n"
            "with open(" + repr(str(send_log)) + ", 'a', encoding='utf-8') as fh:\n"
            "    fh.write(json.dumps(rec) + '\\n')\n"
            "print(json.dumps({'response': {'sendMessage': {'recipientId': rest[0], 'content': rest[1]}}}))\n",
            encoding="utf-8",
        )
        real_run = subprocess.run
        if sys.platform == "win32":
            exe = fake_py
        else:
            exe = scratch / "fake_agentapi"
            exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "{fake_py}" "$@"\n', encoding="utf-8")
            exe.chmod(0o755)

        state = make_fake_state()
        server = start_fake_server(state)
        port = server.server_address[1]

        pid_bar = "11111111-1111-1111-1111-111111111111"
        pid_git = "22222222-2222-2222-2222-222222222222"
        (home / ".gemini" / "config" / "projects" / f"{pid_bar}.json").write_text(
            json.dumps({"id": pid_bar, "name": "Bar", "projectResources": {"resources": [{"folderUri": file_uri(proj_bar)}]}}),
            encoding="utf-8",
        )
        (home / ".gemini" / "config" / "projects" / f"{pid_git}.json").write_text(
            json.dumps({"id": pid_git, "name": "GitProj", "projectResources": {"resources": [{"gitFolder": {"folderUri": file_uri(proj_git)}}]}}),
            encoding="utf-8",
        )

        # Write one stale hub (dead pid) and one live hub (our own pid)
        hub_dir = home / ".gemini" / "antigravity" / "daemon"
        (hub_dir / "hub_11111.json").write_text(
            json.dumps({"pid": 9999999, "httpPort": 11111, "csrfToken": "dead"}), encoding="utf-8"
        )
        hub_live = hub_dir / f"hub_{port}.json"
        hub_live.write_text(
            json.dumps({"pid": os.getpid(), "httpPort": port, "csrfToken": state["csrf"], "lsVersion": "2.38.0"}),
            encoding="utf-8",
        )

        # Seed existing Antigravity conversations (1 idle in Bar, 1 running in GitProj, 1 archived in Bar)
        cid_bar = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        cid_git = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        cid_arch = "cccccccc-cccc-cccc-cccc-cccccccccccc"
        state["conversations"][cid_bar] = {
            "id": cid_bar,
            "metadata": {"createTime": "2026-12-08T10:00:00Z", "projectId": pid_bar, "rootConversationId": cid_bar},
            "annotations": {"title": "Bar AG Task", "archived": False},
            "state": {"summary": "Working on Bar", "runState": "RUN_STATE_IDLE", "updateTime": "2026-12-08T20:00:00.123456789Z"},
        }
        state["conversations"][cid_git] = {
            "id": cid_git,
            "metadata": {"createTime": "2026-12-08T11:00:00Z", "projectId": pid_git, "rootConversationId": cid_git},
            "annotations": {"title": "GitProj AG Task", "archived": False},
            "state": {"summary": "Running git build", "runState": "RUN_STATE_RUNNING", "updateTime": "2026-12-08T21:00:00Z"},
        }
        state["conversations"][cid_arch] = {
            "id": cid_arch,
            "metadata": {"createTime": "2026-12-07T11:00:00Z", "projectId": pid_bar, "rootConversationId": cid_arch},
            "annotations": {"title": "Archived AG Task", "archived": True},
            "state": {"summary": "Done earlier", "runState": "RUN_STATE_IDLE", "updateTime": "2026-12-07T12:00:00Z"},
        }

        # Seed SQLite summaries DB for closed-app fallback test
        db_path = home / ".gemini" / "antigravity" / "conversation_summaries.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "CREATE TABLE conversation_summaries (conversation_id text PRIMARY KEY, title text, preview text, "
            "workspace_uris text, status text, source text, project_id text, agent_name text, "
            "parent_conversation_id text, nesting_depth integer, battle_id text, winning_conversation_id text, "
            "not_fully_idle numeric, killed numeric, last_user_input_time datetime, last_user_input_step_index integer, "
            "app_data_dir text, raw_summary blob, group_id text, last_modified_time datetime)"
        )
        conn.execute("CREATE TABLE conversations_fts (conversation_id text, archived integer)")
        conn.execute(
            "INSERT INTO conversation_summaries (conversation_id, title, preview, workspace_uris, project_id, parent_conversation_id, killed, last_modified_time) "
            "VALUES (?, ?, ?, ?, ?, '', 0, ?)",
            (cid_bar, "Bar AG Task", "Working on Bar", json.dumps([file_uri(proj_bar)]), pid_bar, "2026-12-08 20:00:00.1234567+00:00"),
        )
        conn.execute("INSERT INTO conversations_fts VALUES (?, 0)", (cid_bar,))
        conn.execute(
            "INSERT INTO conversation_summaries (conversation_id, title, preview, workspace_uris, project_id, parent_conversation_id, killed, last_modified_time) "
            "VALUES (?, ?, ?, ?, ?, '', 0, ?)",
            (cid_arch, "Archived AG Task", "Done earlier", json.dumps([file_uri(proj_bar)]), pid_bar, "2026-12-07 12:00:00+00:00"),
        )
        conn.execute("INSERT INTO conversations_fts VALUES (?, 1)", (cid_arch,))
        conn.commit()
        conn.close()

        # Seed one Claude Desktop running session in Bar to test same-machine Claude <-> Antigravity routing
        claude_sid = "dddddddd-dddd-dddd-dddd-dddddddddddd"
        (appdata / "Claude" / "claude-code-sessions" / "acct" / "org" / f"local_{claude_sid}.json").write_text(
            json.dumps({"sessionId": f"local_{claude_sid}", "cliSessionId": claude_sid, "cwd": str(proj_bar),
                        "title": "Bar Claude Task", "isArchived": False, "lastActivityAt": int(time.time() * 1000)}),
            encoding="utf-8",
        )
        (home / ".claude" / "sessions" / f"{os.getpid()}.json").write_text(
            json.dumps({"pid": os.getpid(), "sessionId": claude_sid, "hostSessionId": f"local_{claude_sid}",
                        "cwd": str(proj_bar), "startedAt": int(time.time() * 1000), "status": "idle",
                        "messagingSocketPath": "fake", "name": "Bar Claude", "entrypoint": "claude-desktop"}),
            encoding="utf-8",
        )

        env = dict(
            os.environ,
            HOME=str(home),
            USERPROFILE=str(home),
            APPDATA=str(appdata),
            LOCALAPPDATA=str(localappdata),
            CLAUDE_MAILBOX_MACHINE="Stahlwerk",
            ANTIGRAVITY_APP_DATA_DIR=str(home / ".gemini" / "antigravity"),
            ANTIGRAVITY_AGENTAPI_EXE=str(exe),
        )
        for k in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_HOST_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID"):
            env.pop(k, None)

        def run_mail(args_list, extra_env=None, stdin_text=None, cwd=None):
            e = dict(env, **(extra_env or {}))
            return subprocess.run(
                [sys.executable, "-B", str(svc / "mail.py")] + args_list,
                env=e, input=stdin_text, cwd=str(cwd or proj_bar),
                capture_output=True, encoding="utf-8", errors="replace", timeout=30,
            )

        # 1. whoami inside Antigravity
        r = run_mail(["whoami"], extra_env={"ANTIGRAVITY_CONVERSATION_ID": cid_bar})
        expect("1. whoami sees ag_ session", r.returncode == 0 and f"session ag_{cid_bar}" in r.stdout and "desk    Stahlwerk:Bar" in r.stdout, r.stdout + r.stderr)

        # 2. hook accepts Antigravity camelCase JSON and writes session file
        hook_in = json.dumps({"conversationId": cid_bar, "workspacePaths": [str(proj_bar)], "cwd": str(proj_bar)})
        (home / ".claude" / "claudemail" / "kick.json").write_text(
            json.dumps({"at": datetime.datetime.now().astimezone().isoformat()}), encoding="utf-8"
        )
        r = run_mail(["hook"], stdin_text=hook_in)
        sess_file = home / ".claude" / "claudemail" / "sessions" / f"ag_{cid_bar}.json"
        expect("2. hook writes ag_ session file and valid JSON",
               r.returncode == 0 and r.stdout.strip() == "{}" and sess_file.is_file() and json.loads(sess_file.read_text())["desk"] == "Bar",
               r.stdout + r.stderr)

        # 3. sessions merges Claude + Antigravity and resolves gitFolder projects
        r = run_mail(["sessions", "Stahlwerk"])
        expect("3. sessions lists ag_bar idle, ag_git busy, and Claude local_",
               r.returncode == 0
               and f"ag_{cid_bar}" in r.stdout and "idle" in r.stdout
               and f"ag_{cid_git}" in r.stdout and "busy" in r.stdout
               and f"local_{claude_sid}" in r.stdout
               and cid_arch not in r.stdout,
               r.stdout + r.stderr)

        # 4. send --new --client antigravity and deliver via CreateConversation
        body1 = scratch / "body1.md"
        body1.write_text("Please check Bar.", encoding="utf-8")
        r = run_mail(["send", "--to", "Stahlwerk:Bar", "--new", "--client", "antigravity", "--name", "New AG Worker",
                      "--subject", "Hello AG", "--body-file", str(body1)],
                     extra_env={"CLAUDE_CODE_SESSION_ID": claude_sid, "CLAUDE_CODE_HOST_SESSION_ID": f"local_{claude_sid}"})
        expect("4a. send --new --client antigravity succeeds", r.returncode == 0, r.stdout + r.stderr)

        # Load modified mail module in-process (after reloading env/paths? better: run deliver via subprocess or monkeypatch module)
        mail_mod = load_mail(svc / "mail.py")
        mail_mod.SYNC_ROOT = root
        mail_mod.MAILBOX_ROOT = svc / "mail"
        mail_mod.CONFIG_DIR = svc / "config"
        mail_mod.LOCAL_DIR = home / ".claude" / "claudemail"
        mail_mod.LOG_DIR = mail_mod.LOCAL_DIR / "logs"
        mail_mod.REGISTRY_DIR = home / ".claude" / "sessions"
        mail_mod.APP_DIR = appdata / "Claude"
        mail_mod.AG_APP_DATA_DIR = home / ".gemini" / "antigravity"
        mail_mod.AG_CONFIG_DIR = home / ".gemini" / "config"
        mail_mod.AG_DAEMON_DIR = mail_mod.AG_APP_DATA_DIR / "daemon"
        mail_mod.AG_PROJECTS_DIR = mail_mod.AG_CONFIG_DIR / "projects"
        mail_mod.AG_SUMMARIES_DB = mail_mod.AG_APP_DATA_DIR / "conversation_summaries.db"
        if sys.platform == "win32":
            orig_run = mail_mod.subprocess.run
            def win_run(argv, *a, **kw):
                if argv and str(argv[0]) == str(exe):
                    argv = [sys.executable, "-B", str(fake_py)] + list(argv[1:])
                return orig_run(argv, *a, **kw)
            mail_mod.subprocess.run = win_run

        os.environ["ANTIGRAVITY_AGENTAPI_EXE"] = str(exe)
        loaded_cfg = mail_mod.load_config()
        ag_map = mail_mod.ag_sessions()
        msgs_bar = mail_mod.waiting_in(mail_mod.desk_dir("Stahlwerk", "Bar"))
        expect("4b. one waiting message on Bar", len(msgs_bar) == 1, msgs_bar)
        if msgs_bar:
            mail_mod.deliver("Stahlwerk", "Bar", msgs_bar[0], loaded_cfg, {}, {}, {}, ag_map)
            read_msgs = mail_mod.waiting_in(mail_mod.desk_dir("Stahlwerk", "Bar") / "read")
            st1 = mail_mod.read_status(read_msgs[0]) if read_msgs else {}
            expect("4c. CreateConversation delivered new ag_ session",
                   len(read_msgs) == 1 and st1.get("state") == "delivered" and st1.get("delivered_to", "").startswith("ag_")
                   and len(state["create_calls"]) == 1 and state["create_calls"][0]["projectId"] == pid_bar
                   and state["create_calls"][0]["title"] == "New AG Worker",
                   (st1, state["create_calls"]))

        # 5. send --for-session <8 chars> to existing idle Antigravity session & archived session
        body2 = scratch / "body2.md"
        body2.write_text("Followup to Bar AG.", encoding="utf-8")
        r = run_mail(["send", "--to", "Stahlwerk:Bar", "--for-session", cid_bar[:8],
                      "--subject", "Existing AG", "--body-file", str(body2)],
                     extra_env={"CLAUDE_CODE_SESSION_ID": claude_sid, "CLAUDE_CODE_HOST_SESSION_ID": f"local_{claude_sid}"})
        expect("5a. send --for-session to same-machine ag_ is NOT refused by SendMessage rule", r.returncode == 0, r.stdout + r.stderr)
        msgs_bar = mail_mod.waiting_in(mail_mod.desk_dir("Stahlwerk", "Bar"))
        if msgs_bar:
            mail_mod.deliver("Stahlwerk", "Bar", msgs_bar[0], loaded_cfg, {}, {}, {}, ag_map)
            calls = [json.loads(l) for l in send_log.read_text(encoding="utf-8").splitlines()]
            expect("5b. agentapi send-message delivered to cid_bar",
                   len(calls) == 1 and calls[0]["recipient"] == cid_bar and "Followup to Bar AG." in calls[0]["content"],
                   calls)

        # Unarchive on direct send to archived ag_
        body3 = scratch / "body3.md"
        body3.write_text("Wake archived AG.", encoding="utf-8")
        r = run_mail(["send", "--to", "Stahlwerk:Bar", "--for-session", f"ag_{cid_arch}",
                      "--subject", "Archived AG", "--body-file", str(body3)],
                     extra_env={"CLAUDE_CODE_SESSION_ID": claude_sid, "CLAUDE_CODE_HOST_SESSION_ID": f"local_{claude_sid}"})
        expect("5c. send to full archived ag_ id succeeds", r.returncode == 0, r.stdout + r.stderr)
        msgs_bar = mail_mod.waiting_in(mail_mod.desk_dir("Stahlwerk", "Bar"))
        if msgs_bar:
            mail_mod.deliver("Stahlwerk", "Bar", msgs_bar[0], loaded_cfg, {}, {}, {}, ag_map)
            expect("5d. archived conversation unarchived before delivery",
                   len(state["update_calls"]) == 1 and state["update_calls"][0]["conversationId"] == cid_arch
                   and state["conversations"][cid_arch]["annotations"]["archived"] is False,
                   state["update_calls"])

        # 6. send --reply-to from Antigravity to Claude, and from Claude to Antigravity
        body4 = scratch / "body4.md"
        body4.write_text("Question from AG.", encoding="utf-8")
        r = run_mail(["send", "--to", "Stahlwerk:GitProj", "--new", "--client", "antigravity", "--name", "AG Sender",
                      "--subject", "AG Question", "--body-file", str(body4)],
                     extra_env={"ANTIGRAVITY_CONVERSATION_ID": cid_bar})
        expect("6a. Antigravity session can send mail with from_session", r.returncode == 0, r.stdout + r.stderr)
        msgs_git = mail_mod.waiting_in(mail_mod.desk_dir("Stahlwerk", "GitProj"))
        if msgs_git:
            mail_mod.deliver("Stahlwerk", "GitProj", msgs_git[0], loaded_cfg, {}, {}, {}, ag_map)
        read_git = mail_mod.waiting_in(mail_mod.desk_dir("Stahlwerk", "GitProj") / "read")
        body5 = scratch / "body5.md"
        body5.write_text("Answer back to AG.", encoding="utf-8")
        r = run_mail(["send", "--reply-to", mail_mod.message_id(read_git[0]), "--body-file", str(body5)],
                     extra_env={"CLAUDE_CODE_SESSION_ID": claude_sid, "CLAUDE_CODE_HOST_SESSION_ID": f"local_{claude_sid}"})
        expect("6b. Claude session --reply-to Antigravity message routes back to ag_",
               r.returncode == 0 and f"ag_{cid_bar}" in r.stdout, r.stdout + r.stderr)

        # 7. Active Claude usage limit does NOT block Antigravity delivery
        future_reset = (datetime.datetime.now().astimezone() + datetime.timedelta(hours=2)).isoformat(timespec="seconds")
        limit = {"resets_at": future_reset, "kind": "five_hour", "text": "Limit reached"}
        msgs_bar = mail_mod.waiting_in(mail_mod.desk_dir("Stahlwerk", "Bar"))
        expect("7a. reply waiting on Bar", len(msgs_bar) == 1, msgs_bar)
        if msgs_bar:
            mail_mod.deliver("Stahlwerk", "Bar", msgs_bar[0], loaded_cfg, {}, {}, limit, ag_map)
            calls = [json.loads(l) for l in send_log.read_text(encoding="utf-8").splitlines()]
            expect("7b. Antigravity delivery bypassed active Claude usage limit",
                   len(calls) == 3 and calls[-1]["recipient"] == cid_bar and "Answer back to AG." in calls[-1]["content"],
                   calls)

        # 8. Unregistered project -> waiting for user; Antigravity stopped -> closed fallback & waiting for user
        body6 = scratch / "body6.md"
        body6.write_text("Unregistered proj.", encoding="utf-8")
        r = run_mail(["send", "--to", "Stahlwerk:NoAgProject", "--new", "--client", "antigravity", "--name", "No Proj",
                      "--subject", "No Project", "--body-file", str(body6)],
                     extra_env={"CLAUDE_CODE_SESSION_ID": claude_sid, "CLAUDE_CODE_HOST_SESSION_ID": f"local_{claude_sid}"})
        expect("8a. send to unregistered desk succeeds", r.returncode == 0, r.stdout + r.stderr)
        msgs_unreg = mail_mod.waiting_in(mail_mod.desk_dir("Stahlwerk", "NoAgProject"))
        if msgs_unreg:
            mail_mod.notify = lambda m, t, b: None
            mail_mod.deliver("Stahlwerk", "NoAgProject", msgs_unreg[0], loaded_cfg, {}, {}, {}, ag_map)
            st_unreg = mail_mod.read_status(msgs_unreg[0])
            expect("8b. unregistered project waits for user",
                   st_unreg.get("state") == mail_mod.WAITING_FOR_USER and "no Antigravity project" in st_unreg.get("reason", ""),
                   st_unreg)

        hub_live.unlink()
        r = run_mail(["sessions", "Stahlwerk"])
        expect("8c. when Antigravity is stopped, SQLite fallback lists cid_bar as closed (and omits archived)",
               r.returncode == 0 and f"ag_{cid_bar}" in r.stdout and "closed" in r.stdout and cid_arch not in r.stdout,
               r.stdout + r.stderr)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        shutil.rmtree(scratch, ignore_errors=True)

    print(("FAILED: " + ", ".join(failures)) if failures else "all passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
