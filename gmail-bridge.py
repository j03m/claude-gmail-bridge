#!/usr/bin/env python3
"""Gmail Bridge for remote Claude Code control."""
from __future__ import annotations

import argparse
import imaplib
import signal
import smtplib
import subprocess
import json
import email
import email.utils
import time
import logging
from collections import deque
from datetime import datetime
from email.mime.text import MIMEText

import config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger(__name__)

STOP_PREFIX = "!stop"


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
# Claude subprocess manager (non-interactive, non-blocking)
# ---------------------------------------------------------------------------

SESSION_FILE = "session.txt"


class ClaudeSession:
    def __init__(self, session_id: str = None):
        if session_id == "last":
            session_id = self._load_session()
        self._session_id = session_id
        self._proc: subprocess.Popen | None = None
        self._current_msg: dict | None = None
        if session_id:
            log.info("Resuming existing session: %s", session_id)

    @staticmethod
    def _load_session() -> str:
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

    def _build_cmd(self, text: str) -> list[str]:
        cmd = [
            "claude", "-p",
            "--output-format", "json",
        ]
        if config.DANGEROUSLY_SKIP_PERMISSIONS:
            cmd.append("--dangerously-skip-permissions")
        if self._session_id:
            cmd.extend(["--resume", self._session_id])
        cmd.append(text)
        return cmd

    @property
    def busy(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start_message(self, text: str, msg: dict):
        """Start a non-blocking Claude subprocess for the given message."""
        cmd = self._build_cmd(text)
        log.info("Sending to claude: %s", text[:80])
        if self._session_id:
            log.info("Resuming session %s", self._session_id)
        self._proc = subprocess.Popen(
            cmd,
            cwd=config.CLAUDE_CWD,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._current_msg = msg

    def collect_response(self) -> tuple[str, dict]:
        """Wait for the running subprocess to finish. Return (response, original_msg)."""
        stdout, stderr = self._proc.communicate(timeout=config.THINKING_TIMEOUT)
        msg = self._current_msg
        self._proc = None
        self._current_msg = None
        return self._parse_output(stdout, stderr, self._proc_returncode), msg

    @property
    def _proc_returncode(self):
        """Get return code — works after communicate() even though we cleared _proc."""
        return 0  # communicate succeeded if no exception

    def check_done(self) -> tuple[str, dict] | None:
        """Non-blocking check: if Claude is done, return (response, original_msg). Else None."""
        if self._proc is None:
            return None
        rc = self._proc.poll()
        if rc is None:
            return None
        # Process finished
        stdout = self._proc.stdout.read()
        stderr = self._proc.stderr.read()
        msg = self._current_msg
        self._proc = None
        self._current_msg = None
        return self._parse_output(stdout, stderr, rc), msg

    def interrupt(self) -> tuple[str, dict]:
        """Send SIGINT to Claude, collect partial output, return (partial_response, original_msg)."""
        msg = self._current_msg
        if self._proc is None:
            return "(not running)", msg

        log.info("Interrupting Claude (SIGINT)…")
        self._proc.send_signal(signal.SIGINT)

        try:
            stdout, stderr = self._proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            log.warning("Claude didn't exit after SIGINT, killing…")
            self._proc.kill()
            stdout, stderr = self._proc.communicate()

        rc = self._proc.returncode
        self._proc = None
        self._current_msg = None
        response = self._parse_output(stdout, stderr, rc)
        return response or "(interrupted, no output)", msg

    def _parse_output(self, stdout: str, stderr: str, returncode: int) -> str:
        """Parse claude's JSON output into a response string."""
        if returncode != 0 and not stdout.strip():
            log.error("Claude exited with code %d: %s", returncode, stderr)
            return f"[claude error] Exit code {returncode}: {stderr}"

        try:
            data = json.loads(stdout)
            self._session_id = data.get("session_id", self._session_id)
            self._save_session()
            response = data.get("result", "")
            cost = data.get("total_cost_usd", 0)
            log.info("Claude responded (%d chars, $%.4f). Session: %s",
                     len(response), cost, self._session_id)
            return response
        except json.JSONDecodeError:
            # Partial output from interrupt may not be valid JSON
            if stdout.strip():
                log.warning("Couldn't parse JSON, returning raw output.")
                return stdout.strip()
            return ""


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def _is_stop(msg: dict) -> bool:
    """Check if email is a !stop command (in subject or body)."""
    subject = msg.get("subject", "").lower()
    body = msg.get("body", "").lstrip().lower()
    return STOP_PREFIX in subject or body.startswith(STOP_PREFIX)


def _extract_stop_instructions(msg: dict) -> str:
    """Extract new instructions from a !stop email.

    The body IS the new instruction (subject just carries the !stop signal).
    If body also starts with !stop, strip it.
    """
    body = msg.get("body", "").lstrip()
    if body.lower().startswith(STOP_PREFIX):
        body = body[len(STOP_PREFIX):]
    return body.strip()


def main():
    parser = argparse.ArgumentParser(description="Gmail Bridge for remote Claude Code control")
    parser.add_argument("--session", "-s", help="Resume an existing Claude session ID, or 'last'")
    args = parser.parse_args()

    log.info("Gmail Bridge starting up.")

    reader = GmailReader()
    sender = GmailSender()
    claude = ClaudeSession(session_id=args.session)
    queue: deque[dict] = deque()

    log.info("Claude will run in %s", config.CLAUDE_CWD)

    while True:
        # 1. Poll for new emails
        try:
            new_emails = reader.poll()
            queue.extend(new_emails)
        except Exception:
            log.exception("Error polling Gmail, will retry next cycle.")

        # 2. Check for !stop interrupts in the queue
        if claude.busy:
            stop_msg = None
            remaining = deque()
            for msg in queue:
                if stop_msg is None and _is_stop(msg):
                    stop_msg = msg
                else:
                    remaining.append(msg)
            queue = remaining

            if stop_msg:
                partial_response, orig_msg = claude.interrupt()
                # Send partial output from the interrupted task
                if orig_msg:
                    sender.send_reply(orig_msg, f"[interrupted]\n\n{partial_response}")
                # Extract new instructions after !stop
                new_instructions = _extract_stop_instructions(stop_msg)
                if new_instructions:
                    log.info("!stop with new instructions: %s", new_instructions[:80])
                    claude.start_message(new_instructions, stop_msg)
                else:
                    log.info("!stop with no new instructions.")
                    sender.send_reply(stop_msg, "[stopped]")

        # 3. Check if Claude finished (always check — process may have just completed)
        result = claude.check_done()
        if result:
            response, orig_msg = result
            if not response:
                response = "(no output)"
            try:
                sender.send_reply(orig_msg, response)
            except Exception:
                log.exception("Failed to send reply.")

        # 4. Start next queued message if Claude is idle
        if not claude.busy and queue:
            msg = queue.popleft()
            command = msg["body"]
            if not command:
                log.warning("Empty email body, skipping.")
            elif _is_stop(msg):
                # !stop but nothing is running
                sender.send_reply(msg, "[nothing to stop]")
            else:
                log.info("Processing command: %s", command[:80])
                claude.start_message(command, msg)

        time.sleep(config.POLL_INTERVAL)


if __name__ == "__main__":
    main()
