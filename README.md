# Gmail Bridge

Control a Claude Code session remotely via Gmail. Send emails from your phone, the bridge pipes them to Claude running on your laptop, and emails responses back.

```
You (phone)  ──email──>  gmail-bridge.py  ──subprocess──>  claude -p
             <──email──                   <──json───────
```

## Setup

### 1. Gmail App Password

- Enable 2-Step Verification on your Google Account
- Go to Google Account > Security > App Passwords
- Generate an app password, save it to `key.txt` in this directory
- Enable IMAP in Gmail: Settings > Forwarding and POP/IMAP > Enable IMAP

### 2. Configure

```bash
cp .env.example .env
```

Edit `.env` with your values:

```bash
GMAIL_ADDRESS=you@gmail.com
ALLOWED_SENDERS=you@gmail.com
CLAUDE_CWD=/path/to/your/project
SUBJECT_PREFIX=[pick-a-secret-token]
```

### 3. Install

```
pip install -r requirements.txt
```

### 4. Run

```bash
# Fresh session
python gmail-bridge.py

# Resume previous session
python gmail-bridge.py --session last

# Resume specific session
python gmail-bridge.py --session <session-uuid>
```

## Usage

Send yourself an email:

- **Subject:** Must start with your configured `SUBJECT_PREFIX`
- **Body:** Your message to Claude

The bridge polls for matching emails, sends the body to Claude, and replies with `[<prefix>-reply <timestamp>]`.

Sessions persist to `session.txt` so you can stop/restart the bridge without losing conversation context.

### Interrupting Claude

If Claude is working on something and you want to interrupt (like pressing Esc in the terminal), send an email with `!stop` at the start of the body:

- **`!stop`** — interrupts Claude, emails back any partial output, stops.
- **`!stop <new instructions>`** — interrupts Claude, emails back partial output, then immediately starts working on the new instructions.

Emails sent while Claude is busy are queued and processed in order once it finishes. `!stop` emails jump the queue.

## How It Works

- **IMAP polling** fetches unread emails matching the configured subject prefix from allowed senders (server-side filtered)
- **Non-blocking subprocess** runs `claude -p` with `--resume` for conversation continuity. The bridge keeps polling while Claude works, enabling interrupt support and email queuing.
- **SMTP reply** sends Claude's response back in-thread
- **DKIM verification** on external senders to prevent spoofing (self-sent Gmail is inherently trusted)

## Config Reference

All config lives in `.env` (see `.env.example`):

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `GMAIL_ADDRESS` | yes | | Your Gmail address |
| `SUBJECT_PREFIX` | yes | | Email subject filter (acts as a passphrase) |
| `ALLOWED_SENDERS` | yes | | Comma-separated allowed sender addresses |
| `CLAUDE_CWD` | yes | | Working directory for Claude |
| `KEY_FILE` | | `key.txt` | Path to Gmail app password file |
| `POLL_INTERVAL` | | `30` | Seconds between inbox checks |
| `THINKING_TIMEOUT` | | `1800` | Max seconds to wait for Claude (30 min) |
| `DANGEROUSLY_SKIP_PERMISSIONS` | | `false` | Bypass Claude permission checks (only for trusted projects) |

## File Structure

```
gmail-bridge/
  gmail-bridge.py    # main script
  config.py          # reads config from .env
  .env.example       # config template
  .env               # your config (gitignored)
  key.txt            # Gmail app password (gitignored)
  session.txt        # current session ID (gitignored)
  requirements.txt   # pip dependencies
  .gitignore
```

## Security Notes

- **Subject prefix as passphrase**: Only emails whose subject starts with your `SUBJECT_PREFIX` are processed. Choose something unguessable — it acts as a shared secret.
- **Sender whitelist**: Only emails from addresses in `ALLOWED_SENDERS` are processed.
- **DKIM verification**: For external senders, the bridge checks Gmail's `Authentication-Results` header to verify `dkim=pass` for `gmail.com`. This is cryptographic proof the email was actually sent from that Google account — not just a spoofed `From` header. Self-sent emails (your address to yourself) skip this check since they never leave Google's servers and can't be externally spoofed.
- **Secrets**: App password in `key.txt` and config in `.env` are both gitignored.
- **Permissions**: `DANGEROUSLY_SKIP_PERMISSIONS` is off by default. When disabled, Claude will respect its normal permission model (and may block on prompts that can't be answered via email). Only enable on trusted projects.
- Claude reads the project's `CLAUDE.md` from the configured working directory.
