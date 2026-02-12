#!/usr/bin/env python3
"""Gmail Bridge for remote Claude Code control."""

import argparse
import imaplib
import smtplib
import subprocess
import json
import email
import email.utils
import time
import logging
from datetime import datetime
from email.mime.text import MIMEText

import config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Gmail reader (IMAP)
# ---------------------------------------------------------------------------

class GmailReader:
    def __init__(self):
        self._conn: imaplib.IMAP4_SSL | None = None

    def _connect(self):
        log.info("Connecting to IMAP…")
        with open(config.KEY_FILE) as f:
            password = f.read().strip()
        self._conn = imaplib.IMAP4_SSL("imap.gmail.com")
        self._conn.login(config.GMAIL_ADDRESS, password)
        log.info("IMAP connected.")

    def _ensure_connected(self):
        if self._conn is None:
            self._connect()
            return
        try:
            self._conn.noop()
        except Exception:
            log.warning("IMAP connection lost, reconnecting…")
            self._connect()

    def poll(self) -> list[dict]:
        """Return list of new matching emails, oldest first.

        Each dict has keys: uid, from, subject, body, message_id, references.
        """
        self._ensure_connected()
        self._conn.select("INBOX")
        # Let Gmail filter server-side: only unread, from allowed sender, with prefix
        search_criteria = (
            f'UNSEEN FROM "{config.ALLOWED_SENDERS[0]}" '
            f'SUBJECT "{config.SUBJECT_PREFIX}"'
        )
        _, data = self._conn.search(None, search_criteria)
        uids = data[0].split()
        log.info("Polling… %d matching %s email(s).", len(uids), config.SUBJECT_PREFIX)
        if not uids:
            return []

        results = []
        for uid in uids:
            _, msg_data = self._conn.fetch(uid, "(RFC822)")
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)

            sender = email.utils.parseaddr(msg["From"])[1].lower()
            subject = msg.get("Subject", "")

            # Skip our own replies (IMAP substring match catches them)
            reply_prefix = config.SUBJECT_PREFIX.lower().rstrip("]") + "-reply"
            if reply_prefix in subject.lower():
                log.info("Skipping own reply: '%s'", subject)
                self._conn.store(uid, "+FLAGS", "\\Seen")
                continue

            # Verify DKIM/SPF — reject spoofed senders from external sources
            # (self-sent Gmail emails have no auth headers, so skip check for those)
            auth_results = msg.get("Authentication-Results", "")
            is_self_sent = sender == config.GMAIL_ADDRESS.lower()
            if not is_self_sent and ("dkim=pass" not in auth_results or "gmail.com" not in auth_results):
                log.warning("Rejecting email with failed DKIM: from=%s subject='%s' auth=%s",
                            sender, subject, auth_results[:200])
                self._conn.store(uid, "+FLAGS", "\\Seen")
                continue

            # Extract plain-text body
            body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    if part.get_content_type() == "text/plain":
                        body = part.get_payload(decode=True).decode(
                            part.get_content_charset() or "utf-8", errors="replace"
                        )
                        break
            else:
                body = msg.get_payload(decode=True).decode(
                    msg.get_content_charset() or "utf-8", errors="replace"
                )

            # Mark as read
            self._conn.store(uid, "+FLAGS", "\\Seen")

            results.append({
                "uid": uid,
                "from": sender,
                "subject": subject,
                "body": body.strip(),
                "message_id": msg.get("Message-ID", ""),
                "references": msg.get("References", ""),
            })

        log.info("Polled %d new %s email(s).", len(results), config.SUBJECT_PREFIX)
        return results


# ---------------------------------------------------------------------------
# Gmail sender (SMTP)
# ---------------------------------------------------------------------------

class GmailSender:
    def send_reply(self, original: dict, body_text: str):
        """Send a reply email in the same thread as `original`."""
        with open(config.KEY_FILE) as f:
            password = f.read().strip()

        reply = MIMEText(body_text, "plain", "utf-8")
        reply["From"] = config.GMAIL_ADDRESS
        reply["To"] = original["from"]

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        reply_tag = config.SUBJECT_PREFIX.rstrip("]") + "-reply"
        reply["Subject"] = f"{reply_tag} {timestamp}]"

        if original["message_id"]:
            reply["In-Reply-To"] = original["message_id"]
            refs = original["references"]
            if refs:
                reply["References"] = f"{refs} {original['message_id']}"
            else:
                reply["References"] = original["message_id"]

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
            smtp.login(config.GMAIL_ADDRESS, password)
            smtp.send_message(reply)

        log.info("Replied to '%s'.", original["subject"])


# ---------------------------------------------------------------------------
# Claude subprocess manager (non-interactive mode)
# ---------------------------------------------------------------------------

SESSION_FILE = "session.txt"


class ClaudeSession:
    def __init__(self, session_id: str = None):
        if session_id == "last":
            session_id = self._load_session()
        self._session_id = session_id
        if session_id:
            log.info("Resuming existing session: %s", session_id)

    @staticmethod
    def _load_session() -> str :
        try:
            with open(SESSION_FILE) as f:
                sid = f.read().strip()
            if sid:
                log.info("Loaded session from %s: %s", SESSION_FILE, sid)
                return sid
        except FileNotFoundError:
            log.warning("No %s found, starting fresh session.", SESSION_FILE)
        return None

    def _save_session(self):
        if self._session_id:
            with open(SESSION_FILE, "w") as f:
                f.write(self._session_id)
            log.info("Saved session to %s", SESSION_FILE)

    def send_message(self, text: str) -> str:
        """Send a message to claude and return the response text."""
        cmd = [
            "claude", "-p",
            "--output-format", "json",
        ]
        if config.DANGEROUSLY_SKIP_PERMISSIONS:
            cmd.append("--dangerously-skip-permissions")
        if self._session_id:
            cmd.extend(["--resume", self._session_id])

        cmd.append(text)

        log.info("Sending to claude: %s", text[:80])
        if self._session_id:
            log.info("Resuming session %s", self._session_id)

        result = subprocess.run(
            cmd,
            cwd=config.CLAUDE_CWD,
            capture_output=True,
            text=True,
            timeout=config.THINKING_TIMEOUT,
        )

        if result.returncode != 0:
            log.error("Claude exited with code %d: %s", result.returncode, result.stderr)
            return f"[claude error] Exit code {result.returncode}: {result.stderr}"

        try:
            data = json.loads(result.stdout)
            self._session_id = data.get("session_id", self._session_id)
            self._save_session()
            response = data.get("result", "")
            cost = data.get("total_cost_usd", 0)
            log.info("Claude responded (%d chars, $%.4f). Session: %s",
                     len(response), cost, self._session_id)
            return response
        except json.JSONDecodeError:
            log.warning("Couldn't parse JSON, returning raw output.")
            return result.stdout


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Gmail Bridge for remote Claude Code control")
    parser.add_argument("--session", "-s", help="Resume an existing Claude session ID")
    args = parser.parse_args()

    log.info("Gmail Bridge starting up.")

    reader = GmailReader()
    sender = GmailSender()
    claude = ClaudeSession(session_id=args.session)

    log.info("Claude will run in %s", config.CLAUDE_CWD)

    while True:
        try:
            emails = reader.poll()
        except Exception:
            log.exception("Error polling Gmail, will retry next cycle.")
            emails = []

        for msg in emails:
            command = msg["body"]
            if not command:
                log.warning("Empty email body, skipping.")
                continue

            log.info("Processing command: %s", command[:80])
            try:
                response = claude.send_message(command)
                if not response:
                    response = "(no output)"
                sender.send_reply(msg, response)
            except subprocess.TimeoutExpired:
                log.error("Claude timed out after %ds.", config.THINKING_TIMEOUT)
                try:
                    sender.send_reply(msg, f"[bridge error] Claude timed out after {config.THINKING_TIMEOUT}s.")
                except Exception:
                    log.exception("Failed to send timeout reply.")
            except Exception:
                log.exception("Error processing message '%s'.", msg["subject"])
                try:
                    sender.send_reply(msg, "[bridge error] Failed to get response from Claude. Check bridge logs.")
                except Exception:
                    log.exception("Failed to send error reply.")

        time.sleep(config.POLL_INTERVAL)


if __name__ == "__main__":
    main()
