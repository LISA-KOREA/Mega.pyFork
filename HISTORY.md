Release History
===============

2.2.1 (2026-12-12)
------------------

-   Fix public folder links: the folder root is now found from the node
    tree (the link id is not the node handle), and every key entry of a
    node is tried until its attributes decrypt.

2.2.0 (2026-12-12)
------------------

-   Public folder links (`mega.nz/folder/ID#KEY` and legacy `#F!ID!KEY`):
    new `list_public_folder()`, `get_public_folder_files()` and
    `download_folder_url()`. `download_url()` now detects folder links
    (including links to a sub folder or a single file inside a folder).
-   CLI: `mega-py ls <folder link>` and `mega-py download <folder link>`.

2.1.2 (2026-12-11)
------------------

-   README improvements: badges, limitations, corrected examples.

2.1.1 (2026-12-11)
------------------

-   Declared support for Python 3.14 and 3.15 and added them to the CI matrix.

2.1.0 (2026-12-10)
------------------

-   Project rebranded as Mega.pyFork, maintained by LISA-KOREA.
-   Added `mega-py` command line client (`info`, `ls`, `upload`, `download`,
    `link`, `rm`).
-   Added `export_session()` / `login_session()` to resume a login.
-   Added `list_folder()`, `upload_folder()` and `upload_url()`.

2.0.0 (2026-12-10)
------------------

Breaking / behaviour changes

-   Requires Python 3.9+. Dropped the `pathlib`, `tenacity` and `humanize`
    dependencies; `pyrogram` is now optional (`pip install mega.py[telegram]`).
-   `get_link()`, `export()` and `get_upload_link()` now return current
    `https://mega.nz/file/<id>#<key>` / `https://mega.nz/folder/<id>#<key>`
    links. Pass `Mega({'legacy_links': True})` for the old `#!` / `#F!` style.
-   `find(handle=...)` now returns a `(handle, node)` tuple like the other
    lookups (it used to return the bare node dict).
-   `find('a/b/c.txt')` resolves the full path from the Cloud Drive root, and
    `exclude_deleted=True` also excludes anything nested inside the trash.
-   Errors derive from a common `MegaError`; `RequestError` no longer crashes
    on unknown error codes.

New features

-   `progress_callback(done, total, name)` for `upload()`, `download()` and
    `download_url()`; return `False` from it to cancel (`TransferCancelled`).
-   `download_url()` / `download()` no longer need a Telegram status message
    (previously they printed an error and returned `None` without one).
-   `mega.contrib.pyrogram.PyrogramProgress`: throttled Telegram progress
    message with optional cancel support. The old `statusdl_msg=` argument
    still works and uses it.
-   `download_url()` understands `mega.nz/file/<id>#<key>` and legacy links.
-   Options: `timeout`, `proxy`, `max_retries`, `legacy_links`, `verbose`.
-   Reusable HTTP session, context manager support (`with Mega() as m:`).
-   `upload()` / `create_folder()` / `move()` / `import_public_file()` accept
    either a node id or a node returned by `find()`.
-   Modern packaging (`pyproject.toml`), GitHub Actions CI, offline test suite.

Fixes

-   Anonymous login generated keys made of one random word repeated four
    times; now uses `secrets` for all key material.
-   Non-ASCII file names were mangled (latin-1 decoding); now UTF-8.
-   Last chunk of 16 bytes or fewer could corrupt the MAC computation
    (stale loop variable) during upload/download.
-   Downloads trust no remote path: file names are stripped to a basename,
    the temp file lives next to the target and is removed on failure,
    and truncated downloads are detected.
-   Request retries are bounded with exponential backoff (they used to loop
    forever on EAGAIN) and also cover network errors / HTTP 5xx.
-   Fixed a latent `NameError` when an API response was neither a list nor
    an int, `asyncio.sleep()` being called without `await`, an unraised
    `ValidationError` in `add_contact`, and `RequestError('Url key missing')`
    which itself raised `KeyError`.
-   `create_folder()` no longer mixes up same-named folders at different
    depths and uses a single `get_files()` call.
-   RSA session decryption uses `pow()` instead of a private pycryptodome API.
-   Progress bar overflow in the Telegram message (20 steps in a 10 cell bar).

1.0.8 (2020-06-25)
------------------

-   Fixes find method returning the wrong file when more than one file
    exists with that name.
-   Handle new shared file URLS.

1.0.7 (2020-03-25)
------------------

-   Fix login by calculating public RSA exponent instead of hardcoding.

1.0.6 (2020-02-03)
------------------

-   Fixes RSA public exponent issue.
-   Switches dependency pycrypto to pycryptodome.

1.0.5 (2019-11-18)
------------------

-   Increase the wait time in between failed API request retries.

1.0.4 (2019-11-18)
------------------

-   Increase the wait time in between failed API request retries.

1.0.3 (2019-11-12)
------------------

-   Fixes broken `download` method.
-   Changes `download` and `download_url` methods to return the path to
    the downloaded file, previously returned `None`.
-   Added LICENSE.

1.0.2 (2019-11-07)
------------------

-   Reverts, "Replace pycrypto dependency with pycryptodome" as breaks
    login process.

1.0.1 (2019-11-06)
------------------

-   When a request fails due to EAGAIN response, retry with exp backoff
    up to 20 seconds.
-   Adds logging, removes print statements.
-   Replace pycrypto dependency with pycryptodome.
-   Removes Python 2 specific code.

1.0.0 (2019-10-31)
------------------

-   Removes broken method `get_contacts()`.
-   Adds support for login with a v2 Mega user account.
-   Adds `export()` method to share a file or folder, returning public
    share URL with key.
-   Adds code, message attrs to RequestError exception, makes message in
    raised exceptions include more details.
-   Alters `create_folder()` to accept a path including multiple sub
    directories, adds support to create them all (similar to 'mkdir -p'
    on unix systems).
-   Adds `exclude_deleted=True` optional arg to `find()` method, to
    exclude deleted nodes from results.

0.9.20 (2019-10-17)
-------------------

-   Python 3 bugfix to `upload` method.

0.9.19 (2019-10-16)
-------------------

-   Python 3 support and bugfixes.
-   Update packaging code.
-   Added changelog.

0.9.18 (2013-07-04)
-------------------

-   Unknown

