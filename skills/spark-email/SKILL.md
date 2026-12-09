---
name: spark-email
description: Draft (and, only when Nick says so, send) email in Spark Desktop through the spark MCP. Threaded replies to an existing email via create_reply_draft; new messages via create_new_draft with every recipient as "Name <email>". Use whenever Nick asks to reply to, answer, draft, write, or send an email, "put it in Spark", "draft replies to these", or a workflow (PhD inquiries, letters, invoices) ends in emails to send. Never Gmail drafts, never a bare mailto "Re:".
---

# Email drafts in Spark

Nick reads and sends his own mail from Spark Desktop. Claude's job is to put a correct draft in front of him, in the right thread, addressed the right way.

## The rules (each one was learned the hard way)

1. **Reply = threaded reply.** When answering an existing email, use `create_reply_draft(messagePk, body)`. Never build a new message with "Re:" in the subject: Spark drops `in-reply-to`/`references` from mailto URLs, so the "reply" lands as a new conversation. Nick deleted one over this.
2. **To: is always `Name <email>`.** Never a bare address. `create_reply_draft` gets this from Spark itself. `create_new_draft` resolves a bare address to the display name Spark has seen for it and refuses if it can't find one. Pass the name explicitly when you know it.
3. **No signoff in the body.** Spark appends Nick's signature ("-Nick") to every composer. A body ending in its own "-Nick" goes out signed twice (three PhD replies did, Dec 8 2026). The tools strip a trailing "-Nick", but write bodies without one anyway.
4. **Draft by default; send only on Nick's word.** `send` defaults to false. Set `send=true` only when Nick has said to send these specific messages ("these are fine to just send"). Approval covers the messages he approved, not later ones.
5. **Hands off the keyboard.** The tools bring Spark to the front and type into it. Anything Nick types while that's happening lands in the composer (a stray "and" ended up in a draft). Before a batch, tell him "Spark will have focus for about N minutes; don't type." Tell him when you're done.
6. **Check before you report.** Each tool result says `threaded`, `bodyVerified` and `sent`. If any is false or there's a `warning`, look at Spark (`screencapture -x`, then read the image) before saying the draft is ready. Never report a send that `sent` doesn't confirm.

## Style

`Hi <first name>,`, a blank line, short paragraphs, and no signoff (Spark adds "-Nick"). Use the first name the person signs with, not necessarily their From display name ("Wu Song" signs "Song Wu", so it's "Hi Song,"). Times like `3:30p`, CT stated once.

## Tools

| Tool | Use |
|---|---|
| `search_emails` / `get_email` | Find the email and its `messagePk`, and read it before replying. |
| `create_reply_draft(messagePk, body, reply_all=false, send=false)` | Threaded reply. Opens the message in Spark by backlink, clicks Message > Reply, waits for Spark's draft (if none appears, it presses the message's own Reply button instead; the result's `method` says which, and with `"button"` check To/Cc because that button may reply to all), pastes the body, and verifies it in the database. Spark replies to the **latest** message in the conversation (e.g. a later follow-up from the sender), which is what you want. |
| `create_new_draft(to, subject, body, cc, bcc, send=false)` | Brand-new message only (no thread to join). |

One reply at a time: the next `create_reply_draft` needs Spark's Message menu, which disappears while a composer has focus. If a call errors with "Message menu never appeared", the previous composer is still focused. Send or close it in Spark, then retry.

## How it works (for debugging)

- Backlink: `readdle-spark://bl=` + base64 of `A:<account address>;ID:<Message-ID without angle brackets>`. The account address is `accounts.additionalInfo.accountAddress` for the message's `accountPk`. With angle brackets, Spark says "message not found".
- Senders Nick hasn't accepted show as "Message is hidden — You blocked …" in Spark's Gatekeeper. Reply still works; don't unblock anyone without asking.
- Drafts and sent copies show up in `messages.sqlite` (`inDrafts`, `inSent`, `inReplyTo`, `conversationPk`). `shortBody` is truncated; `get_email` has the full text.
- Two reply strategies (`_REPLY_STRATEGIES` in compose.py): `menu` (System Events clicks Message > Reply) and `button` (AXPress on the message's Reply button). On one Mac (Spark 3.32.0, likely newer than the other laptop's, Dec 8 2026) the menu click and Cmd+R did nothing while the on-message button worked. Spark is Electron: its buttons only appear in the accessibility tree after `AXManualAccessibility` is set on the app, which needs pyobjc (JXA's bridge fails with -25200).
- There is no Send menu item. Sending is Cmd+Return in the focused composer.
- Needs Accessibility permission (System Events) for the process running the MCP server, plus Screen Recording to take screenshots for checking.
- Missing emails: if `search_emails` and the database both lack an email, check UChicago Gmail in Chrome (`mail.google.com/mail/u/1`). Some mail reaches only that Google mailbox, which Spark doesn't sync. Take the sender's name, address, Cc list and subject from there, then make a `create_new_draft` with `Re: <subject>`. It won't thread, and Nick has accepted that (Dec 8, Harut and Bilal).
- Sending drafts that already exist (no tool for it yet): open the draft's own Message-ID by backlink, which shows the thread with an **Edit Draft** button. The button isn't in the accessibility tree, so click it with a CoreGraphics mouse event (JXA `CGEventCreateMouseEvent`; take the position from a screenshot in points, i.e. pixels / 2). Then click into the composer body, check that Spark is frontmost, press Cmd+Return, and confirm that a row with `inSent=1` appears. On an archived thread Spark first shows "The thread is not available"; reopen the backlink and it loads. Dec 8 2026, eight PhD replies sent this way.
