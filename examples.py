import os
import uuid

from mega import Mega


def progress(done, total, name):
    pct = (done * 100 / total) if total else 100
    print(f'{name}: {pct:.0f}%')


def test():
    """
    Enter your account details to begin
    comment/uncomment lines to test various parts of the API
    see README.md for more information
    """
    unique = str(uuid.uuid4())
    email = os.environ['EMAIL']
    password = os.environ['PASS']

    mega = Mega()
    # mega = Mega({'verbose': True, 'proxy': 'http://host:port'})

    # login
    m = mega.login(email, password)

    print(m.get_user())
    print(m.get_quota())          # MB
    print(m.get_storage_space())  # bytes

    for handle, node in m.get_files().items():
        print(handle, node['a'])

    # upload file
    print(m.upload('examples.py',
                   dest_filename=f'examples_{unique}.py',
                   progress_callback=progress))

    # search for a file in account
    file = m.find(f'examples_{unique}.py')

    if file:
        # get public link
        link = m.get_link(file)
        print(link)

        # download file, by file object or url
        print(m.download(file, '/tmp', progress_callback=progress))
        # m.download_url(link)

        # delete or destroy file, by id or url
        print(m.delete(file[0]))
        # print(m.destroy(file[0]))
        # print(m.delete_url(link))
        # print(m.destroy_url(link))

    # empty trash
    print(m.empty_trash())


if __name__ == '__main__':
    test()
