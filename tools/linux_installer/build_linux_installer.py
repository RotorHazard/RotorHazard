'''Builds the self-contained Linux installer for the RotorHazard server (for 64-bit Intel/AMD PCs).

Usage: python build_linux_installer.py --build-dir DIR [--repo DIR] [GITREF]

The files of a git commit or tag are combined with a private Python and all needed Python libraries into one
self-extracting '.run' file: a shell script ('setup_header.sh') followed by a compressed archive.
The file is named in the same way as the Windows installer. Builds to be released should be made on Linux with
the same Python version as the one included, as some libraries are only needed on certain systems.
'''

import datetime
import hashlib
import io
import json
import os
import platform
import re
import subprocess
import sys
import tarfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
WIN_INSTALLER_DIR = os.path.join(SCRIPT_DIR, os.pardir, 'win_installer')
sys.path.insert(0, WIN_INSTALLER_DIR)
import build_installer as common  # noqa: E402  pylint: disable=wrong-import-position,import-error
from build_installer import BuildError, info  # noqa: E402  pylint: disable=wrong-import-position,import-error

HEADER_FILE = os.path.join(SCRIPT_DIR, 'setup_header.sh')
SCRIPT_FILES = (  # (source file, path in the installed program)
    (os.path.join(WIN_INSTALLER_DIR, 'setup_env.py'), 'runtime/setup_env.py'),
    (os.path.join(SCRIPT_DIR, 'linux_setup.py'), 'runtime/linux_setup.py'),
    (os.path.join(SCRIPT_DIR, 'start-server.sh'), 'start-server.sh'),
    (os.path.join(SCRIPT_DIR, 'server-manager.sh'), 'server-manager.sh'),
)

ARCH = 'x86_64'
GLIBC_VERSION = (2, 28)  # oldest C library supported; the Python libraries are chosen to match
PLATFORM_TAGS = tuple('{}_{}'.format(tag, ARCH) for tag in ('manylinux_2_28', 'manylinux_2_17', 'manylinux2014'))
PYTHON_VERSION = '3.13.18'
PYTHON_RELEASE = '20261215'
PYTHON_URL = ('https://github.com/astral-sh/python-build-standalone/releases/download/{1}/'
              'cpython-{0}%2B{1}-{2}-unknown-linux-gnu-install_only_stripped.tar.gz').format(
                  PYTHON_VERSION, PYTHON_RELEASE, ARCH)
PYTHON_SHA256 = 'ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7'

SOURCE_ONLY_LIBS = ('esptool',)  # libraries offered only as source; these need to be ones without compiled code


class LinuxRepo(common.Repo):
    '''Repository with files read as stored, without conversion to Windows line endings.'''
    def git(self, *args, err_text=None):
        return super().git('-c', 'core.autocrlf=false', *args, err_text=err_text)


class PayloadWriter:
    '''Writes the archive of files to be installed.'''
    def __init__(self, tar, file_time):
        self.tar = tar
        self.file_time = file_time

    def add_member(self, member, name, file_obj=None):
        member.name = name
        member.uid = member.gid = 0
        member.uname = member.gname = ''
        member.mtime = self.file_time
        member.mode = 0o755 if member.mode & 0o100 else 0o644
        member.pax_headers = {}
        self.tar.addfile(member, file_obj)

    def add_data(self, name, data, executable=False):
        member = tarfile.TarInfo(name)
        member.size = len(data)
        member.mode = 0o755 if executable else 0o644
        self.add_member(member, name, io.BytesIO(data))

    def add_repo_files(self, repo):
        items = [item for item in common.REPO_PATHS if repo.has_file(item)]
        count = 0
        with tarfile.open(fileobj=io.BytesIO(repo.git('archive', '--format=tar', repo.commit, *items))) as src:
            for member in src:
                if member.isfile() and repo.is_included(member.name):
                    self.add_member(member, member.name, src.extractfile(member))
                    count += 1
        return count

    def add_python(self, archive_path):
        '''Adds the files of the Python archive, which are all in its 'python' directory.'''
        found = False
        with tarfile.open(archive_path) as src:
            for member in src:
                if not member.name.startswith('python/') or member.isdir():
                    continue
                if member.islnk():
                    member.linkname = 'runtime/' + member.linkname
                found = found or member.name == 'python/bin/python3'
                self.add_member(member, 'runtime/' + member.name, src.extractfile(member) if member.isreg() else None)
        if not found:
            raise BuildError('bin/python3 not found in ' + archive_path)


def read_script(path):
    '''Contents of a text file with Linux line endings.'''
    with open(path, 'rb') as f:
        return f.read().replace(b'\r\n', b'\n')


def get_packages(reqs, build_dir):
    '''Downloads the Python libraries as wheel files for Linux; returns their directory.'''
    packages_dir = os.path.join(build_dir, 'stage', 'packages')
    os.makedirs(packages_dir)
    reqs_path = os.path.join(packages_dir, 'requirements.txt')
    with open(reqs_path, 'w', newline='\n') as f:
        f.write('\n'.join(reqs) + '\n')
    env = dict(os.environ, PIP_CACHE_DIR=os.path.join(build_dir, 'pip_cache'), PIP_DISABLE_PIP_VERSION_CHECK='1',
               TEMP=os.path.join(build_dir, 'tmp'), TMP=os.path.join(build_dir, 'tmp'),
               TMPDIR=os.path.join(build_dir, 'tmp'))
    pip_cmd = [sys.executable, '-m', 'pip']
    for req in reqs:
        if re.split(r'[^\w.-]', req)[0].lower() in SOURCE_ONLY_LIBS:
            common.run_cmd(pip_cmd + ['wheel', '--quiet', '--no-deps', '--wheel-dir', packages_dir, req], env=env)
    platform_args = [arg for tag in PLATFORM_TAGS for arg in ('--platform', tag)]
    common.run_cmd(pip_cmd + ['download', '--quiet', '--only-binary', ':all:', *platform_args,
                              '--implementation', 'cp', '--python-version', PYTHON_VERSION, '--find-links', packages_dir,
                              '--dest', packages_dir, '-r', reqs_path], env=env)
    for name in os.listdir(packages_dir):
        if name.endswith('.whl') and not name.endswith('-any.whl') and ARCH not in name:
            raise BuildError('Library is not for {}: {}'.format(ARCH, name))
    return packages_dir


def write_payload(repo, version, min_python, reqs, build_dir, payload_path):
    info('Getting Python...')
    python_archive = common.fetch('Python ' + PYTHON_VERSION, PYTHON_URL, 'sha256', PYTHON_SHA256,
                                  os.path.join(build_dir, 'downloads'))
    info('Getting Python libraries...')
    packages_dir = get_packages(reqs, build_dir)
    wheels = sorted(name for name in os.listdir(packages_dir) if name.endswith('.whl'))
    info('  {} libraries'.format(len(wheels)))
    info('Packing files...')
    with tarfile.open(payload_path, 'w:gz', compresslevel=9, format=tarfile.GNU_FORMAT) as tar:
        writer = PayloadWriter(tar, int(repo.commit_time().timestamp()))
        info('  {} RotorHazard files'.format(writer.add_repo_files(repo)))
        writer.add_python(python_archive)
        for name in wheels + ['requirements.txt']:
            with open(os.path.join(packages_dir, name), 'rb') as f:
                writer.add_data('runtime/packages/' + name, f.read())
        for src_path, name in SCRIPT_FILES:
            writer.add_data(name, read_script(src_path), name.endswith('.sh'))
        writer.add_data('runtime/build_info.json', json.dumps({
            'version': version,
            'commit': repo.commit,
            'python': PYTHON_VERSION,
            'min_python': min_python,
            'packages': wheels,
            'built': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC'),
        }, indent=2).encode())


def write_installer(payload_path, version, setup_path):
    '''Joins the shell script and the archive, and writes the checksum file.'''
    header = read_script(HEADER_FILE).decode('utf-8')
    for key, val in (('VERSION', version), ('ARCH', ARCH), ('GLIBC_MAJOR', GLIBC_VERSION[0]), ('GLIBC_MINOR', GLIBC_VERSION[1]),
                     ('PAYLOAD_SHA256', common.file_hash(payload_path, 'sha256')),
                     ('PAYLOAD_LINE', header.count('\n') + 1)):
        header = header.replace('@{}@'.format(key), str(val))
    file_hash = hashlib.sha256()
    with open(payload_path, 'rb') as src, open(setup_path, 'wb') as dest:
        block = header.encode('utf-8')
        while block:
            dest.write(block)
            file_hash.update(block)
            block = src.read(1024 * 1024)
    os.chmod(setup_path, 0o755)
    with open(setup_path + '.sha256', 'w', newline='\n') as f:
        f.write('{}  {}\n'.format(file_hash.hexdigest(), os.path.basename(setup_path)))


def parse_args():
    parser = common.ArgParser(description='Build the Linux installer for the RotorHazard server.')
    parser.add_argument('--build-dir', metavar='DIR', required=True,
                        help='directory for downloads, working files and the finished installer')
    parser.add_argument('git_ref', metavar='GITREF', nargs='?',
                        help='git tag, branch or commit to build (default: the checked-out commit)')
    parser.add_argument('--repo', metavar='DIR', default=os.path.join(SCRIPT_DIR, os.pardir, os.pardir),
                        help='RotorHazard git repository (default: the one this script is in)')
    args = parser.parse_args()
    if not args.build_dir.strip():
        parser.error('argument --build-dir: directory name is blank')
    return args


def main():
    args = parse_args()
    build_dir = os.path.abspath(args.build_dir)
    try:
        repo = LinuxRepo(args.repo, args.git_ref or 'HEAD')
        version = common.read_release_version(repo)
        min_python = common.min_python_version(repo)
        reqs = common.read_requirements(repo)
        info('RotorHazard {} from {} ({})'.format(version, repo.ref, repo.commit[:8]))
        if platform.system() != 'Linux' or platform.python_version_tuple()[:2] != tuple(PYTHON_VERSION.split('.')[:2]):
            info('Note: only for testing, as this is not Linux with Python ' + PYTHON_VERSION.rsplit('.', 1)[0])
        common.prepare_build_dir(build_dir)
        payload_path = os.path.join(build_dir, 'tmp', 'payload.tar.gz')
        write_payload(repo, version, min_python, reqs, build_dir, payload_path)
        setup_path = os.path.join(build_dir, 'output', '{}-linux-{}.run'.format(common.output_base_name(repo, version), ARCH))
        write_installer(payload_path, version, setup_path)
        os.remove(payload_path)
        info('Done: {} ({:.1f} MB)'.format(setup_path, os.path.getsize(setup_path) / 1e6))
        return 0
    except (BuildError, subprocess.SubprocessError) as ex:
        info('ERROR: {}'.format(ex))
        return 1


if __name__ == '__main__':
    sys.exit(main())
