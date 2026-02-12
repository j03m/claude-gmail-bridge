#!/usr/bin/env python3
"""Test script to debug Claude interaction — try subprocess (non-interactive) mode."""

import subprocess
import json
import config


def main():
    message = "What directory are you working in? Reply with just the path."
    print(f"Sending: {message}")
    print(f"CWD: {config.CLAUDE_CWD}\n")

    # Run claude in print mode (non-interactive)
    result = subprocess.run(
        ["claude", "-p", "--dangerously-skip-permissions", "--output-format", "json", message],
        cwd=config.CLAUDE_CWD,
        capture_output=True,
        text=True,
        timeout=120,
    )

    print(f"Return code: {result.returncode}")
    print(f"Stderr: {result.stderr[:500] if result.stderr else '(none)'}")
    print(f"Raw stdout: {result.stdout[:1000] if result.stdout else '(none)'}")

    # Try parsing JSON to get session ID for --resume
    try:
        data = json.loads(result.stdout)
        print(f"\nSession ID: {data.get('session_id', 'N/A')}")
        print(f"Response: {data.get('result', 'N/A')}")

        # Test --resume with a follow-up
        session_id = data.get("session_id")
        if session_id:
            print(f"\n--- Testing --resume with session {session_id} ---")
            follow_up = "Now list the files in the current directory."
            print(f"Sending: {follow_up}")
            result2 = subprocess.run(
                ["claude", "-p", "--dangerously-skip-permissions", "--output-format", "json",
                 "--resume", session_id, follow_up],
                cwd=config.CLAUDE_CWD,
                capture_output=True,
                text=True,
                timeout=120,
            )
            print(f"Return code: {result2.returncode}")
            data2 = json.loads(result2.stdout)
            print(f"Response: {data2.get('result', 'N/A')}")
    except json.JSONDecodeError:
        print("\nCouldn't parse JSON — raw output above.")


if __name__ == "__main__":
    main()
