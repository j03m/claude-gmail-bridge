#!/usr/bin/env python3
"""Check what auth headers Gmail puts on emails from yourself."""

import imaplib
import email
import config

with open(config.KEY_FILE) as f:
    password = f.read().strip()

conn = imaplib.IMAP4_SSL("imap.gmail.com")
conn.login(config.GMAIL_ADDRESS, password)
conn.select("INBOX")

# Get the most recent email
_, data = conn.search(None, f'FROM "{config.GMAIL_ADDRESS}" SUBJECT "{config.SUBJECT_PREFIX}"')
uids = data[0].split()
if not uids:
    print("No matching emails found.")
else:
    # Check the most recent one
    uid = uids[-1]
    _, msg_data = conn.fetch(uid, "(RFC822)")
    msg = email.message_from_bytes(msg_data[0][1])

    print("=== All headers ===")
    for key, val in msg.items():
        print(f"{key}: {val[:150]}")

    print("\n=== Auth-related headers ===")
    for key in ["Authentication-Results", "ARC-Authentication-Results",
                "Received-SPF", "DKIM-Signature", "X-Google-DKIM-Signature"]:
        val = msg.get(key)
        print(f"{key}: {val}")

conn.logout()
