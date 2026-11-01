"""Archive validation for the reusable, offline release acceptance CLI."""
import io
import tarfile
import zipfile

import pytest

from release_distribution_acceptance import archive, safe_name


@pytest.mark.parametrize('name', ['/etc/passwd', '../escape', 'root/../escape',
                                  'root\\escape', 'C:/escape', 'root//escape',
                                  'root/.env.local', 'root/node_modules/a.js'])
def test_release_rejects_unsafe_member_names(name):
    with pytest.raises(ValueError):
        safe_name(name)


def test_release_rejects_tar_links_without_extracting(tmp_path):
    package = tmp_path / 'linked.tar.gz'
    with tarfile.open(package, 'w:gz') as stream:
        member = tarfile.TarInfo('release/jjkingcode/link.py')
        member.type = tarfile.SYMTYPE
        member.linkname = '/outside'
        stream.addfile(member)
    with pytest.raises(ValueError, match='links/special'):
        archive(package)
    assert not (tmp_path / 'jjkingcode').exists()


def test_release_rejects_unexpected_research_payload(tmp_path):
    package = tmp_path / 'research.tar.gz'
    with tarfile.open(package, 'w:gz') as stream:
        member = tarfile.TarInfo('release/research.py')
        member.size = 4
        stream.addfile(member, io.BytesIO(b'data'))
    with pytest.raises(ValueError, match='unexpected package member'):
        archive(package)


def test_release_verifies_every_record_hash(tmp_path):
    package = tmp_path / 'broken.whl'
    with zipfile.ZipFile(package, 'w') as stream:
        stream.writestr('jjkingcode/__init__.py', b'changed')
        stream.writestr('release.dist-info/RECORD',
            'jjkingcode/__init__.py,sha256=wrong,7\nrelease.dist-info/RECORD,,\n')
    with pytest.raises(ValueError, match='RECORD mismatch'):
        archive(package)


def test_release_rejects_duplicate_tar_members(tmp_path):
    package = tmp_path / 'duplicate.tar.gz'
    with tarfile.open(package, 'w:gz') as stream:
        for _ in range(2):
            member = tarfile.TarInfo('release/jjkingcode/__init__.py')
            member.size = 1
            stream.addfile(member, io.BytesIO(b'x'))
    with pytest.raises(ValueError, match='duplicate member'):
        archive(package)
