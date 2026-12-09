"""Create email drafts in Spark Desktop: threaded replies and new messages.

Spark has no compose API, and it drops `in-reply-to` / `references` from
mailto: URLs, so a mailto "Re:" lands in a brand-new conversation. Threaded
replies therefore drive Spark's own Reply:

1. Look the original up in Spark's database (Message-ID + account address).
2. Open it with a Spark backlink:
   readdle-spark://bl=<base64("A:<account>;ID:<message-id without <>>")>
3. Open a reply composer, trying two strategies in order until a draft
   appears: (a) "menu": click Message > Reply (or Reply to All) via System
   Events; (b) "button": press the message's own Reply button, found in the
   accessibility tree (needs pyobjc). See _REPLY_STRATEGIES.
4. Paste the body from the clipboard (the user's clipboard is restored).
5. Confirm in the database that a draft with In-Reply-To = original exists.

Spark fills To: (as "Name <email>"), the "Re:" subject and the threading.

New (non-reply) messages use a mailto: URL opened in Spark, and every
recipient must be written "Name <email>".

Default is draft only: Nick reads and clicks Send. `send=True` presses
Cmd+Return in the composer and confirms the draft left the Drafts folder.

Needs Accessibility permission for the process running the server (System
Events clicks/keystrokes).
"""

from __future__ import annotations

import base64
import re
import sqlite3
import subprocess
import time
import urllib.parse
from typing import Any, Dict, List, Optional

SPARK_APP = "Spark Desktop"
_ADDR_RE = re.compile(r"^\s*(?P<name>.+?)\s*<(?P<email>[^<>@\s]+@[^<>\s]+)>\s*$")
_BARE_RE = re.compile(r"^\s*<?(?P<email>[^<>@\s]+@[^<>\s]+?)>?\s*$")


class ComposeError(RuntimeError):
    pass


# ---------------------------------------------------------------- helpers

def _osascript(*lines: str, timeout: float = 20) -> str:
    args: List[str] = ["osascript"]
    for line in lines:
        args += ["-e", line]
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        msg = p.stderr.strip()
        if "not allowed assistive access" in msg or "(-1719)" in msg or "(-25211)" in msg:
            msg += (" -- grant Accessibility to the app running spark-mcp "
                    "(System Settings > Privacy & Security > Accessibility).")
        raise ComposeError(f"osascript failed: {msg}")
    return p.stdout.strip()


def _get_clipboard() -> str:
    return subprocess.run(["pbpaste"], capture_output=True, text=True).stdout


def _set_clipboard(text: str) -> None:
    subprocess.run(["pbcopy"], input=text, text=True, check=True)


def backlink(account_address: str, message_id: str) -> str:
    mid = message_id.strip().strip("<>")
    raw = f"A:{account_address};ID:{mid}"
    tok = base64.b64encode(raw.encode()).decode()
    return "readdle-spark://bl=" + urllib.parse.quote(tok, safe="")


def _quote_name(name: str) -> str:
    # RFC 5322: quote display names containing specials.
    if re.search(r'[(),.:;<>@\[\]"\\]', name) and not (name.startswith('"') and name.endswith('"')):
        return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return name


# ------------------------------------------------------------- database

def _message_ref(conn: sqlite3.Connection, message_pk: int) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT m.pk, m.messageId, m.subject, m.messageFrom, m.conversationPk, "
        "json_extract(a.additionalInfo, '$.accountAddress') AS account "
        "FROM messages m JOIN accounts a ON a.pk = m.accountPk WHERE m.pk = ?",
        (message_pk,),
    ).fetchone()
    if row is None:
        raise ComposeError(f"messagePk {message_pk} not found in Spark's database")
    ref = dict(row)
    if not ref.get("messageId"):
        raise ComposeError(f"messagePk {message_pk} has no Message-ID; cannot thread a reply")
    if not ref.get("account"):
        raise ComposeError(f"messagePk {message_pk}: could not determine the Spark account address")
    return ref


def _find_reply_draft(conn: sqlite3.Connection, message_id: str, after_pk: int) -> Optional[Dict[str, Any]]:
    mid = message_id.strip().strip("<>")
    row = conn.execute(
        "SELECT pk, subject, messageTo, messageCc, inReplyTo, conversationPk, inDrafts, inSent "
        "FROM messages WHERE pk > ? AND trim(inReplyTo, '<>') = ? ORDER BY pk DESC LIMIT 1",
        (after_pk, mid),
    ).fetchone()
    return dict(row) if row else None


def _max_pk(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT max(pk) FROM messages").fetchone()[0] or 0


def resolve_recipient(conn: sqlite3.Connection, value: str) -> str:
    """Return 'Name <email>'. Bare addresses get the display name Spark has seen
    for them; if none is known, refuse rather than send a bare address."""
    m = _ADDR_RE.match(value)
    if m:
        return f"{_quote_name(m.group('name').strip(chr(34)))} <{m.group('email')}>"
    b = _BARE_RE.match(value)
    if not b:
        raise ComposeError(f"Unrecognized recipient: {value!r}; use 'Name <email>'")
    email = b.group("email")
    for col in ("messageFrom", "messageTo", "messageCc"):
        for (field,) in conn.execute(
            f"SELECT {col} FROM messages WHERE {col} LIKE ? ORDER BY pk DESC LIMIT 20",
            (f"%{email}%",),
        ):
            for part in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", field or ""):
                pm = _ADDR_RE.match(part)
                if pm and pm.group("email").lower() == email.lower():
                    name = pm.group("name").strip().strip('"')
                    if name and "@" not in name:
                        return f"{_quote_name(name)} <{email}>"
    raise ComposeError(
        f"No display name known for {email}; pass the recipient as 'Name <email>'"
    )


# -------------------------------------------------------------- actions

def _reply_via_menu(url: str, reply_all: bool) -> None:
    """Strategy 1: open the message by backlink and click Message > Reply
    (or Reply to All) in the menu bar via System Events."""
    menu_item = "Reply to All" if reply_all else "Reply"
    subprocess.run(["open", "-a", SPARK_APP, url], check=True)
    # The Message menu only exists while a message view (not a composer) has
    # focus. An open composer from a previous draft hides it, so wait for it.
    deadline = time.monotonic() + 10
    while True:
        time.sleep(1.0)
        bars = _osascript(
            f'tell application "{SPARK_APP}" to activate',
            "delay 0.3",
            f'tell application "System Events" to tell process "{SPARK_APP}" to '
            f'get name of every menu bar item of menu bar 1',
        )
        if "Message" in bars:
            break
        if time.monotonic() > deadline:
            raise ComposeError(
                "Spark's Message menu never appeared (a composer probably has focus). "
                "Close or send the open composer in Spark, then retry."
            )
    _osascript(
        f'tell application "System Events" to tell process "{SPARK_APP}" to '
        f'click menu item "{menu_item}" of menu 1 of menu bar item "Message" of menu bar 1',
    )


def _reply_via_button(url: str, reply_all: bool) -> None:
    """Strategy 2: open the message by backlink and press the Reply button on
    the message itself, found through the accessibility tree.

    On some Macs Spark ignores the scripted menu click (and Cmd+R) while the
    message's own Reply button still works (Dec 8 2026, during a Zoom call).
    Spark is Electron, so its web content is only in the accessibility tree
    after AXManualAccessibility is set on the app. Each message in the thread
    has its own Reply/Forward buttons; the last Reply belongs to the latest
    message, which is the one Spark's menu Reply answers too."""
    try:
        from ApplicationServices import (  # pyobjc, macOS only
            AXUIElementCopyAttributeValue, AXUIElementCreateApplication,
            AXUIElementPerformAction, AXUIElementSetAttributeValue)
        from CoreFoundation import kCFBooleanTrue
    except ImportError as e:
        raise ComposeError(f"Reply-button fallback needs pyobjc-framework-ApplicationServices: {e}")

    def attr(el, name):
        err, val = AXUIElementCopyAttributeValue(el, name, None)
        return val if err == 0 else None

    pids = subprocess.run(["pgrep", "-x", SPARK_APP], capture_output=True, text=True).stdout.split()
    if not pids:
        raise ComposeError("Spark Desktop is not running")
    app = AXUIElementCreateApplication(int(pids[0]))
    AXUIElementSetAttributeValue(app, "AXManualAccessibility", kCFBooleanTrue)

    subprocess.run(["open", "-a", SPARK_APP, url], check=True)
    wanted = ("Reply All", "Reply to All", "Reply") if reply_all else ("Reply",)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        time.sleep(1.0)
        buttons: Dict[str, list] = {w: [] for w in wanted}

        def walk(el, depth=0):
            if depth > 40:
                return
            if attr(el, "AXRole") == "AXButton":
                desc = attr(el, "AXDescription") or attr(el, "AXTitle")
                if desc in buttons:
                    buttons[desc].append(el)
            for child in attr(el, "AXChildren") or []:
                walk(child, depth + 1)

        for win in attr(app, "AXWindows") or []:
            walk(win)
        for label in wanted:
            if buttons[label]:
                _osascript(f'tell application "{SPARK_APP}" to activate')
                err = AXUIElementPerformAction(buttons[label][-1], "AXPress")
                if err != 0:
                    raise ComposeError(f"AXPress on Spark's {label} button failed (AX error {err})")
                return
    raise ComposeError("Spark's Reply button never appeared on the message (fallback).")


_SIGNOFF_RE = re.compile(r"\n\s*-\s*Nick\s*$", re.I)


def strip_signoff(body: str) -> str:
    """Spark appends Nick's signature ("-Nick") to every composer, so a body
    that ends in its own "-Nick" goes out signed twice. Drop the trailing one."""
    return _SIGNOFF_RE.sub("", body.rstrip()).rstrip() + "\n"


def _paste(text: str) -> None:
    saved = _get_clipboard()
    try:
        _set_clipboard(text)
        time.sleep(0.3)
        _osascript(
            f'tell application "{SPARK_APP}" to activate',
            "delay 0.3",
            'tell application "System Events" to keystroke "v" using command down',
        )
        time.sleep(1.0)
    finally:
        _set_clipboard(saved)


def _press_send() -> None:
    _osascript(
        f'tell application "{SPARK_APP}" to activate',
        "delay 0.3",
        'tell application "System Events" to key code 36 using command down',  # Cmd+Return
    )


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", t or "").strip().lower()


def _new_reply_row(conn, conversation_pk: int, after_pk: int, want: str = "drafts"):
    col = "inDrafts" if want == "drafts" else "inSent"
    row = conn.execute(
        f"SELECT pk, subject, messageTo, messageCc, inReplyTo, conversationPk, inDrafts, inSent, shortBody "
        f"FROM messages WHERE conversationPk = ? AND pk > ? AND {col} = 1 ORDER BY pk DESC LIMIT 1",
        (conversation_pk, after_pk),
    ).fetchone()
    return dict(row) if row else None


# Ways to get Spark to open a reply composer, tried in order until one yields
# a saved draft: (name, function, seconds to wait for the draft or None for
# the caller's wait_seconds). The menu is quick to fail, so it waits less.
_REPLY_STRATEGIES = (
    ("menu", _reply_via_menu, 6),
    ("button", _reply_via_button, None),
)


def create_reply_draft(connect, message_pk: int, body: str, reply_all: bool = False,
                       send: bool = False, wait_seconds: float = 12) -> Dict[str, Any]:
    """Threaded reply to an existing message. `connect` returns a fresh
    read-only connection to messages.sqlite (Spark writes as we poll).

    Spark replies to the LATEST message in the conversation (e.g. a follow-up
    the sender wrote later), so drafts are matched by conversation, not by
    the original's Message-ID."""
    if not body.strip():
        raise ComposeError("body is empty")
    text = strip_signoff(body)
    with connect() as conn:
        ref = _message_ref(conn, message_pk)
        start_pk = _max_pk(conn)
    url = backlink(ref["account"], ref["messageId"])

    def wait_for_draft(seconds: float):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(1)
            with connect() as conn:
                row = _new_reply_row(conn, ref["conversationPk"], start_pk)
            if row:
                return row
        return None

    result: Dict[str, Any] = {
        "repliedTo": {"messagePk": ref["pk"], "subject": ref["subject"], "from": ref["messageFrom"]},
        "draft": None, "threaded": False, "bodyVerified": False, "sent": False, "method": None,
    }

    # 1. Open a reply composer and wait until Spark has created (and saved)
    #    the empty draft: the composer is ready for input only then, and a
    #    paste before that is lost. Try each strategy until one yields a draft.
    draft = None
    failures: List[str] = []
    for name, start_reply, wait in _REPLY_STRATEGIES:
        try:
            start_reply(url, reply_all)
        except ComposeError as e:
            failures.append(f"{name}: {e}")
            continue
        draft = wait_for_draft(wait or wait_seconds)
        if draft:
            result["method"] = name
            break
        failures.append(f"{name}: no draft appeared")
    if failures:
        result["failedMethods"] = failures
    if not draft:
        result["warning"] = "Spark never created a reply draft in this conversation; check the Spark window."
        return result
    if result["method"] == "button" and not reply_all:
        result["note"] = ("Made with the message's Reply button, which follows Spark's reply setting "
                          "and may reply to all; check To/Cc.")
    time.sleep(0.8)
    _paste(text)

    # 2. Confirm the pasted text was saved into that draft. Never re-paste
    #    automatically: a slow save would otherwise duplicate the body.
    probe = _norm(text)[:40]
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        time.sleep(1)
        with connect() as conn:
            cur = _new_reply_row(conn, ref["conversationPk"], start_pk)
        if cur and probe in _norm(cur.get("shortBody")):
            draft = cur
            result["bodyVerified"] = True
            break
    draft.pop("shortBody", None)
    result["draft"] = draft
    result["threaded"] = draft.get("conversationPk") == ref["conversationPk"] and bool(draft.get("inReplyTo"))
    if not result["bodyVerified"]:
        result["warning"] = ("The body did not show up in the saved draft (the paste may have missed the "
                             "composer). Not sending; check the Spark window.")
        return result

    if send:
        _press_send()
        deadline = time.monotonic() + wait_seconds + 8
        while time.monotonic() < deadline:
            time.sleep(1.5)
            with connect() as conn:
                sent = _new_reply_row(conn, ref["conversationPk"], start_pk, want="sent")
            if sent:
                result["sent"] = True
                result["sentPk"] = sent["pk"]
                break
        if not result["sent"]:
            result["warning"] = "Pressed Cmd+Return but nothing reached Sent yet; check Spark."
    return result


def create_new_draft(connect, to: List[str], subject: str, body: str,
                     cc: Optional[List[str]] = None, bcc: Optional[List[str]] = None,
                     send: bool = False) -> Dict[str, Any]:
    """New (non-reply) message via mailto:, recipients as 'Name <email>'."""
    if not to:
        raise ComposeError("at least one To recipient is required")
    with connect() as conn:
        to_r = [resolve_recipient(conn, x) for x in to]
        cc_r = [resolve_recipient(conn, x) for x in (cc or [])]
        bcc_r = [resolve_recipient(conn, x) for x in (bcc or [])]
    q = lambda s: urllib.parse.quote(s, safe="")
    params = [f"subject={q(subject)}", f"body={q(strip_signoff(body))}"]
    if cc_r:
        params.append("cc=" + q(", ".join(cc_r)))
    if bcc_r:
        params.append("bcc=" + q(", ".join(bcc_r)))
    url = "mailto:" + q(", ".join(to_r)) + "?" + "&".join(params)
    subprocess.run(["open", "-a", SPARK_APP, url], check=True)
    result: Dict[str, Any] = {"to": to_r, "cc": cc_r, "bcc": bcc_r, "subject": subject, "sent": False}
    if send:
        time.sleep(3)
        _press_send()
        result["sent"] = "pressed Cmd+Return; confirm in Spark's Sent folder"
    return result
