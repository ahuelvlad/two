#!/usr/bin/env python3
"""VK community bot - I/O daemon.

Runs forever. Two daemon threads:
  * inbound : VK Bots Long Poll -> appends new user messages to inbox.jsonl
  * outbox  : drains outbox.jsonl -> messages.send, removing sent lines

The "brain" (responder.py, or any external process) reads inbox.jsonl and
writes replies to outbox.jsonl. This daemon only moves bytes to/from VK.

Never crashes on a single bad message or transient network error: it logs and
continues.
"""
import json
import time
import threading
import urllib.parse
import urllib.request

from vk_common import (
    VK_TOKEN, GROUP_ID, MAX_SEND_ATTEMPTS, INBOX, OUTBOX,
    log, vk_api, VKError, append_jsonl, claim_lines, new_random_id,
)

_seen_ids = set()          # in-memory dedup of inbound message ids for this run
_seen_lock = threading.Lock()


def get_long_poll_server():
    return vk_api("groups.getLongPollServer", {"group_id": GROUP_ID})


def send_message(peer_id, text, random_id):
    return vk_api("messages.send", {
        "peer_id": peer_id,
        "message": text,
        "random_id": random_id,
    })


def handle_update(upd):
    if upd.get("type") != "message_new":
        return
    obj = upd.get("object", {}) or {}
    msg = obj.get("message", obj)
    if not isinstance(msg, dict):
        return
    if msg.get("action"):          # service messages (chat created, etc.)
        return
    if msg.get("out") == 1:        # outgoing (our own) -> ignore, avoids loops
        return
    from_id = msg.get("from_id")
    if from_id is None or from_id < 0:   # skip communities / self
        return

    mid = msg.get("id")
    with _seen_lock:
        if mid is not None and mid in _seen_ids:
            return
        if mid is not None:
            _seen_ids.add(mid)

    rec = {
        "peer_id": msg.get("peer_id"),
        "from_id": from_id,
        "text": msg.get("text", ""),
        "cmid": msg.get("conversation_message_id"),
        "date": msg.get("date"),
    }
    append_jsonl(INBOX, rec)
    log("bot", f"inbound peer={rec['peer_id']} from={from_id} text={rec['text']!r:.80} -> inbox")


def inbound_loop():
    while True:
        try:
            lp = get_long_poll_server()
            server, key, ts = lp["server"], lp["key"], lp["ts"]
            log("bot", f"long poll connected (ts={ts})")
        except Exception as e:
            log("bot", f"getLongPollServer failed: {e}; retry in 5s")
            time.sleep(5)
            continue

        while True:
            try:
                qs = urllib.parse.urlencode({"act": "a_check", "key": key, "ts": ts, "wait": 25})
                with urllib.request.urlopen(f"{server}?{qs}", timeout=35) as resp:
                    lpr = json.loads(resp.read().decode("utf-8"))
            except Exception as e:
                log("bot", f"long poll network error: {e}; reconnecting")
                time.sleep(2)
                break  # re-fetch server/key/ts

            if "failed" in lpr:
                code = lpr.get("failed")
                if code == 1:                      # ts outdated
                    ts = lpr.get("ts", ts)
                    continue
                else:                              # 2/3 -> key/server expired
                    log("bot", f"long poll failed={code}; refreshing server")
                    break

            ts = lpr.get("ts", ts)
            for upd in lpr.get("updates", []):
                try:
                    handle_update(upd)
                except Exception as e:
                    log("bot", f"handle_update error: {e}")


def outbox_loop():
    while True:
        try:
            for raw in claim_lines(OUTBOX):
                try:
                    obj = json.loads(raw)
                except Exception as e:
                    log("bot", f"bad outbox line dropped ({e}): {raw[:120]!r}")
                    continue
                peer_id = obj.get("peer_id")
                text = obj.get("text")
                if peer_id is None or text is None or text == "":
                    log("bot", f"outbox line missing peer_id/text, dropped: {raw[:120]!r}")
                    continue
                # Stable random_id so VK dedups if a retry double-fires.
                rnd = obj.get("random_id") or new_random_id()
                obj["random_id"] = rnd
                attempts = int(obj.get("_attempts", 0))
                try:
                    mid = send_message(peer_id, text, rnd)
                    log("bot", f"sent peer={peer_id} msg_id={mid} text={text[:80]!r}")
                except VKError as e:
                    attempts += 1
                    log("bot", f"send failed peer={peer_id} attempt={attempts}: {e}")
                    if attempts < MAX_SEND_ATTEMPTS:
                        obj["_attempts"] = attempts
                        append_jsonl(OUTBOX, obj)   # re-queue
                    else:
                        log("bot", f"giving up on peer={peer_id} after {attempts} attempts")
                    time.sleep(0.5)
        except Exception as e:
            log("bot", f"outbox_loop error: {e}")
        time.sleep(2)


def main():
    if not VK_TOKEN:
        raise SystemExit("VK_TOKEN is not set in the environment")
    log("bot", f"starting VK I/O daemon (group_id={GROUP_ID})")
    threads = [
        threading.Thread(target=inbound_loop, name="inbound", daemon=True),
        threading.Thread(target=outbox_loop, name="outbox", daemon=True),
    ]
    for t in threads:
        t.start()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
