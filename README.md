# kiwikv for Python

A small client for [kiwikv](https://kiwikv.my.id), a key-value store with version history: every save is kept as a version you can read or restore, with expiring keys, counters and compare-and-swap.

No dependencies. Python 3.9 or newer.

```sh
pip install git+https://github.com/kiwikvhq/kiwikv-python
```

The package isn't on PyPI yet. This installs the same `kiwikv` package from GitHub.

```python
import os
from kiwikv import KiwiKV

kv = KiwiKV(os.environ["KIWI_KEY"])  # a key from https://kiwikv.my.id/dashboard

kv.put("greeting", "Hello")
kv.get("greeting")  # "Hello"

kv.put("user:1", {"name": "Budi"})  # dicts and lists are stored as JSON
kv.get("user:1")  # {"name": "Budi"}
```

## Saving

```python
v = kv.put("doc", "first draft")  # VersionInfo(version_id, updated_at, content_type, expires_at)
kv.put("doc", "second", if_match=v.version_id)  # only if nobody saved since (compare-and-swap)
kv.put("lock", "me", only_if_new=True)  # only if the key doesn't exist
kv.put("session", "abc", expires_in=3600)  # gone in an hour
with open("photo.png", "rb") as f:
    kv.put("photo", f, content_type="image/png")
```

`str` is saved as text, `bytes` and files opened with `"rb"` as binary, and anything else as JSON.

## Reading

```python
kv.get("doc")  # the value, or None if there's no such key
kv.get("doc", read_as="bytes")  # force "text", "json" or "bytes"
kv.get_entry("doc")  # Entry(value, version_id, updated_at, content_type, expires_at)
kv.has("doc")  # True or False, without downloading
```

Values come back by their content type: JSON is parsed, text is a `str`, anything else is `bytes`.

## Versions

```python
versions = kv.versions("doc")  # newest first, deletes included
kv.get("doc", version=versions[1].version_id)
kv.restore("doc", versions[1].version_id)  # puts it back as the newest
kv.delete("doc")  # versions stay for 30 days, so restore still works
```

## Counters

```python
kv.incr("page.views")  # 1
kv.incr("page.views", 10)  # 11
kv.incr("stock", -1)
```

Concurrent calls never lose a count.

## Listing

```python
page = kv.list(prefix="user:", limit=100)  # ListPage(keys, cursor)
more = kv.list(prefix="user:", cursor=page.cursor)

for k in kv.keys(prefix="user:"):
    print(k.key, k.size)
```

## Usage

```python
kv.usage()  # a dict: your plan and this month's requests, downloads and storage
```

## Errors

Refusals raise `KiwiError` with the `status` and the reason:

```python
from kiwikv import KiwiError

try:
    kv.put("doc", "x", if_match=old_version)
except KiwiError as e:
    if e.is_conflict:
        ...  # someone saved first: read again and retry
    if e.is_rate_limited:
        ...  # wait e.retry_after seconds
```

A read-only key gets `is_read_only` (403) on every write. When there's no answer at all (no network, or a timeout), you get Python's own `OSError`.

## Threads and asyncio

One client can be shared by many threads, and it keeps connections open between calls. In asyncio code, use `await asyncio.to_thread(kv.get, "greeting")`.

## AI agents without a key

An agent or script can ask its person for a key with an approve link:

```python
got = KiwiKV.connect(lambda r: print(f"Open {r.url} and approve code {r.code}"), name="My agent")
# save got.api_key for next time
got.client.put("hello", "from the agent")
```

The person signs in, checks the code and presses Approve; `connect` then answers with a working client. It raises if they deny or the code expires (10 minutes).

## Options

```python
KiwiKV(
    "kiwi_…",
    base_url="https://api.kiwikv.my.id",  # the default
    timeout=30,  # seconds to wait for the server
)
```

`kv.request(method, path, body, headers)` sends any other call with your key and returns the raw response.

Docs: https://kiwikv.my.id/docs · API reference: https://kiwikv.my.id/api-reference

## Example

[examples/agent_memory.py](examples/agent_memory.py): notes for an AI agent, where a wrong one is taken back by restoring a version.

## Development

```sh
PYTHONPATH=src python -m unittest discover -s tests
```

The tests use a small fake server. With `KIWI_KEY` and `KIWI_URL` set they also run against that service, writing and deleting keys that start with `sdk-test-`.

Bugs and ideas: https://github.com/kiwikvhq/kiwikv-python/issues

## Releasing

1. Change the version in `pyproject.toml` and `src/kiwikv/_version.py`.
2. Tag the commit (`v0.1.0`).
3. For PyPI: `python -m build`, then `twine upload dist/*`.

## License

MIT
