#!/usr/bin/env python3
"""
Suno Broadcaster — post one message + link to many Discord channels, slowly.

Two modes:
  discover  list every server + text channel this account can see (with IDs)
  post      broadcast config["message"] + config["link"] to config["targets"]

IMPORTANT / READ THE README:
  This automates a USER account (a "self-bot"), which violates Discord's Terms
  of Service. Use a throwaway ALT account's token only. The slow, jittered
  pacing below is on purpose: it keeps you from spamming the communities AND
  reduces the chance the account gets flagged. Do not crank the delays to zero.
"""

import argparse
import json
import random
import sys
import time
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("Missing dependency. Run:  pip install requests")

API = "https://discord.com/api/v10"

# A normal-looking browser User-Agent. Helps requests look like a real client.
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Discord channel type ids we care about for text posting.
TEXT_CHANNEL_TYPES = {0, 5}  # 0 = guild text, 5 = announcement


def load_config(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"Config not found: {path}\nCopy config.example.json to {path.name} and fill it in.")
    with path.open("r", encoding="utf-8") as f:
        cfg = json.load(f)
    token = cfg.get("token", "").strip()
    if not token or token.startswith("PUT_YOUR"):
        sys.exit("Set your alt account's token in the config first (see README).")
    return cfg


def headers(token: str) -> dict:
    return {
        "Authorization": token,           # user token: NO "Bot " prefix
        "Content-Type": "application/json",
        "User-Agent": BROWSER_UA,
    }


def api_get(token: str, path: str):
    """GET with basic 429 (rate-limit) handling."""
    while True:
        r = requests.get(f"{API}{path}", headers=headers(token), timeout=30)
        if r.status_code == 429:
            wait = r.json().get("retry_after", 5)
            print(f"  rate-limited, waiting {wait:.1f}s...")
            time.sleep(wait + 0.5)
            continue
        if r.status_code == 401:
            sys.exit("401 Unauthorized — token is wrong or expired.")
        r.raise_for_status()
        return r.json()


def cmd_discover(cfg: dict, out_path: Path):
    token = cfg["token"].strip()
    print("Fetching servers this account is in...")
    guilds = api_get(token, "/users/@me/guilds")
    print(f"Found {len(guilds)} servers. Listing text channels (this is paced to be polite)...\n")

    lines = []
    for g in guilds:
        gid, gname = g["id"], g["name"]
        header = f"=== {gname}  (server id {gid}) ==="
        print(header)
        lines.append(header)
        try:
            channels = api_get(token, f"/guilds/{gid}/channels")
        except requests.HTTPError as e:
            note = f"  (could not read channels: {e})"
            print(note)
            lines.append(note)
            lines.append("")
            time.sleep(1)
            continue
        text_channels = [c for c in channels if c.get("type") in TEXT_CHANNEL_TYPES]
        text_channels.sort(key=lambda c: (c.get("position", 0)))
        for c in text_channels:
            row = f'    #{c["name"]:<28} channel_id {c["id"]}'
            print(row)
            lines.append(row)
        lines.append("")
        time.sleep(1.0)  # polite gap between servers

    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nSaved full list to {out_path}")
    print("Copy the channel_id values you want into the \"targets\" list of your config.")


def build_content(cfg: dict) -> str:
    message = cfg.get("message", "").strip()
    link = cfg.get("link", "").strip()
    if message and link:
        return f"{message}\n{link}"
    return message or link


def cmd_post(cfg: dict, dry_run: bool, assume_yes: bool):
    token = cfg["token"].strip()
    targets = cfg.get("targets", [])
    if not targets:
        sys.exit("No targets in config. Run discover first, then add channels to \"targets\".")

    content = build_content(cfg)
    if not content:
        sys.exit("Nothing to post — set \"message\" and/or \"link\" in the config.")

    delay = cfg.get("delay_seconds", [10, 30])
    if isinstance(delay, (int, float)):
        delay = [delay, delay]
    lo, hi = float(delay[0]), float(delay[1])

    print("About to post this to {} channel(s):\n".format(len(targets)))
    print("-" * 50)
    print(content)
    print("-" * 50)
    print(f"\nPacing: {lo:.0f}-{hi:.0f}s random gap between each post.")
    if dry_run:
        print("\n[DRY RUN] Nothing will actually be sent.\n")

    if not dry_run and not assume_yes:
        ans = input("\nSend for real? Type 'yes' to confirm: ").strip().lower()
        if ans != "yes":
            sys.exit("Cancelled.")

    sent, failed = 0, 0
    for i, t in enumerate(targets, 1):
        label = t.get("label", t.get("channel_id", "?"))
        chan = str(t.get("channel_id", "")).strip()
        if not chan:
            print(f"[{i}/{len(targets)}] SKIP {label}: no channel_id")
            failed += 1
            continue

        if dry_run:
            print(f"[{i}/{len(targets)}] would post -> {label} ({chan})")
        else:
            try:
                r = requests.post(
                    f"{API}/channels/{chan}/messages",
                    headers=headers(token),
                    json={"content": content},
                    timeout=30,
                )
                if r.status_code == 429:
                    wait = r.json().get("retry_after", 5)
                    print(f"[{i}/{len(targets)}] rate-limited on {label}, waiting {wait:.1f}s & retrying")
                    time.sleep(wait + 0.5)
                    r = requests.post(
                        f"{API}/channels/{chan}/messages",
                        headers=headers(token),
                        json={"content": content},
                        timeout=30,
                    )
                if r.status_code in (200, 201):
                    print(f"[{i}/{len(targets)}] OK    {label}")
                    sent += 1
                else:
                    print(f"[{i}/{len(targets)}] FAIL  {label}: {r.status_code} {r.text[:120]}")
                    failed += 1
            except requests.RequestException as e:
                print(f"[{i}/{len(targets)}] ERROR {label}: {e}")
                failed += 1

        # Polite + human-like gap, except after the last one.
        if i < len(targets):
            gap = random.uniform(lo, hi)
            print(f"        ...waiting {gap:.1f}s")
            time.sleep(gap)

    print(f"\nDone. Sent: {sent}  Failed/skipped: {failed}")


def main():
    p = argparse.ArgumentParser(description="Broadcast a Suno link to many Discord channels, slowly.")
    p.add_argument("mode", choices=["discover", "post"], help="discover channels, or post the message")
    p.add_argument("--config", default="config.json", help="path to config JSON (default config.json)")
    p.add_argument("--out", default="channels.txt", help="discover: where to save the channel list")
    p.add_argument("--dry-run", action="store_true", help="post: show what would happen, send nothing")
    p.add_argument("--yes", action="store_true", help="post: skip the confirmation prompt")
    args = p.parse_args()

    cfg = load_config(Path(args.config))

    if args.mode == "discover":
        cmd_discover(cfg, Path(args.out))
    else:
        cmd_post(cfg, dry_run=args.dry_run, assume_yes=args.yes)


if __name__ == "__main__":
    main()
