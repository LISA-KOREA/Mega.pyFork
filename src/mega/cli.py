"""Command line interface: ``mega-py --help``."""
import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from . import Mega, MegaError, __version__


def _progress(done, total, name):
    pct = done * 100 / total if total else 100
    print(f'\r{name}: {pct:5.1f}% ({done}/{total} bytes)', end='',
          file=sys.stderr, flush=True)
    if done >= total:
        print(file=sys.stderr)


def build_parser():
    parser = argparse.ArgumentParser(
        prog='mega-py', description='Mega.nz command line client')
    parser.add_argument('--version', action='version',
                        version=f'%(prog)s {__version__}')
    auth = parser.add_argument_group('authentication (default: anonymous)')
    auth.add_argument('--email', default=os.environ.get('MEGA_EMAIL'))
    auth.add_argument('--password', default=os.environ.get('MEGA_PASSWORD'),
                      help='prefer the MEGA_PASSWORD env var (or omit to be '
                           'prompted)')
    auth.add_argument('--session', metavar='FILE',
                      help='session file: resumed if it exists, written '
                           'after a normal login')
    parser.add_argument('--proxy')
    sub = parser.add_subparsers(dest='command', required=True)

    sub.add_parser('info', help='show storage usage')
    ls = sub.add_parser('ls', help='list a folder')
    ls.add_argument('path', nargs='?',
                    help='folder path or a public folder link')
    up = sub.add_parser('upload', help='upload a file, folder or http(s) URL')
    up.add_argument('source')
    up.add_argument('--dest', help='destination folder path in Mega')
    down = sub.add_parser('download',
                          help='download a public link or a path')
    down.add_argument('target')
    down.add_argument('-o', '--output', default='.')
    link = sub.add_parser('link', help='create a public link')
    link.add_argument('path')
    rm = sub.add_parser('rm', help='move to trash (or delete permanently)')
    rm.add_argument('path')
    rm.add_argument('--permanent', action='store_true')
    return parser


def _login(args, mega):
    if args.session and Path(args.session).exists():
        try:
            return mega.login_session(Path(args.session).read_text())
        except MegaError:
            pass  # expired, fall through to a normal login
    if args.email:
        password = args.password or getpass.getpass('Mega password: ')
        m = mega.login(args.email, password)
        if args.session:
            path = Path(args.session)
            path.write_text(json.dumps(m.export_session()))
            path.chmod(0o600)
        return m
    return mega.login()


def _folder(m, path):
    if not path:
        return None
    found = m.find(path)
    if found is None or found[1]['t'] == 0:
        raise MegaError(f'Folder not found: {path}')
    return found


def run(args, mega):
    cmd = args.command
    if cmd == 'download' and args.target.startswith(('http://', 'https://')):
        m = mega.login()
        print(m.download_url(args.target, args.output,
                             progress_callback=_progress))
        return 0
    if cmd == 'ls' and (args.path or '').startswith(('http://', 'https://')):
        m = mega.login()
        for handle, node in m.list_public_folder(args.path):
            kind = 'f' if node['t'] == 0 else 'd'
            print(f"{kind} {node.get('s', 0):>12} {node['a']['n']}")
        return 0
    m = _login(args, mega)
    if cmd == 'info':
        print(json.dumps(m.get_storage_space(mega=True), indent=2))
    elif cmd == 'ls':
        for handle, node in m.list_folder(args.path):
            kind = 'f' if node['t'] == 0 else 'd'
            print(f"{kind} {node.get('s', 0):>12} {node['a']['n']}")
    elif cmd == 'upload':
        dest = _folder(m, args.dest)
        if args.source.startswith(('http://', 'https://')):
            m.upload_url(args.source, dest, progress_callback=_progress)
        elif Path(args.source).is_dir():
            res = m.upload_folder(args.source, dest,
                                  progress_callback=_progress)
            print(f"Uploaded {len(res['files'])} file(s)")
        else:
            m.upload(args.source, dest, progress_callback=_progress)
    elif cmd == 'download':
        found = m.find(args.target)
        if found is None:
            raise MegaError(f'Not found: {args.target}')
        print(m.download(found, args.output, progress_callback=_progress))
    elif cmd == 'link':
        print(m.export(args.path))
    elif cmd == 'rm':
        found = m.find(args.path)
        if found is None:
            raise MegaError(f'Not found: {args.path}')
        (m.destroy if args.permanent else m.delete)(found[0])
    return 0


def main(argv=None, mega_factory=Mega):
    args = build_parser().parse_args(argv)
    options = {'proxy': args.proxy} if args.proxy else {}
    try:
        with mega_factory(options) as mega:
            return run(args, mega)
    except MegaError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
