Mega.pyFork
===========

<p align="center">
  <img src="https://lisa-korea.github.io/Mega.pyFork-logo/logo.PNG" width="600"/>
</p>

[![PyPI](https://img.shields.io/pypi/v/Mega.pyFork)](https://pypi.org/project/Mega.pyFork/)
[![Python](https://img.shields.io/pypi/pyversions/Mega.pyFork)](https://pypi.org/project/Mega.pyFork/)
[![CI](https://github.com/LISA-KOREA/Mega.pyFork/actions/workflows/ci.yml/badge.svg)](https://github.com/LISA-KOREA/Mega.pyFork/actions/workflows/ci.yml)
[![License](https://img.shields.io/pypi/l/Mega.pyFork)](https://github.com/LISA-KOREA/Mega.pyFork/blob/master/LICENSE)

Maintained by [LISA-KOREA](https://github.com/LISA-KOREA) ·
Telegram: [@NT_BOT_CHANNEL](https://t.me/NT_BOT_CHANNEL) ·
[Changelog](https://github.com/LISA-KOREA/Mega.pyFork/blob/master/HISTORY.md)

Python library and command line client for the [Mega.nz](https://mega.nz)
API. A modernised fork of
[AsmSafone/mega.py](https://github.com/AsmSafone/mega.py), itself a fork of
[odwyersoftware/mega.py](https://github.com/odwyersoftware/mega.py).

**Features:** login (v1/v2/anonymous), upload and download with progress and
cancel support, public file links (new and legacy format), sharing/export,
rename, move, delete, folders (create, list, recursive upload), contacts,
importing public files, saved sessions, upload from a URL, and a `mega-py`
command line tool.

Public *folder* links (`mega.nz/folder/...` and legacy `#F!`) can be listed
and downloaded recursively, including links to a sub folder or a single file
inside a folder.

Requires Python 3.9+.

Install
-------

```bash
pip install Mega.pyFork
# optional: Telegram (pyrogram) progress helper
pip install "Mega.pyFork[telegram]"
```

The import name is `mega`, the same as the original `mega.py` package, so
install only one of them in an environment.

Quick start
-----------

```python
from mega import Mega

client = Mega()
m = client.login(email, password)   # or client.login() for a temporary anonymous account
print(m.get_storage_space(mega=True))
```

Options (all optional):

```python
client = Mega({
    'timeout': 160,         # seconds per request
    'proxy': 'http://user:pass@host:port',
    'max_retries': 8,       # retries on EAGAIN / network errors, with backoff
    'legacy_links': False,  # True => https://mega.nz/#!id!key style links
    'verbose': False,       # INFO logging
})
```

Account
-------

```python
m.get_user()
m.get_balance()                    # Pro accounts only
m.get_quota()                      # MB
m.get_storage_space(kilo=True)     # or mega=True / giga=True, default bytes
files = m.get_files()
```

Upload, with progress
---------------------

A progress callback receives `(done, total, name)`. Returning `False` from it
cancels the transfer and raises `TransferCancelled`.

```python
def progress(done, total, name):
    print(f'{name}: {done}/{total}')

file = m.upload('myfile.doc', progress_callback=progress)
print(m.get_upload_link(file))

folder = m.find('my_mega_folder')
m.upload('myfile.doc', folder)              # a node from find() or a node id
m.upload('myfile.doc', dest_filename='renamed.doc')
```

Download
--------

Both return the `pathlib.Path` of the downloaded file. The MAC is verified,
the file is written atomically and nothing is left behind on failure.

```python
file = m.find('myfile.doc')
m.download(file)
m.download(file, '/home/john/Desktop', 'myfile.zip', progress_callback=progress)

# public file links, new (mega.nz/file/id#key) and legacy (mega.nz/#!id!key)
url = 'https://mega.nz/file/utYjgSTQ#OM4U3V5v_W4N5edSo0wolg1D5H0fwSrLD3oLnLuS9pc'
m.download_url(url, '/home/john/Downloads')
m.get_public_url_info(url)       # {'size': ..., 'name': ...}

# public folder links (also legacy mega.nz/#F!id!key)
folder = 'https://mega.nz/folder/ID#KEY'
m.list_public_folder(folder)             # [(handle, node), ...]
m.list_public_folder(folder, 'sub/dir')  # a sub path inside the folder
m.download_folder_url(folder, '/home/john/Downloads', progress_callback=progress)
m.download_url(folder)                   # same thing, auto-detected
m.download_url(folder + '/file/FILEID')  # one file inside the folder
```

Find, share, manage
-------------------

```python
m.find('myfile.doc')                          # (handle, node) or None
m.find('folder/sub/myfile.doc')               # full path from the Cloud Drive
m.find('myfile.doc', exclude_deleted=True)    # ignore anything in the trash

m.export('myfile.doc')                        # https://mega.nz/file/<id>#<key>
m.export('my_mega_folder/sub')                # https://mega.nz/folder/<id>#<key>

m.create_folder('new_folder/sub_folder')      # like mkdir -p; {name: node_id}
m.rename(file, 'my_file.doc')
m.move(file[0], folder)
m.delete(file[0])                             # move to trash
m.destroy(file[0])                            # delete permanently
m.empty_trash()

m.import_public_url(url)                      # copy a public file into your account
m.add_contact('someone@example.com')
```

Use it as a context manager to close the HTTP session when you are done:

```python
with Mega() as client:
    m = client.login(email, password)
```

More features
-------------

```python
import json

# Save/restore a session (skips the slow password key derivation)
json.dump(m.export_session(), open('session.json', 'w'))
m = Mega().login_session(json.load(open('session.json')))

m.list_folder('docs/2026')                    # [(handle, node), ...] sorted by name
m.upload_folder('./photos', dest=folder)      # recursive
m.upload_url('https://example.com/a.zip', max_size=2 * 1024**3)
```

> **Keep session files private.** A session file gives full access to your
> account. Never commit it to Git or share it.

Command line
------------

```bash
export MEGA_EMAIL=me@example.com MEGA_PASSWORD=...   # or omit for anonymous / prompt
mega-py --session ~/.mega-session info
mega-py ls docs
mega-py upload ./photos --dest backups        # file, folder or http(s) URL
mega-py download 'https://mega.nz/file/ID#KEY' -o ./downloads
mega-py ls 'https://mega.nz/folder/ID#KEY'            # list a public folder
mega-py download 'https://mega.nz/folder/ID#KEY' -o ./downloads   # whole folder
mega-py link docs/report.pdf
mega-py rm docs/old.txt --permanent
```

The `--session` file is a login token: keep it private.

Errors
------

All exceptions derive from `mega.MegaError`: `RequestError` (API error code,
`.code`), `ValidationError` (bad input / bad URL / MAC mismatch) and
`TransferCancelled` (a progress callback returned `False`).

Telegram bots (pyrogram)
------------------------

```python
import threading
from mega.contrib.pyrogram import PyrogramProgress

cancel = threading.Event()          # set() it from your "Cancel" button handler
progress = PyrogramProgress(status_message, cancel_event=cancel)
m.download_url(url, '/downloads', progress_callback=progress)
```

`PyrogramProgress` is a progress callback `(done, total, name)`. It edits the
status message at most every 2 seconds and stops the transfer when
`cancel_event` is set. Passing `statusdl_msg=status_message` (the pre-2.0 way)
still works.

Development
-----------

```bash
pip install -e ".[dev]"
pytest                 # offline tests; live tests need EMAIL and PASS env vars
ruff check src
```

Credits & license
-----------------

Apache-2.0 (see [LICENSE](https://github.com/LISA-KOREA/Mega.pyFork/blob/master/LICENSE)).
Original work by O'Dwyer Software
([odwyersoftware/mega.py](https://github.com/odwyersoftware/mega.py)) and the
AsmSafone fork; this version is maintained by LISA-KOREA. Not affiliated with
MEGA Limited.
