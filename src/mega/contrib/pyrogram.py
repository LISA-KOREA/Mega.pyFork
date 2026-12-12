"""
Telegram (pyrogram) progress reporting for Mega downloads.

Requires ``pyrogram`` (``pip install Mega.pyFork[telegram]``). Usage::

    from mega.contrib.pyrogram import PyrogramProgress

    progress = PyrogramProgress(status_message, cancel_event=my_event)
    m.download_url(url, dest_path, progress_callback=progress)

Passing ``statusdl_msg=status_message`` to ``download``/``download_url``
(the old API) does the same thing. Set ``cancel_event`` (anything with an
``is_set()`` method, e.g. ``threading.Event``) from your cancel-button
handler to abort the transfer.
"""
import logging
import math
import time

from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

logger = logging.getLogger(__name__)

_UNITS = ('B', 'KB', 'MB', 'GB', 'TB')


def naturalsize(size):
    size = float(size)
    for unit in _UNITS:
        if size < 1024 or unit == _UNITS[-1]:
            return f'{size:.0f} {unit}' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024


class PyrogramProgress:
    def __init__(self, message, interval=2.0, cancel_event=None,
                 cancel_callback_data='cancel_mega',
                 title='📥**Downloading Mega Link...**'):
        self.message = message
        self.interval = interval
        self.cancel_event = cancel_event
        self.cancel_callback_data = cancel_callback_data
        self.title = title
        self._last_edit = 0.0

    def __call__(self, done, total, name):
        if self.cancel_event is not None and self.cancel_event.is_set():
            return False

        now = time.monotonic()
        finished = total and done >= total
        # Edits are throttled to stay clear of Telegram's flood limits.
        if not finished and now - self._last_edit < self.interval:
            return None
        self._last_edit = now

        percentage = (done * 100 / total) if total else 100.0
        filled = min(10, math.floor(percentage / 10))
        bar = '▣' * filled + '▢' * (10 - filled)
        text = (f'{self.title}\n[{bar}]\n\n'
                f'➩ 📦**Progress**: {percentage:.2f}%\n'
                f'➩ 📛**Name**: `{name}`\n'
                f'➩ ✅**Done**: {naturalsize(done)}\n'
                f'➩ 📁**Size**: {naturalsize(total)}')
        markup = InlineKeyboardMarkup([[
            InlineKeyboardButton('❌ Cancel',
                                 callback_data=self.cancel_callback_data)
        ]])
        try:
            self.message.edit(text, reply_markup=markup)
        except MessageNotModified:
            pass
        except FloodWait as exc:
            time.sleep(getattr(exc, 'value', None) or getattr(exc, 'x', 1))
        except Exception:  # never let a UI error break the transfer
            logger.debug('Could not update status message', exc_info=True)
        return None
