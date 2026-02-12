#!/usr/bin/env python3
"""Gmail Bridge for remote Claude Code control — multi-project."""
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
# Gmail reader (IMAP) — fetches emails for ALL project prefixes
# ---------------------------------------------------------------------------

class GmailReader:
    def __init__(self, prefixes: list[str]):
        self._conn: imaplib.IMAP4_SSL | None = None
        self._prefixes = prefixes
        # Build reply prefixes to skip
        self._reply_prefixes = [p.lower().rstrip("]") + "-reply" for p in prefixes]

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
        """Return list of new matching emails across all projects, oldest first.

        Each dict has keys: uid, from, subject, body, message_id, references, project_prefix.
        """
        self._ensure_connected()
        self._conn.select("INBOX")

        # Search for each prefix separately and merge results
        all_uids = set()
        for prefix in self._prefixes:
            search_criteria = (
                f'UNSEEN FROM "{config.ALLOWED_SENDERS[0]}" '
                f'SUBJECT "{prefix}"'
            )
            _, data = self._conn.search(None, search_criteria)
            uids = data[0].split()
            all_uids.update(uids)

        log.info("Polling… %d matching email(s) across %d project(s).",
                 len(all_uids), len(self._prefixes))
        if not all_uids:
            return []

        # Sort UIDs to process oldest first
        sorted_uids = sorted(all_uids, key=lambda u: int(u))

        results = []
        for uid in sorted_uids:
            _, msg_data = self._conn.fetch(uid, "(RFC822)")
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)

            sender = email.utils.parseaddr(msg["From"])[1].lower()
            subject = msg.get("Subject", "")
            subject_lower = subject.lower()

            # Skip our own replies
            if any(rp in subject_lower for rp in self._reply_prefixes):
                log.info("Skipping own reply: '%s'", subject)
                self._conn.store(uid, "+FLAGS", "\\Seen")
                continue

            # Verify DKIM/SPF — reject spoofed senders from external sources
            auth_results = msg.get("Authentication-Results", "")
            is_self_sent = sender == config.GMAIL_ADDRESS.lower()
            if not is_self_sent and ("dkim=pass" not in auth_results or "gmail.com" not in auth_results):
                log.warning("Rejecting email with failed DKIM: from=%s subject='%s'",
                            sender, subject)
                self._conn.store(uid, "+FLAGS", "\\Seen")
                continue

            # Determine which project this email belongs to
            project_prefix = None
            for prefix in self._prefixes:
                if prefix.lower() in subject_lower:
                    project_prefix = prefix
                    break
            if not project_prefix:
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
                "project_prefix": project_prefix,
            })

        log.info("Polled %d new email(s).", len(results))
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
        prefix = original.get("project_prefix", "[bridge]")
        reply_tag = prefix.rstrip("]") + "-reply"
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

        log.info("[%s] Replied to '%s'.", prefix, original["subject"])


# ---------------------------------------------------------------------------
# Claude subprocess manager (per-project, non-blocking)
# ---------------------------------------------------------------------------

class ClaudeSession:
    def __init__(self, project: dict, session_id: str = None):
        self.prefix = project["prefix"]
        self.cwd = project["cwd"]
        self.session_file = project.get("session_file", "session.txt")
        self.skip_permissions = project.get("skip_permissions", False)

        if session_id == "last":
            session_id = self._load_session()
        self._session_id = session_id
        self._proc: subprocess.Popen | None = None
        self._current_msg: dict | None = None
        if session_id:
            log.info("[%s] Resuming session: %s", self.prefix, session_id)

    def _load_session(self) -> str | None:
        try:
            with open(self.session_file) as f:
                sid = f.read().strip()
            if sid:
                log.info("[%s] Loaded session from %s: %s", self.prefix, self.session_file, sid)
                return sid
        except FileNotFoundError:
            log.info("[%s] No %s found, starting fresh.", self.prefix, self.session_file)
        return None

    def _save_session(self):
        if self._session_id:
            with open(self.session_file, "w") as f:
                f.write(self._session_id)

    def _build_cmd(self, text: str) -> list[str]:
        cmd = ["claude", "-p", "--output-format", "json"]
        if self.skip_permissions:
            cmd.append("--dangerously-skip-permissions")
        if self._session_id:
            cmd.extend(["--resume", self._session_id])
        cmd.append(text)
        return cmd

    @property
    def busy(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start_message(self, text: str, msg: dict):
        """Start a non-blocking Claude subprocess."""
        cmd = self._build_cmd(text)
        log.info("[%s] Sending to claude: %s", self.prefix, text[:80])
        if self._session_id:
            log.info("[%s] Resuming session %s", self.prefix, self._session_id)
        self._proc = subprocess.Popen(
            cmd,
            cwd=self.cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._current_msg = msg

    def check_done(self) -> tuple[str, dict] | None:
        """Non-blocking check: if done, return (response, original_msg). Else None."""
        if self._proc is None:
            return None
        rc = self._proc.poll()
        if rc is None:
            return None
        stdout = self._proc.stdout.read()
        stderr = self._proc.stderr.read()
        msg = self._current_msg
        self._proc = None
        self._current_msg = None
        return self._parse_output(stdout, stderr, rc), msg

    def interrupt(self) -> tuple[str, dict]:
        """Send SIGINT to Claude, collect partial output."""
        msg = self._current_msg
        if self._proc is None:
            return "(not running)", msg

        log.info("[%s] Interrupting Claude (SIGINT)…", self.prefix)
        self._proc.send_signal(signal.SIGINT)

        try:
            stdout, stderr = self._proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            log.warning("[%s] Claude didn't exit after SIGINT, killing…", self.prefix)
            self._proc.kill()
            stdout, stderr = self._proc.communicate()

        rc = self._proc.returncode
        self._proc = None
        self._current_msg = None
        response = self._parse_output(stdout, stderr, rc)
        return response or "(interrupted, no output)", msg

    def _parse_output(self, stdout: str, stderr: str, returncode: int) -> str:
        if returncode != 0 and not stdout.strip():
            log.error("[%s] Claude exited with code %d: %s", self.prefix, returncode, stderr)
            return f"[claude error] Exit code {returncode}: {stderr}"

        try:
            data = json.loads(stdout)
            self._session_id = data.get("session_id", self._session_id)
            self._save_session()
            response = data.get("result", "")
            cost = data.get("total_cost_usd", 0)
            log.info("[%s] Claude responded (%d chars, $%.4f). Session: %s",
                     self.prefix, len(response), cost, self._session_id)
            return response
        except json.JSONDecodeError:
            if stdout.strip():
                log.warning("[%s] Couldn't parse JSON, returning raw output.", self.prefix)
                return stdout.strip()
            return ""


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def _is_stop(msg: dict) -> bool:
    subject = msg.get("subject", "").lower()
    body = msg.get("body", "").lstrip().lower()
    return STOP_PREFIX in subject or body.startswith(STOP_PREFIX)


def _extract_stop_instructions(msg: dict) -> str:
    body = msg.get("body", "").lstrip()
    if body.lower().startswith(STOP_PREFIX):
        body = body[len(STOP_PREFIX):]
    return body.strip()


def main():
    parser = argparse.ArgumentParser(description="Gmail Bridge for remote Claude Code control")
    parser.add_argument("--session", "-s", default="last",
                        help="Session mode for all projects: 'last' (default), 'new', or a specific UUID")
    args = parser.parse_args()

    log.info("Gmail Bridge starting up.")

    # Load projects
    projects = config.load_projects()
    log.info("Loaded %d project(s): %s",
             len(projects), ", ".join(p["prefix"] for p in projects))

    # Create per-project sessions
    session_id = None if args.session == "new" else args.session
    sessions: dict[str, ClaudeSession] = {}
    for proj in projects:
        sessions[proj["prefix"]] = ClaudeSession(proj, session_id=session_id)
        log.info("[%s] Working directory: %s", proj["prefix"], proj["cwd"])

    # Per-project email queues
    queues: dict[str, deque] = {p["prefix"]: deque() for p in projects}

    reader = GmailReader(prefixes=[p["prefix"] for p in projects])
    sender = GmailSender()

    while True:
        # 1. Poll for new emails across all projects
        try:
            new_emails = reader.poll()
            for msg in new_emails:
                prefix = msg["project_prefix"]
                queues[prefix].append(msg)
        except Exception:
            log.exception("Error polling Gmail, will retry next cycle.")

        # 2. Process each project
        for prefix, claude in sessions.items():
            queue = queues[prefix]

            # Check for !stop interrupts
            if claude.busy:
                stop_msg = None
                remaining = deque()
                for msg in queue:
                    if stop_msg is None and _is_stop(msg):
                        stop_msg = msg
                    else:
                        remaining.append(msg)
                queues[prefix] = remaining
                queue = remaining

                if stop_msg:
                    partial_response, orig_msg = claude.interrupt()
                    if orig_msg:
                        sender.send_reply(orig_msg, f"[interrupted]\n\n{partial_response}")
                    new_instructions = _extract_stop_instructions(stop_msg)
                    if new_instructions:
                        log.info("[%s] !stop with new instructions: %s", prefix, new_instructions[:80])
                        claude.start_message(new_instructions, stop_msg)
                    else:
                        log.info("[%s] !stop, no new instructions.", prefix)
                        sender.send_reply(stop_msg, "[stopped]")

            # Check if Claude finished
            result = claude.check_done()
            if result:
                response, orig_msg = result
                if not response:
                    response = "(no output)"
                try:
                    sender.send_reply(orig_msg, response)
                except Exception:
                    log.exception("[%s] Failed to send reply.", prefix)

            # Start next queued message if idle
            if not claude.busy and queue:
                msg = queue.popleft()
                command = msg["body"]
                if not command:
                    log.warning("[%s] Empty email body, skipping.", prefix)
                elif _is_stop(msg):
                    sender.send_reply(msg, "[nothing to stop]")
                else:
                    log.info("[%s] Processing command: %s", prefix, command[:80])
                    claude.start_message(command, msg)

        time.sleep(config.POLL_INTERVAL)


if __name__ == "__main__":
    main()
