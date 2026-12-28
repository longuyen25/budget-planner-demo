"""
One-time setup: claim a SimpleFIN Bridge setup token and save the resulting
access URL to .env, without ever printing the secret to stdout/chat.

Usage:
    .venv/bin/python scripts/simplefin_claim.py <setup_token>

The setup token is base64-decoded to a claim URL; POSTing to it (empty body,
Content-Length: 0) returns the permanent ACCESS_URL, which embeds Basic Auth
credentials (scheme://username:password@host/path). That URL is the actual
secret going forward - the setup token itself is one-time-use and expires
after this claim.
"""
import base64
import re
import sys
from pathlib import Path

import requests

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def claim(setup_token: str) -> str:
    claim_url = base64.b64decode(setup_token).decode("utf-8")
    resp = requests.post(claim_url, headers={"Content-Length": "0"})
    resp.raise_for_status()
    access_url = resp.text.strip()
    if not access_url.startswith("http"):
        raise ValueError("Unexpected response from SimpleFIN - not an access URL")
    return access_url


def save_to_env(access_url: str) -> None:
    lines = ENV_PATH.read_text().splitlines() if ENV_PATH.exists() else []
    lines = [l for l in lines if not l.startswith("SIMPLEFIN_ACCESS_URL=")]
    lines.append(f"SIMPLEFIN_ACCESS_URL={access_url}")
    ENV_PATH.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python scripts/simplefin_claim.py <setup_token>")
        sys.exit(1)
    url = claim(sys.argv[1])
    save_to_env(url)
    print(f"Saved. Access URL length: {len(url)} chars (not printed - check .env if needed).")
