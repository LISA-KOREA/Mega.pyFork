import binascii
import hashlib
import json
import logging
import math
import os
import re
import secrets
import tempfile
import time
from pathlib import Path, PurePath
from urllib.parse import unquote, urlparse

import requests
from Crypto.Cipher import AES
from Crypto.Util import Counter

from .crypto import (
    a32_to_base64,
    a32_to_str,
    base64_to_a32,
    base64_url_decode,
    base64_url_encode,
    chunk_mac,
    decrypt_attr,
    decrypt_key,
    encrypt_attr,
    encrypt_key,
    get_chunks,
    make_id,
    mpi_to_int,
    prepare_key,
    random_a32,
    str_to_a32,
    stringhash,
)
from .errors import RequestError, TransferCancelled, ValidationError

logger = logging.getLogger(__name__)

# Matches both link styles, for files:
#   https://mega.nz/file/<id>#<key>      (current)
#   https://mega.nz/#!<id>!<key>         (legacy)
_FILE_URL_RE = re.compile(
    r'(?:/file/(?P<id>[\w-]{8})#(?P<key>[\w,-]+))'
    r'|(?:#!(?P<lid>[\w-]{8})!(?P<lkey>[\w,-]+))')
_FOLDER_URL_RE = re.compile(r'/folder/[\w-]{8}#|#F!')
# Public folder links, optionally pointing at a sub folder / file:
#   https://mega.nz/folder/<id>#<key>[/folder/<id>|/file/<id>]   (current)
#   https://mega.nz/#F!<id>!<key>[!<subfolder id>]               (legacy)
_FOLDER_PARSE_RE = re.compile(
    r'(?:/folder/(?P<id>[\w-]{8})#(?P<key>[\w-]+)'
    r'(?:/(?P<kind>folder|file)/(?P<sub>[\w-]{8}))?)'
    r'|(?:#F!(?P<lid>[\w-]{8})!(?P<lkey>[\w-]+)(?:!(?P<lsub>[\w-]{8}))?)')
_EMAIL_RE = re.compile(r'[^@\s]+@[^@\s]+\.[^@\s]+$')

UPLOAD_CHUNK_RETRIES = 3


def _read_exact(raw, size):
    """Read exactly ``size`` bytes from a file-like object (or until EOF)."""
    buf = bytearray()
    while len(buf) < size:
        part = raw.read(size - len(buf))
        if not part:
            break
        buf.extend(part)
    return bytes(buf)


def _safe_filename(name):
    """Strip any directory component from a remote supplied file name."""
    name = os.path.basename(str(name).replace('\\', '/')).strip()
    return name if name not in ('', '.', '..') else 'download'


def _filename_from_response(headers, url_path):
    """Best effort file name from Content-Disposition or the URL path."""
    disposition = headers.get('Content-Disposition', '')
    match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition,
                      re.IGNORECASE)
    name = unquote(match.group(1)) if match else unquote(url_path)
    return _safe_filename(name)


def _report(callback, done, total, name):
    """Call a progress callback; a ``False`` return value cancels."""
    if callback is not None and callback(done, total, name) is False:
        raise TransferCancelled(f'Transfer of {name!r} cancelled')


class Mega:
    """
    Client for the Mega.nz API.

    ``options`` (all optional):

    * ``timeout``      - seconds to wait for API/transfer responses (160)
    * ``proxy``        - proxy URL used for every request
    * ``max_retries``  - retries for temporary API/network failures (8)
    * ``legacy_links`` - generate ``mega.nz/#!id!key`` links instead of
                         ``mega.nz/file/id#key``
    * ``verbose``      - enable INFO level logging
    """

    def __init__(self, options=None):
        self.options = options = dict(options or {})
        self.schema = 'https'
        self.domain = 'mega.nz'  # used to build public links
        self.api_domain = options.get('api_domain', 'mega.co.nz')
        self.timeout = options.get('timeout', 160)
        self.max_retries = options.get('max_retries', 8)
        self.sid = None
        self.sequence_num = secrets.randbits(32)
        self.request_id = make_id(10)
        self.root_id = None
        self.inbox_id = None
        self.trashbin_id = None
        self._trash_folder_node_id = None

        self._session = requests.Session()
        if options.get('proxy'):
            self._session.proxies = {
                'http': options['proxy'],
                'https': options['proxy'],
            }
        if options.get('verbose'):
            logging.basicConfig(level=logging.INFO)

    # ------------------------------------------------------------------
    # Session handling
    # ------------------------------------------------------------------
    @property
    def api_url(self):
        return f'{self.schema}://g.api.{self.api_domain}/cs'

    def close(self):
        """Close the underlying HTTP session."""
        self._session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------
    def login(self, email=None, password=None):
        if email:
            self._login_user(email, password)
        else:
            self.login_anonymous()
        self.get_files()
        self._trash_folder_node_id = self.trashbin_id
        logger.info('Login complete')
        return self

    def _login_user(self, email, password):
        logger.info('Logging in user...')
        email = email.lower()
        get_user_salt_resp = self._api_request({'a': 'us0', 'user': email})
        try:
            user_salt = base64_to_a32(get_user_salt_resp['s'])
        except KeyError:
            # v1 user account
            password_aes = prepare_key(str_to_a32(password))
            user_hash = stringhash(email, password_aes)
        else:
            # v2 user account
            pbkdf2_key = hashlib.pbkdf2_hmac(hash_name='sha512',
                                             password=password.encode(),
                                             salt=a32_to_str(user_salt),
                                             iterations=100000,
                                             dklen=32)
            password_aes = str_to_a32(pbkdf2_key[:16])
            user_hash = base64_url_encode(pbkdf2_key[-16:])
        resp = self._api_request({'a': 'us', 'user': email, 'uh': user_hash})
        if isinstance(resp, int):
            raise RequestError(resp)
        self._login_process(resp, password_aes)

    def login_anonymous(self):
        logger.info('Logging in anonymous temporary user...')
        master_key = random_a32(4)
        password_key = random_a32(4)
        session_self_challenge = random_a32(4)

        user = self._api_request({
            'a': 'up',
            'k': a32_to_base64(encrypt_key(master_key, password_key)),
            'ts': base64_url_encode(
                a32_to_str(session_self_challenge) +
                a32_to_str(encrypt_key(session_self_challenge, master_key)))
        })

        resp = self._api_request({'a': 'us', 'user': user})
        if isinstance(resp, int):
            raise RequestError(resp)
        self._login_process(resp, password_key)

    def _login_process(self, resp, password):
        encrypted_master_key = base64_to_a32(resp['k'])
        self.master_key = decrypt_key(encrypted_master_key, password)
        if 'tsid' in resp:
            tsid = base64_url_decode(resp['tsid'])
            key_encrypted = a32_to_str(
                encrypt_key(str_to_a32(tsid[:16]), self.master_key))
            if key_encrypted == tsid[-16:]:
                self.sid = resp['tsid']
        elif 'csid' in resp:
            encrypted_rsa_private_key = base64_to_a32(resp['privk'])
            rsa_private_key = decrypt_key(encrypted_rsa_private_key,
                                          self.master_key)

            private_key = a32_to_str(rsa_private_key)
            # The private_key contains 4 MPI integers concatenated together.
            rsa_private_key = [0, 0, 0, 0]
            for i in range(4):
                # An MPI integer has a 2-byte header which describes the
                # number of bits in the integer.
                bitlength = (private_key[0] * 256) + private_key[1]
                bytelength = math.ceil(bitlength / 8)
                # Add 2 bytes to accommodate the MPI header
                bytelength += 2
                rsa_private_key[i] = mpi_to_int(private_key[:bytelength])
                private_key = private_key[bytelength:]

            first_factor_p = rsa_private_key[0]
            second_factor_q = rsa_private_key[1]
            private_exponent_d = rsa_private_key[2]
            rsa_modulus_n = first_factor_p * second_factor_q

            # Raw RSA decryption: c^d mod n (no padding is used by Mega).
            encrypted_sid = mpi_to_int(base64_url_decode(resp['csid']))
            sid = '%x' % pow(encrypted_sid, private_exponent_d, rsa_modulus_n)
            sid = binascii.unhexlify('0' + sid if len(sid) % 2 else sid)
            self.sid = base64_url_encode(sid[:43])

    # ------------------------------------------------------------------
    # Low level API access
    # ------------------------------------------------------------------
    def _api_request(self, data, params=None):
        # ensure input data is a list
        if not isinstance(data, list):
            data = [data]
        payload = json.dumps(data)

        delay = 2
        for attempt in range(self.max_retries + 1):
            query = {'id': self.sequence_num}
            self.sequence_num += 1
            if self.sid:
                query['sid'] = self.sid
            if params:
                query.update(params)

            failure = None
            try:
                response = self._session.post(self.api_url,
                                              params=query,
                                              data=payload,
                                              timeout=self.timeout)
                response.raise_for_status()
                json_resp = json.loads(response.text)
            except (requests.ConnectionError, requests.Timeout,
                    requests.HTTPError, ValueError) as exc:
                failure = exc
            else:
                if isinstance(json_resp, int):
                    code = json_resp
                elif (isinstance(json_resp, list) and json_resp
                      and isinstance(json_resp[0], int)):
                    code = json_resp[0]
                else:
                    code = None

                if code == -3:
                    failure = RequestError(code)
                elif code is not None and code < 0:
                    raise RequestError(code)
                elif code is not None:
                    return code
                elif isinstance(json_resp, list) and json_resp:
                    return json_resp[0]
                elif isinstance(json_resp, dict):
                    return json_resp
                else:
                    raise ValidationError(
                        f'Unexpected API response: {json_resp!r}')

            if attempt >= self.max_retries:
                raise failure
            logger.info('Request failed (%s), retrying in %ss', failure,
                        delay)
            time.sleep(delay)
            delay = min(delay * 2, 60)

    # ------------------------------------------------------------------
    # URL helpers
    # ------------------------------------------------------------------
    def _parse_url(self, url):
        """Parse a public *file* url into ``'<file_id>!<key>'``."""
        url = re.sub(r'\s+', '', str(url))
        match = _FILE_URL_RE.search(url)
        if match:
            file_id = match.group('id') or match.group('lid')
            key = match.group('key') or match.group('lkey')
            return f'{file_id}!{key}'
        if _FOLDER_URL_RE.search(url):
            raise ValidationError(
                'This is a folder link: use download_folder_url() / '
                'list_public_folder()')
        raise ValidationError('Url key missing')

    @staticmethod
    def _is_folder_url(url):
        return bool(_FOLDER_URL_RE.search(re.sub(r'\s+', '', str(url))))

    def _parse_folder_url(self, url):
        """
        Parse a public *folder* url into
        ``(folder_id, folder_key, sub_kind, sub_id)``; ``sub_kind`` is
        ``'folder'``, ``'file'`` or ``None``.
        """
        url = re.sub(r'\s+', '', str(url))
        match = _FOLDER_PARSE_RE.search(url)
        if not match:
            raise ValidationError('Not a valid folder link')
        folder_id = match.group('id') or match.group('lid')
        key = match.group('key') or match.group('lkey')
        sub_id = match.group('sub') or match.group('lsub')
        sub_kind = match.group('kind') or ('folder' if sub_id else None)
        return folder_id, key, sub_kind, sub_id

    def _file_url(self, handle, key):
        base = f'{self.schema}://{self.domain}'
        if self.options.get('legacy_links'):
            return f'{base}/#!{handle}!{key}'
        return f'{base}/file/{handle}#{key}'

    def _folder_url(self, handle, key):
        base = f'{self.schema}://{self.domain}'
        if self.options.get('legacy_links'):
            return f'{base}/#F!{handle}!{key}'
        return f'{base}/folder/{handle}#{key}'

    @staticmethod
    def _node_data(node):
        """Accept either a ``(handle, node)`` tuple or a bare node dict."""
        if isinstance(node, (tuple, list)):
            return node[1]
        return node

    @staticmethod
    def _node_id(node):
        """Accept a node tuple, node dict or handle and return the handle."""
        if node is None:
            return None
        if isinstance(node, (tuple, list)):
            return node[0]
        if isinstance(node, dict):
            return node['h']
        return node

    # ------------------------------------------------------------------
    # Nodes
    # ------------------------------------------------------------------
    def _process_file(self, file, shared_keys):
        if file['t'] == 0 or file['t'] == 1:
            keys = dict(
                keypart.split(':', 1) for keypart in file['k'].split('/')
                if ':' in keypart)
            uid = file['u']
            key = None
            # my objects
            if uid in keys:
                key = decrypt_key(base64_to_a32(keys[uid]), self.master_key)
            # shared folders
            elif 'su' in file and 'sk' in file and ':' in file['k']:
                shared_key = decrypt_key(base64_to_a32(file['sk']),
                                         self.master_key)
                key = decrypt_key(base64_to_a32(keys[file['h']]), shared_key)
                if file['su'] not in shared_keys:
                    shared_keys[file['su']] = {}
                shared_keys[file['su']][file['h']] = shared_key
            # shared files
            elif file['u'] and file['u'] in shared_keys:
                for hkey in shared_keys[file['u']]:
                    shared_key = shared_keys[file['u']][hkey]
                    if hkey in keys:
                        key = keys[hkey]
                        key = decrypt_key(base64_to_a32(key), shared_key)
                        break
            if file['h'] and file['h'] in shared_keys.get('EXP', ()):
                shared_key = shared_keys['EXP'][file['h']]
                encrypted_key = str_to_a32(
                    base64_url_decode(file['k'].split(':')[-1]))
                key = decrypt_key(encrypted_key, shared_key)
                file['shared_folder_key'] = shared_key
            if key is not None:
                # file
                if file['t'] == 0:
                    k = (key[0] ^ key[4], key[1] ^ key[5], key[2] ^ key[6],
                         key[3] ^ key[7])
                    file['iv'] = key[4:6] + (0, 0)
                    file['meta_mac'] = key[6:8]
                # folder
                else:
                    k = key
                file['key'] = key
                file['k'] = k
                attributes = base64_url_decode(file['a'])
                attributes = decrypt_attr(attributes, k)
                file['a'] = attributes
            # other => wrong object
            elif file['k'] == '':
                file['a'] = False
        elif file['t'] == 2:
            self.root_id = file['h']
            file['a'] = {'n': 'Cloud Drive'}
        elif file['t'] == 3:
            self.inbox_id = file['h']
            file['a'] = {'n': 'Inbox'}
        elif file['t'] == 4:
            self.trashbin_id = file['h']
            file['a'] = {'n': 'Rubbish Bin'}
        return file

    def _init_shared_keys(self, files, shared_keys):
        """
        Init shared key not associated with a user.
        Seems to happen when a folder is shared,
        some files are exchanged and then the
        folder is un-shared.
        Keys are stored in files['s'] and files['ok']
        """
        ok_dict = {}
        for ok_item in files['ok']:
            shared_key = decrypt_key(base64_to_a32(ok_item['k']),
                                     self.master_key)
            ok_dict[ok_item['h']] = shared_key
        for s_item in files['s']:
            if s_item['u'] not in shared_keys:
                shared_keys[s_item['u']] = {}
            if s_item['h'] in ok_dict:
                shared_keys[s_item['u']][s_item['h']] = ok_dict[s_item['h']]
        self.shared_keys = shared_keys

    def _root_node_id(self):
        if self.root_id is None:
            self.get_files()
        return self.root_id

    def _is_deleted(self, handle, files):
        """True if the node is the trash or lives anywhere inside it."""
        trash_id = self.trashbin_id or self._trash_folder_node_id
        seen = set()
        current = handle
        while current in files and current not in seen:
            if current == trash_id:
                return True
            seen.add(current)
            current = files[current].get('p')
        return False

    @staticmethod
    def _split_path(path):
        if isinstance(path, PurePath):
            path = path.as_posix()
        return [part for part in str(path).split('/') if part]

    def find_path_descriptor(self, path, files=()):
        """
        Find descriptor of folder inside a path. i.e.: folder1/folder2/folder3
        Params:
            path, string like folder1/folder2/folder3
        Return:
            Descriptor (str) of folder3 if exists, None otherwise
        """
        files = files or self.get_files()
        current = self._root_node_id()
        for part in self._split_path(path):
            current = self._child_folder(files, current, part)
            if current is None:
                return None
        return current

    @staticmethod
    def _child_folder(files, parent, name):
        for handle, node in files.items():
            if (node.get('p') == parent and node['t'] == 1 and node['a']
                    and node['a'].get('n') == name):
                return handle
        return None

    def find(self, filename=None, handle=None, exclude_deleted=False):
        """
        Return a ``(handle, node)`` tuple for the given name, path
        (``folder/sub/file.txt``) or handle, or ``None`` if not found.
        """
        files = self.get_files()
        if handle:
            return (handle, files[handle]) if handle in files else None
        parts = self._split_path(filename) if filename else []
        if not parts:
            return None

        if len(parts) == 1:
            # bare name: first match anywhere in the account
            for node_id, node in files.items():
                if node['a'] and node['a'].get('n') == parts[0]:
                    if exclude_deleted and self._is_deleted(node_id, files):
                        continue
                    return (node_id, node)
            return None

        # full path, resolved from the root of the cloud drive
        current = self._root_node_id()
        found = None
        for part in parts:
            found = None
            for node_id, node in files.items():
                if (node.get('p') == current and node['a']
                        and node['a'].get('n') == part):
                    found = (node_id, node)
                    break
            if found is None:
                return None
            current = found[0]
        if exclude_deleted and self._is_deleted(found[0], files):
            return None
        return found

    def get_files(self):
        logger.info('Getting all files...')
        files = self._api_request({'a': 'f', 'c': 1, 'r': 1})
        files_dict = {}
        shared_keys = {}
        self._init_shared_keys(files, shared_keys)
        for file in files['f']:
            processed_file = self._process_file(file, shared_keys)
            # ensure each file has a name before returning
            if processed_file['a']:
                files_dict[file['h']] = processed_file
        return files_dict

    def get_node_by_type(self, type):
        """
        Get a node by it's numeric type id, e.g:
        0: file
        1: dir
        2: special: root cloud drive
        3: special: inbox
        4: special trash bin
        """
        nodes = self.get_files()
        for node in list(nodes.items()):
            if node[1]['t'] == type:
                return node

    def get_files_in_node(self, target):
        """
        Get all files in a given target, e.g. 4=trash
        """
        if isinstance(target, int):
            # convert special nodes (e.g. trash)
            node_id = self.get_node_by_type(target)[0]
        else:
            node_id = self._node_id(target)

        files = self._api_request({'a': 'f', 'c': 1})
        files_dict = {}
        shared_keys = {}
        self._init_shared_keys(files, shared_keys)
        for file in files['f']:
            processed_file = self._process_file(file, shared_keys)
            if processed_file['a'] and processed_file['p'] == node_id:
                files_dict[file['h']] = processed_file
        return files_dict

    def get_id_from_public_handle(self, public_handle):
        # get node data
        node_data = self._api_request({'a': 'f', 'f': 1, 'p': public_handle})
        return self.get_id_from_obj(node_data)

    def get_id_from_obj(self, node_data):
        """
        Get node id from a file object
        """
        node_id = None
        for i in node_data['f']:
            if i['h'] != '':
                node_id = i['h']
        return node_id

    # ------------------------------------------------------------------
    # Links
    # ------------------------------------------------------------------
    def get_upload_link(self, file):
        """
        Get a files public link inc. decrypted key
        Requires upload() response as input
        """
        if 'f' in file:
            file = file['f'][0]
            public_handle = self._api_request({'a': 'l', 'n': file['h']})
            file_key = file['k'][file['k'].index(':') + 1:]
            decrypted_key = a32_to_base64(
                decrypt_key(base64_to_a32(file_key), self.master_key))
            return self._file_url(public_handle, decrypted_key)
        raise ValueError('Upload() response required as input, '
                         'use get_link() for regular file input')

    def get_link(self, file):
        """
        Get a file public link from given file object
        """
        file = self._node_data(file)
        if 'h' in file and 'k' in file:
            public_handle = self._api_request({'a': 'l', 'n': file['h']})
            decrypted_key = a32_to_base64(file['key'])
            return self._file_url(public_handle, decrypted_key)
        raise ValidationError('File id and key must be present')

    def get_folder_link(self, file):
        file = self._node_data(file)
        if 'h' in file and 'k' in file:
            public_handle = self._api_request({'a': 'l', 'n': file['h']})
            decrypted_key = a32_to_base64(file['shared_folder_key'])
            return self._folder_url(public_handle, decrypted_key)
        raise ValidationError('File id and key must be present')

    def export(self, path=None, node_id=None):
        nodes = self.get_files()
        if node_id:
            node = (node_id, nodes[node_id]) if node_id in nodes else None
        else:
            node = self.find(path)
        if node is None:
            raise ValidationError('Node not found')

        node_data = self._node_data(node)
        if node_data['t'] == 0:
            return self.get_link(node)
        try:
            # If already exported
            return self.get_folder_link(node)
        except (RequestError, KeyError):
            pass

        master_key_cipher = AES.new(a32_to_str(self.master_key), AES.MODE_ECB)
        ha = base64_url_encode(
            master_key_cipher.encrypt(node_data['h'].encode('utf8') +
                                      node_data['h'].encode('utf8')))

        share_key = secrets.token_bytes(16)
        ok = base64_url_encode(master_key_cipher.encrypt(share_key))

        share_key_cipher = AES.new(share_key, AES.MODE_ECB)
        encrypted_node_key = base64_url_encode(
            share_key_cipher.encrypt(a32_to_str(node_data['k'])))

        node_id = node_data['h']
        self._api_request([{
            'a': 's2',
            'n': node_id,
            's': [{'u': 'EXP', 'r': 0}],
            'i': self.request_id,
            'ok': ok,
            'ha': ha,
            'cr': [[node_id], [node_id], [0, 0, encrypted_node_key]],
        }])
        nodes = self.get_files()
        return self.get_folder_link(nodes[node_id])

    # ------------------------------------------------------------------
    # Account
    # ------------------------------------------------------------------
    def get_user(self):
        return self._api_request({'a': 'ug'})

    def get_quota(self):
        """
        Get the account's storage quota in MegaBytes
        """
        json_resp = self._api_request({
            'a': 'uq',
            'xfer': 1,
            'strg': 1,
            'v': 1
        })
        # convert bytes to megabytes
        return json_resp['mstrg'] / 1048576

    def get_storage_space(self, giga=False, mega=False, kilo=False):
        """
        Get the current storage space.
        Return a dict containing at least:
          'used' : the used space on the account
          'total' : the maximum space allowed with current plan
        All storage space are in bytes unless asked differently.
        """
        if sum(1 if x else 0 for x in (kilo, mega, giga)) > 1:
            raise ValueError('Only one unit prefix can be specified')
        unit_coef = 1
        if kilo:
            unit_coef = 1024
        if mega:
            unit_coef = 1048576
        if giga:
            unit_coef = 1073741824
        json_resp = self._api_request({'a': 'uq', 'xfer': 1, 'strg': 1})
        return {
            'used': json_resp['cstrg'] / unit_coef,
            'total': json_resp['mstrg'] / unit_coef,
        }

    def get_balance(self):
        """
        Get account monetary balance, Pro accounts only
        """
        user_data = self._api_request({'a': 'uq', 'pro': 1})
        if 'balance' in user_data:
            return user_data['balance']

    # ------------------------------------------------------------------
    # Delete / trash
    # ------------------------------------------------------------------
    def delete(self, public_handle):
        """
        Delete a file by its public handle
        """
        return self.move(public_handle, 4)

    def delete_url(self, url):
        """
        Delete a file by its url
        """
        public_handle = self._parse_url(url).split('!')[0]
        file_id = self.get_id_from_public_handle(public_handle)
        return self.move(file_id, 4)

    def destroy(self, file_id):
        """
        Destroy a file by its private id
        """
        return self._api_request({
            'a': 'd',
            'n': file_id,
            'i': self.request_id
        })

    def destroy_url(self, url):
        """
        Destroy a file by its url
        """
        public_handle = self._parse_url(url).split('!')[0]
        file_id = self.get_id_from_public_handle(public_handle)
        return self.destroy(file_id)

    def empty_trash(self):
        # get list of files in rubbish bin
        files = self.get_files_in_node(4)

        if files:
            post_list = [{'a': 'd', 'n': file, 'i': self.request_id}
                         for file in files]
            return self._api_request(post_list)

    # ------------------------------------------------------------------
    # Download
    # ------------------------------------------------------------------
    @staticmethod
    def _resolve_progress(progress_callback, statusdl_msg):
        if progress_callback is not None:
            return progress_callback
        if statusdl_msg is not None:
            # Legacy Telegram (pyrogram) status message support. Imported
            # lazily so pyrogram is only needed if you actually use it.
            from .contrib.pyrogram import PyrogramProgress
            return PyrogramProgress(statusdl_msg)
        return None

    def download(self, file, dest_path=None, dest_filename=None,
                 progress_callback=None, statusdl_msg=None):
        """
        Download a file by it's file object (as returned by ``find()``).

        ``progress_callback(done, total, name)`` is called after every
        chunk; return ``False`` from it to cancel the download.
        Returns the ``pathlib.Path`` of the downloaded file.
        """
        return self._download_file(file_handle=None,
                                   file_key=None,
                                   file=self._node_data(file),
                                   dest_path=dest_path,
                                   dest_filename=dest_filename,
                                   progress_callback=progress_callback,
                                   statusdl_msg=statusdl_msg,
                                   is_public=False)

    def download_url(self, url, dest_path=None, dest_filename=None,
                     statusdl_msg=None, progress_callback=None):
        """
        Download a file by it's public url (``mega.nz/file/..`` or the
        legacy ``mega.nz/#!..`` style). Public *folder* links are handed to
        :meth:`download_folder_url`.
        """
        if self._is_folder_url(url):
            return self.download_folder_url(
                url, dest_path, progress_callback=progress_callback,
                statusdl_msg=statusdl_msg, dest_filename=dest_filename)
        file_id, file_key = self._parse_url(url).split('!')
        return self._download_file(file_handle=file_id,
                                   file_key=file_key,
                                   dest_path=dest_path,
                                   dest_filename=dest_filename,
                                   statusdl_msg=statusdl_msg,
                                   progress_callback=progress_callback,
                                   is_public=True)

    def _download_file(self,
                       file_handle,
                       file_key,
                       dest_path=None,
                       dest_filename=None,
                       statusdl_msg=None,
                       progress_callback=None,
                       is_public=False,
                       file=None,
                       folder_id=None):
        callback = self._resolve_progress(progress_callback, statusdl_msg)

        if file is None:
            file_key = base64_to_a32(file_key)
            request = {'a': 'g', 'g': 1}
            request['p' if is_public else 'n'] = file_handle
            file_data = self._api_request(request)
            k = (file_key[0] ^ file_key[4], file_key[1] ^ file_key[5],
                 file_key[2] ^ file_key[6], file_key[3] ^ file_key[7])
            iv = file_key[4:6] + (0, 0)
            meta_mac = file_key[6:8]
        else:
            if file.get('t') != 0:
                raise ValidationError('Only files can be downloaded')
            file_data = self._api_request(
                {'a': 'g', 'g': 1, 'n': file['h']},
                params={'n': folder_id} if folder_id else None)
            k = file['k']
            iv = file['iv']
            meta_mac = file['meta_mac']

        # Seems to happen sometimes... When this occurs, files are
        # inaccessible also in the official web app.
        # Strangely, files can come back later.
        if 'g' not in file_data:
            raise ValidationError('File not accessible anymore')
        file_url = file_data['g']
        file_size = file_data['s']
        attribs = decrypt_attr(base64_url_decode(file_data['at']), k)
        if not attribs and dest_filename is None:
            raise ValidationError(
                'Could not decrypt file attributes (wrong key?)')

        file_name = _safe_filename(dest_filename or attribs['n'])
        out_dir = Path(str(dest_path)) if dest_path else Path('.')
        out_dir.mkdir(parents=True, exist_ok=True)
        output_path = out_dir / file_name

        k_str = a32_to_str(k)
        counter = Counter.new(128,
                              initial_value=((iv[0] << 32) + iv[1]) << 64)
        aes = AES.new(k_str, AES.MODE_CTR, counter=counter)
        mac_encryptor = AES.new(k_str, AES.MODE_CBC, b'\0' * 16)
        iv_str = a32_to_str([iv[0], iv[1], iv[0], iv[1]])
        mac_str = b'\0' * 16

        tmp = tempfile.NamedTemporaryFile(mode='w+b',
                                          prefix='megapy_',
                                          suffix='.part',
                                          dir=out_dir,
                                          delete=False)
        try:
            with tmp, self._session.get(file_url,
                                        stream=True,
                                        timeout=self.timeout) as resp:
                resp.raise_for_status()
                done = 0
                for _, chunk_size in get_chunks(file_size):
                    chunk = _read_exact(resp.raw, chunk_size)
                    if len(chunk) != chunk_size:
                        raise ValidationError('Download truncated')
                    chunk = aes.decrypt(chunk)
                    tmp.write(chunk)

                    block_mac = chunk_mac(k_str, iv_str, chunk)
                    if block_mac is not None:
                        mac_str = mac_encryptor.encrypt(block_mac)

                    done += len(chunk)
                    _report(callback, done, file_size, file_name)
                    logger.info('%s of %s downloaded', done, file_size)

            file_mac = str_to_a32(mac_str)
            # check mac integrity
            if (file_mac[0] ^ file_mac[1],
                    file_mac[2] ^ file_mac[3]) != tuple(meta_mac):
                raise ValidationError('Mismatched mac')
            os.replace(tmp.name, output_path)
        except BaseException:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
            raise
        return output_path

    # ------------------------------------------------------------------
    # Upload
    # ------------------------------------------------------------------
    def _post_chunk(self, url, data):
        for attempt in range(UPLOAD_CHUNK_RETRIES):
            try:
                resp = self._session.post(url, data=data,
                                          timeout=self.timeout)
                resp.raise_for_status()
                break
            except (requests.ConnectionError, requests.Timeout,
                    requests.HTTPError):
                if attempt == UPLOAD_CHUNK_RETRIES - 1:
                    raise
                time.sleep(2 ** attempt)
        text = resp.text
        if re.fullmatch(r'-\d+', text.strip()):
            raise RequestError(int(text))
        return text

    def upload(self, filename, dest=None, dest_filename=None,
               progress_callback=None):
        """
        Upload a file, optionally into ``dest`` (a node id, or a node
        returned by ``find()``), under another name.

        ``progress_callback(done, total, name)`` is called after every
        chunk; return ``False`` from it to cancel the upload.
        """
        dest = self._node_id(dest) or self._root_node_id()
        dest_filename = dest_filename or os.path.basename(filename)

        file_size = os.path.getsize(filename)
        ul_url = self._api_request({'a': 'u', 's': file_size})['p']

        # generate random aes key (128) + nonce for file
        ul_key = random_a32(6)
        k_str = a32_to_str(ul_key[:4])
        count = Counter.new(
            128, initial_value=((ul_key[4] << 32) + ul_key[5]) << 64)
        aes = AES.new(k_str, AES.MODE_CTR, counter=count)

        mac_encryptor = AES.new(k_str, AES.MODE_CBC, b'\0' * 16)
        iv_str = a32_to_str([ul_key[4], ul_key[5], ul_key[4], ul_key[5]])
        mac_str = b'\0' * 16
        completion_file_handle = None

        with open(filename, 'rb') as input_file:
            if file_size > 0:
                uploaded = 0
                for chunk_start, chunk_size in get_chunks(file_size):
                    chunk = input_file.read(chunk_size)

                    block_mac = chunk_mac(k_str, iv_str, chunk)
                    if block_mac is not None:
                        mac_str = mac_encryptor.encrypt(block_mac)

                    completion_file_handle = self._post_chunk(
                        f'{ul_url}/{chunk_start}', aes.encrypt(chunk))
                    uploaded += len(chunk)
                    logger.info('%s of %s uploaded', uploaded, file_size)
                    _report(progress_callback, uploaded, file_size,
                            dest_filename)
            else:
                completion_file_handle = self._post_chunk(f'{ul_url}/0', b'')
                _report(progress_callback, 0, 0, dest_filename)

        if not completion_file_handle:
            raise ValidationError('Upload did not return a file handle')

        logger.info('Chunks uploaded, setting attributes to complete upload')
        file_mac = str_to_a32(mac_str)

        # determine meta mac
        meta_mac = (file_mac[0] ^ file_mac[1], file_mac[2] ^ file_mac[3])

        encrypt_attribs = base64_url_encode(
            encrypt_attr({'n': dest_filename}, ul_key[:4]))
        key = [
            ul_key[0] ^ ul_key[4], ul_key[1] ^ ul_key[5],
            ul_key[2] ^ meta_mac[0], ul_key[3] ^ meta_mac[1], ul_key[4],
            ul_key[5], meta_mac[0], meta_mac[1]
        ]
        encrypted_key = a32_to_base64(encrypt_key(key, self.master_key))
        data = self._api_request({
            'a': 'p',
            't': dest,
            'i': self.request_id,
            'n': [{
                'h': completion_file_handle,
                't': 0,
                'a': encrypt_attribs,
                'k': encrypted_key
            }]
        })
        logger.info('Upload complete')
        return data

    # ------------------------------------------------------------------
    # Sessions, listing, folder and URL uploads
    # ------------------------------------------------------------------
    def export_session(self):
        """
        Return a JSON-serialisable dict that ``login_session()`` can use to
        log in again without the (slow) password key derivation.
        Treat it like a password: anyone holding it can access the account.
        """
        if not self.sid:
            raise ValidationError('Not logged in')
        return {'sid': self.sid,
                'master_key': a32_to_base64(self.master_key)}

    def login_session(self, session):
        """Resume a session created by ``export_session()`` (dict or JSON)."""
        if isinstance(session, str):
            session = json.loads(session)
        self.sid = session['sid']
        self.master_key = base64_to_a32(session['master_key'])
        self.get_files()  # raises RequestError(ESID) if it has expired
        self._trash_folder_node_id = self.trashbin_id
        return self

    def list_folder(self, path=None):
        """
        List the direct children of a folder as ``(handle, node)`` tuples,
        sorted by name. ``path`` may be ``None`` (Cloud Drive root), a path
        like ``'docs/2026'``, a node from ``find()`` or a node id.
        """
        files = self.get_files()
        if path in (None, '', '/'):
            parent = self._root_node_id()
        elif isinstance(path, (str, PurePath)):
            found = self.find(path)
            if found is None:
                raise ValidationError(f'Folder not found: {path}')
            parent = found[0]
        else:
            parent = self._node_id(path)
        if parent not in files or files[parent]['t'] == 0:
            raise ValidationError('Not a folder')
        return sorted(((h, n) for h, n in files.items()
                       if n.get('p') == parent),
                      key=lambda item: item[1]['a'].get('n', '').lower())

    def upload_folder(self, local_dir, dest=None, progress_callback=None):
        """
        Recursively upload a local directory (symlinks are skipped).
        Returns ``{'folder': <node id>, 'files': [<upload responses>]}``.
        """
        local = Path(str(local_dir))
        if not local.is_dir():
            raise ValidationError(f'Not a directory: {local}')
        top = self.create_folder(local.name, dest=dest)[local.name]
        uploaded = []

        def walk(directory, node_id):
            for entry in sorted(directory.iterdir()):
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    walk(entry, self.create_folder(entry.name,
                                                   dest=node_id)[entry.name])
                elif entry.is_file():
                    uploaded.append(self.upload(
                        str(entry), dest=node_id,
                        progress_callback=progress_callback))

        walk(local, top)
        return {'folder': top, 'files': uploaded}

    def upload_url(self, url, dest=None, dest_filename=None,
                   progress_callback=None, max_size=None):
        """
        Download a http(s) URL to a temporary file and upload it to Mega.
        ``max_size`` (bytes) aborts oversized downloads.
        """
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            raise ValidationError('Only http(s) URLs are supported')
        tmp_name = None
        try:
            with self._session.get(url, stream=True,
                                   timeout=self.timeout) as resp:
                resp.raise_for_status()
                name = _safe_filename(dest_filename) if dest_filename else \
                    _filename_from_response(resp.headers, parsed.path)
                with tempfile.NamedTemporaryFile(prefix='megapy_',
                                                 delete=False) as tmp:
                    tmp_name = tmp.name
                    size = 0
                    for part in resp.iter_content(1024 * 1024):
                        size += len(part)
                        if max_size is not None and size > max_size:
                            raise ValidationError('File exceeds max_size')
                        tmp.write(part)
            return self.upload(tmp_name, dest=dest, dest_filename=name,
                               progress_callback=progress_callback)
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Folders / move / rename
    # ------------------------------------------------------------------
    def _mkdir(self, name, parent_node_id):
        # generate random aes key (128) for folder
        ul_key = random_a32(4)

        # encrypt attribs
        encrypt_attribs = base64_url_encode(encrypt_attr({'n': name}, ul_key))
        encrypted_key = a32_to_base64(encrypt_key(ul_key, self.master_key))

        return self._api_request({
            'a': 'p',
            't': parent_node_id,
            'n': [{
                'h': 'xxxxxxxx',
                't': 1,
                'a': encrypt_attribs,
                'k': encrypted_key
            }],
            'i': self.request_id
        })

    def create_folder(self, name, dest=None):
        """
        Create a folder, including missing parents (like ``mkdir -p``).
        Returns ``{folder_name: node_id}`` for every path component.
        """
        dirs = tuple(self._split_path(name))
        files = self.get_files()
        parent_node_id = self._node_id(dest) or self._root_node_id()

        result = {}
        for directory_name in dirs:
            node_id = self._child_folder(files, parent_node_id,
                                         directory_name)
            if node_id is None:
                created_node = self._mkdir(name=directory_name,
                                           parent_node_id=parent_node_id)
                node_id = created_node['f'][0]['h']
                # keep the local view in sync so nested creates can reuse it
                files[node_id] = {'h': node_id, 'p': parent_node_id, 't': 1,
                                  'a': {'n': directory_name}}
            result[directory_name] = node_id
            parent_node_id = node_id
        return result

    def rename(self, file, new_name):
        file = self._node_data(file)
        # create new attribs
        encrypt_attribs = base64_url_encode(
            encrypt_attr({'n': new_name}, file['k']))
        encrypted_key = a32_to_base64(encrypt_key(file['key'],
                                                  self.master_key))
        # update attributes
        return self._api_request([{
            'a': 'a',
            'attr': encrypt_attribs,
            'key': encrypted_key,
            'n': file['h'],
            'i': self.request_id
        }])

    def move(self, file_id, target):
        """
        Move a file to another parent node
        params:
        a : command
        n : node we're moving
        t : id of target parent node, moving to
        i : request id

        targets
        2 : root
        3 : inbox
        4 : trash

        or...
        target's id
        or...
        target's structure returned by find()
        """
        if isinstance(target, int):
            target_node_id = str(self.get_node_by_type(target)[0])
        else:
            target_node_id = self._node_id(target)
        return self._api_request({
            'a': 'm',
            'n': self._node_id(file_id),
            't': target_node_id,
            'i': self.request_id
        })

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------
    def add_contact(self, email):
        """
        Add another user to your mega contact list
        """
        return self._edit_contact(email, True)

    def remove_contact(self, email):
        """
        Remove a user to your mega contact list
        """
        return self._edit_contact(email, False)

    def _edit_contact(self, email, add):
        """
        Editing contacts
        """
        if add is True:
            command = '1'  # add command
        elif add is False:
            command = '0'  # remove command
        else:
            raise ValidationError('add parameter must be of type bool')

        if not _EMAIL_RE.match(email):
            raise ValidationError('add_contact requires a valid email '
                                  'address')
        return self._api_request({
            'a': 'ur',
            'u': email,
            'l': command,
            'i': self.request_id
        })

    # ------------------------------------------------------------------
    # Public folder links
    # ------------------------------------------------------------------
    def _process_public_node(self, node, folder_key):
        """
        Decrypt a node of a public folder with the link's folder key.

        A node's ``k`` can hold several ``<handle>:<key>`` entries (some
        meant for the owner), so each one is tried until the attributes
        decrypt properly.
        """
        if node.get('t') not in (0, 1) or not node.get('k'):
            return None
        for part in node['k'].split('/'):
            if ':' not in part:
                continue
            try:
                key = decrypt_key(base64_to_a32(part.split(':', 1)[1]),
                                  folder_key)
                if node['t'] == 0:
                    if len(key) < 8:
                        continue
                    k = (key[0] ^ key[4], key[1] ^ key[5],
                         key[2] ^ key[6], key[3] ^ key[7])
                else:
                    k = key
                attrs = decrypt_attr(base64_url_decode(node['a']), k)
            except (ValueError, KeyError, IndexError):
                continue
            if not attrs:
                continue
            if node['t'] == 0:
                node['iv'] = key[4:6] + (0, 0)
                node['meta_mac'] = key[6:8]
            node['key'] = key
            node['k'] = k
            node['a'] = attrs
            return node
        return None

    def get_public_folder_files(self, url):
        """
        Fetch every node of a public folder link.

        Returns ``(root_id, files)`` where ``files`` maps handle -> node
        (same shape as :meth:`get_files`, so ``download()`` style helpers
        work on them) and ``root_id`` is the handle of the folder the link
        points at (a sub folder if the link has one).
        """
        folder_id, key, sub_kind, sub_id = self._parse_folder_url(url)
        folder_key = base64_to_a32(key)
        resp = self._api_request({'a': 'f', 'c': 1, 'r': 1},
                                 params={'n': folder_id})
        if not isinstance(resp, dict) or 'f' not in resp:
            raise ValidationError('Unexpected folder response')
        files = {}
        for node in resp['f']:
            done = self._process_public_node(node, folder_key)
            if done is not None:
                files[node['h']] = done
        # The link id is not the node handle of the folder: the root is
        # the (decrypted) folder whose parent is not part of the listing.
        roots = [h for h, n in files.items()
                 if n['t'] == 1 and n.get('p') not in files]
        if not roots:
            raise ValidationError('Could not read the folder '
                                  '(wrong key or folder removed)')
        root = sub_id if sub_id else roots[0]
        if root not in files:
            raise ValidationError('Sub folder / file not found in link')
        return root, files

    def _public_folder_context(self, url):
        folder_id = self._parse_folder_url(url)[0]
        root, files = self.get_public_folder_files(url)
        return folder_id, root, files

    @staticmethod
    def _public_children(files, parent):
        return sorted(((h, n) for h, n in files.items()
                       if n.get('p') == parent),
                      key=lambda item: item[1]['a'].get('n', '').lower())

    def list_public_folder(self, url, path=None):
        """
        List the direct children of a public folder link as
        ``(handle, node)`` tuples sorted by name. ``path`` is an optional
        sub path inside the shared folder (``'sub/dir'``).
        """
        _, root, files = self._public_folder_context(url)
        current = root
        for part in self._split_path(path or ''):
            current = self._child_folder(files, current, part)
            if current is None:
                raise ValidationError(f'Folder not found: {path}')
        if files[current]['t'] == 0:
            return [(current, files[current])]
        return self._public_children(files, current)

    def download_folder_url(self, url, dest_path=None,
                            progress_callback=None, statusdl_msg=None,
                            dest_filename=None):
        """
        Download a public folder link recursively, keeping the structure.

        Links pointing at a single file inside a folder
        (``.../folder/ID#KEY/file/ID``) download just that file.
        Returns the ``pathlib.Path`` of the created folder (or file).
        ``progress_callback(done, total, name)`` works like in
        :meth:`download`; return ``False`` to cancel.
        """
        callback = self._resolve_progress(progress_callback, statusdl_msg)
        folder_id, root, files = self._public_folder_context(url)
        out_dir = Path(str(dest_path)) if dest_path else Path('.')

        def fetch(node, directory, name=None):
            return self._download_file(
                file_handle=None, file_key=None, file=node,
                dest_path=directory, dest_filename=name,
                progress_callback=callback, folder_id=folder_id)

        top = files[root]
        if top['t'] == 0:
            return fetch(top, out_dir, dest_filename)

        base = out_dir / _safe_filename(dest_filename or top['a']['n'])
        base.mkdir(parents=True, exist_ok=True)

        def walk(handle, directory):
            for child_handle, child in self._public_children(files, handle):
                if child['t'] == 1:
                    sub = directory / _safe_filename(child['a']['n'])
                    sub.mkdir(parents=True, exist_ok=True)
                    walk(child_handle, sub)
                else:
                    fetch(child, directory)

        walk(root, base)
        return base

    # ------------------------------------------------------------------
    # Public links
    # ------------------------------------------------------------------
    def get_public_url_info(self, url):
        """
        Get size and name from a public url, dict returned
        """
        file_handle, file_key = self._parse_url(url).split('!')
        return self.get_public_file_info(file_handle, file_key)

    def import_public_url(self, url, dest_node=None, dest_name=None):
        """
        Import the public url into user account
        """
        file_handle, file_key = self._parse_url(url).split('!')
        return self.import_public_file(file_handle,
                                       file_key,
                                       dest_node=dest_node,
                                       dest_name=dest_name)

    def get_public_file_info(self, file_handle, file_key):
        """
        Get size and name of a public file
        """
        data = self._api_request({'a': 'g', 'p': file_handle, 'ssm': 1})
        if isinstance(data, int):
            raise RequestError(data)

        if 'at' not in data or 's' not in data:
            raise ValueError('Unexpected result', data)

        key = base64_to_a32(file_key)
        k = (key[0] ^ key[4], key[1] ^ key[5], key[2] ^ key[6],
             key[3] ^ key[7])

        size = data['s']
        unencrypted_attrs = decrypt_attr(base64_url_decode(data['at']), k)
        if not unencrypted_attrs:
            return None
        return {'size': size, 'name': unencrypted_attrs['n']}

    def import_public_file(self,
                           file_handle,
                           file_key,
                           dest_node=None,
                           dest_name=None):
        """
        Import the public file into user account
        """
        # Providing dest_node spares an API call to retrieve it.
        dest_node_id = self._node_id(dest_node) or self._root_node_id()

        # Providing dest_name spares an API call to retrieve it.
        if dest_name is None:
            pl_info = self.get_public_file_info(file_handle, file_key)
            if pl_info is None:
                raise ValidationError('Could not read the public file '
                                      'attributes (wrong key?)')
            dest_name = pl_info['name']

        key = base64_to_a32(file_key)
        k = (key[0] ^ key[4], key[1] ^ key[5], key[2] ^ key[6],
             key[3] ^ key[7])

        encrypted_key = a32_to_base64(encrypt_key(key, self.master_key))
        encrypted_name = base64_url_encode(encrypt_attr({'n': dest_name}, k))
        return self._api_request({
            'a': 'p',
            't': dest_node_id,
            'n': [{
                'ph': file_handle,
                't': 0,
                'a': encrypted_name,
                'k': encrypted_key
            }]
        })
