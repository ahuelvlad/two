"""Shared helpers for the VK community bot.

Stdlib-only (no pip dependencies) so the bot is trivially deployable.
Holds: config, VK API client (POST so the token never lands in a URL/log),
JSONL file helpers with flock-based locking, and a tiny logger.
"""
import os
import sys
import json
import time
import fcntl
import random
import contextlib
import urllib.parse
import urllib.request
import urllib.error

# --- Configuration (env-driven, with sensible defaults) ---------------------
VK_TOKEN = os.environ.get("VK_TOKEN", "").strip()
GROUP_ID = int(os.environ.get("VK_GROUP_ID", "239562234"))
API_VERSION = os.environ.get("VK_API_VERSION", "5.199")
API_BASE = "https://api.vk.com/method/"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(BASE_DIR, "inbox.jsonl")
OUTBOX = os.path.join(BASE_DIR, "outbox.jsonl")
INBOX_POS = os.path.join(BASE_DIR, "inbox.pos")

MAX_SEND_ATTEMPTS = int(os.environ.get("VK_MAX_SEND_ATTEMPTS", "5"))


def log(component, msg):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] [{component}] {msg}", flush=True)


class VKError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"VK API error {code}: {msg}")
        self.code = code
        self.msg = msg


def vk_api(method, params=None, token=None, timeout=35, retries=3):
    """Call a VK API method via POST. Retries on transient network / rate-limit."""
    params = dict(params or {})
    params.setdefault("v", API_VERSION)
    params["access_token"] = token or VK_TOKEN
    data = urllib.parse.urlencode(params).encode("utf-8")
    url = API_BASE + method
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data)  # POST keeps token out of the URL
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if "error" in payload:
                err = payload["error"]
                code = err.get("error_code")
                # 6 = "Too many requests per second" -> brief backoff and retry
                if code == 6 and attempt < retries - 1:
                    time.sleep(1 + attempt)
                    continue
                raise VKError(code, err.get("error_msg", "unknown"))
            return payload.get("response")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last_err = e
            time.sleep(1 + attempt)
        except json.JSONDecodeError as e:
            last_err = e
            time.sleep(1 + attempt)
    raise VKError(-1, f"network failure after {retries} attempts: {last_err}")


# --- File helpers -----------------------------------------------------------
@contextlib.contextmanager
def file_lock(path):
    """Exclusive lock keyed on <path>.lock so writers/readers don't clash."""
    lock_path = path + ".lock"
    f = open(lock_path, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def append_jsonl(path, obj):
    with file_lock(path):
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def claim_lines(path):
    """Atomically read and clear a file, returning its non-empty lines.

    Used by the sender to 'claim' outbox entries without holding the lock
    across the network round-trip.
    """
    with file_lock(path):
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        open(path, "w").close()  # truncate
    return [s for s in (ln.strip() for ln in lines) if s]


def read_new_lines(path, pos_path):
    """Return lines appended to `path` since the last call (offset in pos_path)."""
    with file_lock(path):
        offset = 0
        if os.path.exists(pos_path):
            try:
                offset = int((open(pos_path).read().strip() or "0"))
            except ValueError:
                offset = 0
        if not os.path.exists(path):
            return []
        size = os.path.getsize(path)
        if offset > size:  # file was truncated/rotated -> start over
            offset = 0
        with open(path, "r", encoding="utf-8") as f:
            f.seek(offset)
            data = f.read()
            new_offset = f.tell()
        with open(pos_path, "w") as f:
            f.write(str(new_offset))
    return [s for s in (ln.strip() for ln in data.splitlines()) if s]


def new_random_id():
    return random.randint(1, 2_000_000_000)
