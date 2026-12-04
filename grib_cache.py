"""One download per lead for every tier of the far job: a local copy of each NOMADS answer.

Standard library only, so the pure tests reach it.

The regional workflow fetches the same reflectivity records the main forecast job already fetched,
a second time. The far job draws three products from the same files (the close cells and national
frame, the regional pictures, and on the whole hours wind and cloud from the hourly file the
reflectivity's index also lives in), so it keeps one local copy of each answer, a GRIB index or one
record's byte range, and every later read of it is the file on disk: one download per lead, whatever
reads it.

**Only where asked.** `render._get` reads through here only when `HRRR_CACHE_DIR` names a directory;
the far workflow sets it, for its own run alone (a fresh runner each time, so nothing outlives the
job). The near tier's jobs never set it and fetch exactly as before.

**A copy is whole or absent.** It is written to a temporary name and renamed into place once the
answer arrived in full, so a failed or cut download leaves nothing to read later: the next reader
asks NOMADS again. An answer NOMADS refused (a 404 for an index not yet published) raises before
anything is written, so a refusal is never kept either, and neither is a byte range that came back
shorter or longer than asked (a file still growing): that reader gets what arrived, as before, and
the next asks again. A copy that cannot be written costs only the copy: the answer is still returned.
"""
import hashlib
import os
import sys
import tempfile
import urllib.request

ENV = "HRRR_CACHE_DIR"


def directory(environ=os.environ):
    """The cache directory `HRRR_CACHE_DIR` names, or None when it is unset or blank."""
    value = (environ.get(ENV) or "").strip()
    return value or None


def path_for(root, url, byte_range=None):
    """Where the copy of this answer lives: one name per URL and byte range."""
    span = "" if not byte_range else f"{byte_range[0]}-{byte_range[1]}"
    return os.path.join(root, hashlib.sha256(f"{url}|{span}".encode()).hexdigest())


def fetch(url, byte_range=None, timeout=90, opener=urllib.request.urlopen):
    """NOMADS's answer, as render._get always asked for it."""
    req = urllib.request.Request(url)
    if byte_range:
        req.add_header("Range", f"bytes={byte_range[0]}-{byte_range[1]}")
    return opener(req, timeout=timeout).read()


def complete(body, byte_range):
    """False when a closed byte range came back a different length from the one asked; True otherwise."""
    if not byte_range or byte_range[1] in ("", None):
        return True
    return len(body) == int(byte_range[1]) - int(byte_range[0]) + 1


def get(url, byte_range=None, timeout=90, root=None, opener=urllib.request.urlopen):
    """The answer for this URL and byte range: the local copy when there is one, else NOMADS's, kept."""
    if not root:
        return fetch(url, byte_range, timeout, opener)
    path = path_for(root, url, byte_range)
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:                  # no copy yet (or none readable): ask NOMADS
        pass
    body = fetch(url, byte_range, timeout, opener)
    if not complete(body, byte_range):
        return body
    tmp = None
    try:
        os.makedirs(root, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=root, prefix=".part-")
        with os.fdopen(fd, "wb") as f:
            f.write(body)
        os.replace(tmp, path)
    except OSError as err:
        print(f"grib_cache: could not keep a copy of {url}: {err}; read from NOMADS again next time", file=sys.stderr)
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    return body
