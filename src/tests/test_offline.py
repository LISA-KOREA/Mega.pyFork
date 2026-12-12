"""Offline tests: no network and no Mega account needed."""
import copy
import io
import json
import os
from pathlib import Path

import pytest

from mega import Mega, RequestError, TransferCancelled, ValidationError
from mega.crypto import base64_to_a32, decrypt_key, random_a32


class FakeResponse:
    def __init__(self, text='', raw=None):
        self.text = text
        self.raw = raw

    def raise_for_status(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeMegaServer:
    """Just enough of the Mega API to upload a file and download it back."""

    proxies = {}

    def __init__(self):
        self.chunks = {}
        self.node = None

    def _blob(self):
        return b''.join(v for _, v in sorted(self.chunks.items()))

    def post(self, url, params=None, data=None, timeout=None):
        if 'ul.example' in url:
            self.chunks[int(url.rsplit('/', 1)[1])] = bytes(data)
            return FakeResponse('HANDLE123')
        cmd = json.loads(data)[0]
        if cmd['a'] == 'u':
            return FakeResponse(json.dumps([{'p': 'https://ul.example/up'}]))
        if cmd['a'] == 'p':
            self.node = cmd['n'][0]
            return FakeResponse(json.dumps([{'f': [self.node]}]))
        if cmd['a'] == 'g':
            return FakeResponse(json.dumps([{
                'g': 'https://dl.example/x',
                's': len(self._blob()),
                'at': self.node['a'],
            }]))
        raise AssertionError(cmd)

    def get(self, url, stream=None, timeout=None):
        return FakeResponse(raw=io.BytesIO(self._blob()))


@pytest.fixture
def client():
    mega = Mega()
    mega.master_key = tuple(random_a32(4))
    mega.root_id = 'ROOT'
    mega._session = FakeMegaServer()
    return mega


def uploaded_node(mega):
    node = mega._session.node
    key = decrypt_key(base64_to_a32(node['k']), mega.master_key)
    k = (key[0] ^ key[4], key[1] ^ key[5], key[2] ^ key[6], key[3] ^ key[7])
    return ('HANDLE123', {'h': 'HANDLE123', 't': 0, 'k': k, 'key': key,
                          'iv': key[4:6] + (0, 0), 'meta_mac': key[6:8]})


@pytest.mark.parametrize('size', [0, 1, 15, 16, 17, 131072, 131073, 393221,
                                  3000000])
def test_upload_download_roundtrip(client, tmp_path, size):
    src = tmp_path / 'src.bin'
    data = os.urandom(size)
    src.write_bytes(data)
    progress = []

    client.upload(str(src), progress_callback=lambda *a: progress.append(a))
    out = client.download(uploaded_node(client), dest_path=tmp_path / 'out')

    assert progress[-1][0] == size
    assert out.read_bytes() == data
    assert out.name == 'src.bin'
    assert not list((tmp_path / 'out').glob('*.part'))


def test_corrupted_download_fails_mac_and_cleans_up(client, tmp_path):
    src = tmp_path / 'src.bin'
    src.write_bytes(os.urandom(5000))
    client.upload(str(src))
    first = client._session.chunks[0]
    client._session.chunks[0] = bytes([first[0] ^ 1]) + first[1:]
    out_dir = tmp_path / 'out'

    with pytest.raises(ValidationError, match='mac'):
        client.download(uploaded_node(client), dest_path=out_dir)
    assert list(out_dir.iterdir()) == []


def test_progress_callback_can_cancel(client, tmp_path):
    src = tmp_path / 'src.bin'
    src.write_bytes(os.urandom(500000))
    client.upload(str(src))

    with pytest.raises(TransferCancelled):
        client.download(uploaded_node(client), dest_path=tmp_path / 'out',
                        progress_callback=lambda *a: False)
    assert list((tmp_path / 'out').iterdir()) == []


def test_remote_filename_cannot_escape_destination(client, tmp_path):
    src = tmp_path / 'src.bin'
    src.write_bytes(b'hello')
    client.upload(str(src))

    out = client.download(uploaded_node(client), dest_path=tmp_path / 'out',
                          dest_filename='../../evil.txt')
    assert out == tmp_path / 'out' / 'evil.txt'


@pytest.mark.parametrize('url, expected', [
    ('https://mega.nz/#!Ue5VRSIQ!kC2E4a4JwfWWCWYNJovGFHlbz8FN-ISsBAGPzvTjT6k',
     'Ue5VRSIQ!kC2E4a4JwfWWCWYNJovGFHlbz8FN-ISsBAGPzvTjT6k'),
    ('https://mega.nz/file/cH51DYDR#qH7QOfRcM-7N9riZWdSjsRq5VDTLfIhThx1capgVA30',
     'cH51DYDR!qH7QOfRcM-7N9riZWdSjsRq5VDTLfIhThx1capgVA30'),
    ('https://mega.co.nz/#!Ue5VRSIQ!abc',  'Ue5VRSIQ!abc'),
])
def test_parse_url(url, expected):
    assert Mega()._parse_url(url) == expected


@pytest.mark.parametrize('url', ['https://mega.nz/folder/abcdefgh#key',
                                 'https://mega.nz/#F!abcdefgh!key',
                                 'not a url'])
def test_parse_url_rejects_unsupported(url):
    with pytest.raises(ValidationError):
        Mega()._parse_url(url)


def test_link_styles():
    assert Mega()._file_url('H', 'K') == 'https://mega.nz/file/H#K'
    assert Mega()._folder_url('H', 'K') == 'https://mega.nz/folder/H#K'
    legacy = Mega({'legacy_links': True})
    assert legacy._file_url('H', 'K') == 'https://mega.nz/#!H!K'
    assert legacy._folder_url('H', 'K') == 'https://mega.nz/#F!H!K'


@pytest.fixture
def tree_client():
    mega = Mega()
    mega.root_id, mega.trashbin_id, mega._trash_folder_node_id = 'R', 'T', 'T'
    tree = {
        'R': {'h': 'R', 't': 2, 'a': {'n': 'Cloud Drive'}, 'p': ''},
        'T': {'h': 'T', 't': 4, 'a': {'n': 'Rubbish Bin'}, 'p': ''},
        'A': {'h': 'A', 't': 1, 'a': {'n': 'docs'}, 'p': 'R'},
        'B': {'h': 'B', 't': 0, 'a': {'n': 'a.txt'}, 'p': 'A'},
        'C': {'h': 'C', 't': 1, 'a': {'n': 'old'}, 'p': 'T'},
        'D': {'h': 'D', 't': 0, 'a': {'n': 'gone.txt'}, 'p': 'C'},
    }
    mega.get_files = lambda: tree
    return mega


def test_find(tree_client):
    assert tree_client.find('docs/a.txt')[0] == 'B'
    assert tree_client.find('a.txt')[0] == 'B'
    assert tree_client.find(handle='B')[0] == 'B'
    assert tree_client.find('nope') is None
    assert tree_client.find('docs/missing') is None


def test_find_exclude_deleted_covers_nested_trash(tree_client):
    assert tree_client.find('gone.txt')[0] == 'D'
    assert tree_client.find('gone.txt', exclude_deleted=True) is None


def test_create_folder_reuses_existing_and_nests(tree_client):
    created = []

    def fake_mkdir(name, parent_node_id):
        created.append((name, parent_node_id))
        return {'f': [{'h': f'N{len(created)}'}]}

    tree_client._mkdir = fake_mkdir

    result = tree_client.create_folder('docs/x/y')

    assert result == {'docs': 'A', 'x': 'N1', 'y': 'N2'}
    assert created == [('x', 'A'), ('y', 'N1')]


class ScriptedSession:
    proxies = {}

    def __init__(self, *bodies):
        self.bodies = list(bodies)
        self.calls = 0

    def post(self, *args, **kwargs):
        self.calls += 1
        return FakeResponse(json.dumps(self.bodies.pop(0)))


def test_api_request_retries_eagain_then_succeeds(monkeypatch):
    monkeypatch.setattr('mega.mega.time.sleep', lambda s: None)
    mega = Mega()
    mega._session = ScriptedSession([-3], [-3], [{'ok': 1}])

    assert mega._api_request({'a': 'ug'}) == {'ok': 1}
    assert mega._session.calls == 3


def test_api_request_gives_up_after_max_retries(monkeypatch):
    monkeypatch.setattr('mega.mega.time.sleep', lambda s: None)
    mega = Mega({'max_retries': 1})
    mega._session = ScriptedSession([-3], [-3])

    with pytest.raises(RequestError) as exc:
        mega._api_request({'a': 'ug'})
    assert exc.value.code == -3
    assert mega._session.calls == 2


def test_api_request_raises_on_error_code():
    mega = Mega()
    mega._session = ScriptedSession([-9])

    with pytest.raises(RequestError) as exc:
        mega._api_request({'a': 'ug'})
    assert exc.value.code == -9


def test_edit_contact_validates_email():
    with pytest.raises(ValidationError):
        Mega().add_contact('not-an-email')


def test_session_roundtrip(monkeypatch):
    mega = Mega()
    mega.sid, mega.master_key = 'SID', (1, 2, 3, 4)
    session = mega.export_session()

    other = Mega()
    monkeypatch.setattr(other, 'get_files', dict)
    other.login_session(json.dumps(session))
    assert (other.sid, other.master_key) == ('SID', (1, 2, 3, 4))


def test_export_session_requires_login():
    with pytest.raises(ValidationError):
        Mega().export_session()


def test_list_folder(tree_client):
    assert [h for h, _ in tree_client.list_folder()] == ['A']
    assert [h for h, _ in tree_client.list_folder('docs')] == ['B']
    with pytest.raises(ValidationError):
        tree_client.list_folder('docs/a.txt')


def test_upload_folder_recurses(tree_client, tmp_path, monkeypatch):
    (tmp_path / 'p' / 'sub').mkdir(parents=True)
    (tmp_path / 'p' / 'a.txt').write_text('a')
    (tmp_path / 'p' / 'sub' / 'b.txt').write_text('b')
    uploads = []
    monkeypatch.setattr(tree_client, 'create_folder',
                        lambda name, dest=None: {name: f'{dest}/{name}'})
    monkeypatch.setattr(tree_client, 'upload',
                        lambda f, dest=None, progress_callback=None:
                        uploads.append((os.path.basename(f), dest)) or 0)

    res = tree_client.upload_folder(tmp_path / 'p')

    assert res['folder'] == 'None/p'
    assert sorted(uploads) == [('a.txt', 'None/p'), ('b.txt', 'None/p/sub')]


def test_upload_url_rejects_non_http():
    with pytest.raises(ValidationError):
        Mega().upload_url('file:///etc/passwd')


def test_upload_url_streams_and_names_file(tmp_path, monkeypatch):
    class Resp(FakeResponse):
        headers = {'Content-Disposition': 'attachment; filename="../x y.zip"'}

        def iter_content(self, n):
            yield b'abc'
            yield b'def'

    mega = Mega()
    mega._session = type('S', (), {'get': lambda self, *a, **k: Resp()})()
    seen = {}

    def fake_upload(path, dest=None, dest_filename=None,
                    progress_callback=None):
        seen['data'] = open(path, 'rb').read()
        seen['name'] = dest_filename
        seen['path'] = path
        return 0

    monkeypatch.setattr(mega, 'upload', fake_upload)
    mega.upload_url('https://example.com/dl?id=1')

    assert seen['data'] == b'abcdef' and seen['name'] == 'x y.zip'
    assert not os.path.exists(seen['path'])

    with pytest.raises(ValidationError, match='max_size'):
        mega.upload_url('https://example.com/a', max_size=4)


def test_cli_ls_and_errors(tree_client, capsys):
    from mega.cli import main

    class Factory:
        def __call__(self, options):
            return self

        def __enter__(self):
            return tree_client

        def __exit__(self, *a):
            return False

    tree_client.login = lambda *a: tree_client
    assert main(['ls', 'docs'], mega_factory=Factory()) == 0
    assert 'a.txt' in capsys.readouterr().out
    assert main(['rm', 'missing'], mega_factory=Factory()) == 1


# ---------------------------------------------------------------------------
# Public folder links
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('url, expected', [
    ('https://mega.nz/folder/abcdefgh#KEY-1',
     ('abcdefgh', 'KEY-1', None, None)),
    ('https://mega.nz/folder/abcdefgh#KEY-1/folder/subfold1',
     ('abcdefgh', 'KEY-1', 'folder', 'subfold1')),
    ('https://mega.nz/folder/abcdefgh#KEY-1/file/fileid01',
     ('abcdefgh', 'KEY-1', 'file', 'fileid01')),
    ('https://mega.nz/#F!abcdefgh!KEY-1', ('abcdefgh', 'KEY-1', None, None)),
    ('https://mega.nz/#F!abcdefgh!KEY-1!subfold1',
     ('abcdefgh', 'KEY-1', 'folder', 'subfold1')),
])
def test_parse_folder_url(url, expected):
    assert Mega()._parse_folder_url(url) == expected


def test_parse_folder_url_rejects_garbage():
    with pytest.raises(ValidationError):
        Mega()._parse_folder_url('https://mega.nz/file/abcdefgh#key')


def _fake_folder():
    """Build an encrypted public folder the way Mega serves it."""
    from mega.crypto import (a32_to_base64, base64_url_encode, encrypt_attr,
                             encrypt_key)
    folder_key = (1, 2, 3, 4)
    file_key = (5, 6, 7, 8, 9, 10, 11, 12)

    def enc_node(handle, parent, kind, name, key, owner):
        if kind == 0:
            k = (key[0] ^ key[4], key[1] ^ key[5], key[2] ^ key[6],
                 key[3] ^ key[7])
        else:
            k = key
        # like the real API: an entry for the owner (not decryptable with
        # the link key) followed by the node's own entry
        return {'h': handle, 'p': parent, 't': kind, 'u': 'U',
                'a': base64_url_encode(encrypt_attr({'n': name}, k)),
                'k': ('OWNERHND:' + a32_to_base64(encrypt_key(key, (9, 9, 9, 9)))
                      + f'/{handle}:'
                      + a32_to_base64(encrypt_key(key, folder_key)))}

    nodes = [
        enc_node('ROOTROOT', 'X', 1, 'shared', folder_key, 'ROOTROOT'),
        enc_node('SUBSUB01', 'ROOTROOT', 1, 'sub', (4, 3, 2, 1), 'ROOTROOT'),
        enc_node('FILE0001', 'ROOTROOT', 0, 'a.txt', file_key, 'ROOTROOT'),
        enc_node('FILE0002', 'SUBSUB01', 0, 'b.txt', file_key, 'ROOTROOT'),
    ]
    return a32_to_base64(folder_key), nodes


def test_list_public_folder(monkeypatch):
    key, nodes = _fake_folder()
    mega = Mega()
    calls = []

    def fake_api(data, params=None):
        calls.append((data, params))
        return {'f': copy.deepcopy(nodes)}

    monkeypatch.setattr(mega, '_api_request', fake_api)
    url = f'https://mega.nz/folder/LINKLINK#{key}'
    assert [n['a']['n'] for _, n in mega.list_public_folder(url)] == [
        'a.txt', 'sub']
    assert [h for h, _ in mega.list_public_folder(url, 'sub')] == ['FILE0002']
    assert calls[0][1] == {'n': 'LINKLINK'}


def test_list_public_folder_wrong_key(monkeypatch):
    _, nodes = _fake_folder()
    mega = Mega()
    monkeypatch.setattr(mega, '_api_request', lambda d, params=None:
                        {'f': copy.deepcopy(nodes)})
    with pytest.raises(ValidationError):
        mega.list_public_folder('https://mega.nz/folder/LINKLINK#'
                                'AAAAAAAAAAAAAAAAAAAAAA')


def test_download_folder_url_recurses(monkeypatch, tmp_path):
    key, nodes = _fake_folder()
    mega = Mega()
    monkeypatch.setattr(mega, '_api_request', lambda d, params=None:
                        {'f': copy.deepcopy(nodes)})
    got = []

    def fake_download(**kw):
        got.append((kw['file']['h'], Path(kw['dest_path']).relative_to(
            tmp_path).as_posix(), kw['folder_id']))

    monkeypatch.setattr(mega, '_download_file', fake_download)
    out = mega.download_url(f'https://mega.nz/folder/LINKLINK#{key}',
                            tmp_path)
    assert out == tmp_path / 'shared'
    assert sorted(got) == [('FILE0001', 'shared', 'LINKLINK'),
                           ('FILE0002', 'shared/sub', 'LINKLINK')]


def test_download_single_file_from_folder(monkeypatch, tmp_path):
    key, nodes = _fake_folder()
    mega = Mega()
    monkeypatch.setattr(mega, '_api_request', lambda d, params=None:
                        {'f': copy.deepcopy(nodes)})
    seen = []
    monkeypatch.setattr(mega, '_download_file',
                        lambda **kw: seen.append(kw['file']['h']) or 'p')
    mega.download_url(f'https://mega.nz/folder/LINKLINK#{key}/file/FILE0002',
                      tmp_path)
    assert seen == ['FILE0002']
