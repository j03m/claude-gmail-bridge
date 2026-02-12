# Gmail Bridge

Control Claude Code sessions remotely via Gmail. Send emails from your phone, the bridge pipes them to Claude running on your laptop, and emails responses back. Supports multiple projects simultaneously.

```
You (phone)  ──email──>  gmail-bridge.py  ──subprocess──>  claude -p (project A)
             <──email──                   ──subprocess──>  claude -p (project B)
                                          ...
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
cp projects.example.json projects.json
```

Edit `.env` with your Gmail credentials:

```bash
GMAIL_ADDRESS=you@gmail.com
ALLOWED_SENDERS=you@gmail.com
```

Edit `projects.json` with your projects:

```json
[
  {
    "prefix": "[your-token]",
    "cwd": "/path/to/your/project",
    "session_file": "session-project.txt",
    "skip_permissions": false
  }
]
```

Each project gets its own email prefix (acts as a passphrase), working directory, session file, and permission setting.

### 3. Install

```
pip install -r requirements.txt
```

### 4. Run

```bash
# Resume previous sessions (default)
python gmail-bridge.py

# Fresh sessions for all projects
python gmail-bridge.py --session new
```

## Usage

Send yourself an email:

- **Subject:** Must contain your project's `prefix` (e.g., `[my-token]`)
- **Body:** Your message to Claude

The bridge routes each email to the correct project based on the prefix, sends the body to Claude, and replies with `[<prefix>-reply <timestamp>]`.

Sessions persist per-project so you can stop/restart the bridge without losing conversation context.

### Interrupting Claude

If Claude is working and you want to interrupt, send an email with `!stop` in the subject or body:

- **Subject:** `[my-token] !stop` / **Body:** *(empty)* — interrupts, emails back partial output
- **Subject:** `[my-token] !stop` / **Body:** `do this instead` — interrupts, then starts new instructions
- **Subject:** `[my-token]` / **Body:** `!stop do this instead` — same effect

Emails sent while Claude is busy are queued and processed in order. `!stop` emails jump the queue. Each project has its own independent queue.

## How It Works

- **IMAP polling** fetches unread emails matching any configured prefix from allowed senders (server-side filtered)
- **Per-project routing** directs emails to the correct Claude session based on subject prefix
- **Non-blocking subprocess** runs `claude -p` with `--resume` for conversation continuity. The bridge keeps polling while Claude works, enabling interrupt support and email queuing.
- **SMTP reply** sends Claude's response back in-thread
- **DKIM verification** on external senders to prevent spoofing (self-sent Gmail is inherently trusted)

## Config Reference

### `.env` — Gmail credentials (shared)

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `GMAIL_ADDRESS` | yes | | Your Gmail address |
| `ALLOWED_SENDERS` | yes | | Comma-separated allowed sender addresses |
| `KEY_FILE` | | `key.txt` | Path to Gmail app password file |
| `POLL_INTERVAL` | | `30` | Seconds between inbox checks |
| `THINKING_TIMEOUT` | | `1800` | Max seconds to wait for Claude (30 min) |

### `projects.json` — Project definitions

| Field | Required | Default | Description |
|-------|----------|---------|-------------|
| `prefix` | yes | | Email subject prefix (acts as a passphrase) |
| `cwd` | yes | | Working directory for Claude |
| `session_file` | | `session.txt` | File to persist session ID |
| `skip_permissions` | | `false` | Bypass Claude permission checks |

## File Structure

```
gmail-bridge/
  gmail-bridge.py          # main script
  config.py                # reads .env and projects.json
  .env.example             # Gmail config template
  .env                     # your Gmail config (gitignored)
  projects.example.json    # project config template
  projects.json            # your projects (gitignored)
  key.txt                  # Gmail app password (gitignored)
  session-*.txt            # per-project session IDs (gitignored)
  requirements.txt         # pip dependencies
  .gitignore
```

## Security Notes

- **Subject prefix as passphrase**: Each project has its own prefix. Choose something unguessable.
- **Sender whitelist**: Only emails from addresses in `ALLOWED_SENDERS` are processed.
- **DKIM verification**: For external senders, the bridge verifies Gmail's `Authentication-Results` header for `dkim=pass`. Self-sent emails skip this check since they never leave Google's servers.
- **Secrets**: App password in `key.txt`, credentials in `.env`, and project config in `projects.json` are all gitignored.
- **Permissions**: `skip_permissions` is per-project and off by default. Only enable on trusted projects.
- Claude reads each project's `CLAUDE.md` from its configured working directory.
