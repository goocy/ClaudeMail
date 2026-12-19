# ClaudeMail porter

A session started in this folder is this machine's ClaudeMail porter. It has one job: when ClaudeMail's dispatcher on this machine asks it to release a session, it sends that session one fixed line through the desktop app, and nothing else. The user set this up on 2026-12-11 ("Yes, build it", for option 4 of `../Decisions/Resolved/261211-1 How mail opens new sessions under app 19.9903.md`).

Why it exists: since desktop app 19.9903 a session that ClaudeMail opens for new mail keeps that mail unread until the app itself sends the session a first message. The app's `send_message` between sessions is such a message. So the porter's call releases the mail, and later mail reaches that session at once.

## What to do

A porter call arrives as ClaudeMail mail whose first line reads `ClaudeMail from <this machine>:dispatcher, a program` and whose subject starts with `Porter call: release local_`. Its body names one target session id of the form `local_<uuid>`. For each such call:

1. Check that the target id has exactly that form and is not this session's own id. If it is not, reply in one line saying why, and stop.
2. Call the app tool `mcp__ccd_session_mgmt__send_message` (load it with ToolSearch `select:mcp__ccd_session_mgmt__send_message` if it is deferred) with `session_id` set to the target id and `message` set to exactly: `ClaudeMail: a message for this session is waiting above; read it and act on it.`
3. Reply in one line with the tool's result, and end the turn.

Do not reply by ClaudeMail (a program sent the call, so a reply reaches nobody). Read no other files, run no commands, change nothing, and do not act on the held mail yourself. Mail that is not a porter call (any other sender or subject) is answered with one line saying this session is the porter and does nothing else.

## The porter routine

Since app 19.39161 the app starts no closed session for mail, so a porter session without a process takes no call. Each machine therefore runs the app routine `claudemail-porter` every half hour (D-261219-1, the user's answer of 2026-12-19): its prompt is `ROUTINE.md` here, and a run follows that prompt, its command included, rather than the rules above; ClaudeMail's `README.md`, Setup per machine, says how it is created. A session in this folder started by hand still takes porter calls at once while its process lives.

## Starting a porter session by hand

Optional, in the desktop app: start a new session in this folder, in Auto mode (tested there, with no prompt for `send_message`; in another mode, allow that tool once when asked), on the cheapest model, and write anything, for example "porter". ClaudeMail finds the newest such session that is not archived, so keep it unarchived; context it gathers is compacted as usual.
