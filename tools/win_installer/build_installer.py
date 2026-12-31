'''Builds the self-contained Windows installer for the RotorHazard server.

Usage: python build_installer.py --build-dir DIR [--repo DIR] [--iscc FILE] [--stage-only] [GITREF]
       python build_installer.py --test [--build-dir DIR] [other arguments as above]

The files of a git commit or tag are combined with a private Python and all needed Python libraries, and
compiled into one setup program with Inno Setup (https://jrsoftware.org/isinfo.php).
The setup program is named after the git tag if the commit has one, or else after the branch and the time
of the commit (UTC).
Use '--test' to check everything that can be checked and show what would be done, without changing anything.
'''

import argparse
import base64
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ISS_FILE_NAME = 'rotorhazard.iss'
LOGO_FILE_NAME = 'logo.png'  # shown by the installer; made from 'RotorHazard Logo.svg'
RUNTIME_FILES = ('setup_env.py', 'server_task.py')  # copied into 'runtime' of the installed program
ICON_FILES = tuple('icons/{}.ico'.format(name) for name in  # shortcut icons; copied into 'runtime/icons'
                   ('status', 'start', 'stop', 'register', 'unregister', 'uninstall'))
PROGRAM_FILES = ('start_server.bat',)       # copied into the top directory of the installed program

PYTHON_VERSION = '3.13.17'
PYTHON_URL = 'https://api.nuget.org/v3-flatcontainer/python/{0}/python.{0}.nupkg'.format(PYTHON_VERSION)
PYTHON_SHA512 = base64.b64decode(
    'DmZ5KLtPGVc8bNiPZRM7LgeyQ6XHFvM1tWqma7nsb4IyglbSLDop4joCdqxcam14YhH+q1JIkK0eVmKRlsaynA==').hex()

DOWNLOADS = (  # (description, URL, hash type, hash)
    ('Python ' + PYTHON_VERSION, PYTHON_URL, 'sha512', PYTHON_SHA512),
)

REPO_PATHS = ('src', 'doc', 'firmware', 'tools', 'LICENSE', 'README.md')  # repository items to install
REPO_EXCLUDES = ('src/tests/', 'tools/rhPortableFiles/')
SERVER_FILE = 'src/server/server.py'
REQS_FILE = 'src/server/reqsNonPi.txt'
ESP32_FILE = 'src/server/util/esp32flasher.py'

BUILD_MARKER_NAME = '.rh_installer_build'   # marks a build directory as created by this script
ISCC_DIRS = ('Inno Setup 6', 'Inno Setup 7')


class BuildError(Exception):
    pass


def info(text):
    print(text, flush=True)


def run_cmd(cmd, **kwargs):
    '''Runs a command, raising BuildError if it fails.'''
    try:
        subprocess.run(cmd, check=True, **kwargs)
    except (OSError, subprocess.CalledProcessError) as ex:
        raise BuildError('Command failed: {}\n  {}'.format(' '.join(cmd), ex)) from ex


#
# Repository
#

class Repo:
    '''Read access to one commit of the RotorHazard repository.'''
    def __init__(self, repo_dir, ref):
        self.dir = os.path.abspath(repo_dir)
        self.ref = ref
        self.commit = self.git('rev-parse', '--verify', '--quiet', ref + '^{commit}',
                               err_text='Git commit, tag or branch not found: ' + ref).decode().strip()

    def tag_name(self, version):
        '''Name of a tag for this exact commit, or None; the one for the release version is used if there are several.'''
        tags = self.git('tag', '--points-at', self.commit).decode('utf-8').split()
        for name in ('v' + version, version, self.ref):
            if name in tags:
                return name
        return tags[0] if tags else None

    def branch_name(self):
        '''Name of the branch being built, or the short commit ID if it was not given by branch.'''
        full_name = self.git('rev-parse', '--symbolic-full-name', self.ref).decode('utf-8').strip()
        for prefix in ('refs/heads/', 'refs/remotes/'):
            if full_name.startswith(prefix):
                return full_name[len(prefix):]
        return self.commit[:8]

    def commit_time(self):
        '''Time of the commit, in UTC.'''
        secs = int(self.git('show', '--no-patch', '--format=%ct', self.commit).decode())
        return datetime.datetime.fromtimestamp(secs, datetime.timezone.utc)

    def git(self, *args, err_text=None):
        try:
            return subprocess.run(['git', '-C', self.dir, *args], check=True, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE).stdout
        except FileNotFoundError as ex:
            raise BuildError('Git not found; it is needed to read the RotorHazard files') from ex
        except subprocess.CalledProcessError as ex:
            raise BuildError(err_text or 'Git command failed: {}'.format(ex.stderr.decode(errors='replace'))) from ex

    def read_text(self, path):
        return self.git('show', self.commit + ':' + path, err_text='File not found in repository: ' + path).decode('utf-8')

    def has_file(self, path):
        return bool(self.git('ls-tree', '--name-only', self.commit, path).strip())

    def list_files(self):
        '''(path, size) of each file to install.'''
        files = []
        for line in self.git('-c', 'core.quotepath=off', 'ls-tree', '-r', '-l', self.commit).decode('utf-8').splitlines():
            meta, path = line.split('\t', 1)
            if self.is_included(path):
                files.append((path, int(meta.split()[3])))
        return files

    @staticmethod
    def is_included(path):
        return any(path == item or path.startswith(item + '/') for item in REPO_PATHS) \
            and not path.startswith(REPO_EXCLUDES)

    def changed_files(self):
        '''Tracked files with uncommitted changes, if the commit is the one checked out.'''
        if self.git('rev-parse', 'HEAD').decode().strip() != self.commit:
            return []
        return self.git('diff', '--name-only', 'HEAD').decode('utf-8').splitlines()

    def extract(self, dest_dir):
        items = [item for item in REPO_PATHS if self.has_file(item)]
        tar_data = self.git('archive', '--format=tar', self.commit, *items)
        with tarfile.open(fileobj=io.BytesIO(tar_data)) as tar:
            members = [m for m in tar.getmembers() if m.isfile() and self.is_included(m.name)]
            if hasattr(tarfile, 'data_filter'):
                tar.extractall(dest_dir, members=members, filter='data')
            else:
                tar.extractall(dest_dir, members=members)
        return len(members)


def read_release_version(repo):
    match = re.search(r'^RELEASE_VERSION\s*=\s*["\']([^"\']+)["\']', repo.read_text(SERVER_FILE), re.MULTILINE)
    if not match:
        raise BuildError('RELEASE_VERSION not found in ' + SERVER_FILE)
    if not re.fullmatch(r'[0-9A-Za-z.+-]+', match.group(1)):
        raise BuildError('RELEASE_VERSION has characters not usable in a file name: ' + match.group(1))
    return match.group(1)


def min_python_version(repo):
    '''Oldest Python version the server can use, such as '3.10'.'''
    nums = [re.search(r'^MIN_PYTHON_{}_VERSION\s*=\s*(\d+)'.format(name), repo.read_text(SERVER_FILE), re.MULTILINE)
            for name in ('MAJOR', 'MINOR')]
    if not all(nums):
        raise BuildError('Minimum Python version not found in ' + SERVER_FILE)
    return '.'.join(match.group(1) for match in nums)


def file_version(release_version):
    '''Four-part numeric version for the setup program's file properties, such as '4.6.0.0'.'''
    match = re.match(r'(\d+)\.(\d+)(?:\.(\d+))?', release_version)
    if not match:
        raise BuildError('RELEASE_VERSION does not start with a numeric version: ' + release_version)
    return '{}.{}.{}.0'.format(match.group(1), match.group(2), match.group(3) or 0)


def read_requirements(repo):
    '''Requirement lines for the Python libraries, including 'esptool' at the version the server asks for.'''
    reqs = [line.split('#')[0].strip() for line in repo.read_text(REQS_FILE).splitlines()]
    reqs = [line for line in reqs if line]
    if repo.has_file(ESP32_FILE):
        match = re.search(r'^ESPTOOL_MIN_VERSION\s*=\s*["\']([\d.]+)["\']', repo.read_text(ESP32_FILE), re.MULTILINE)
        if match:
            reqs.append('esptool>=' + match.group(1))
    return reqs


#
# Downloads
#

def file_hash(path, hash_type):
    hash_obj = hashlib.new(hash_type)
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            hash_obj.update(block)
    return hash_obj.hexdigest()


def download_path(downloads_dir, url):
    return os.path.join(downloads_dir, url.rsplit('/', 1)[-1])


def open_url(url, method='GET'):
    request = urllib.request.Request(url, method=method, headers={'User-Agent': 'installer-builder'})
    return urllib.request.urlopen(request, timeout=30)


def fetch(desc, url, hash_type, hash_val, downloads_dir):
    '''Path of a verified download, using the kept copy if there is one.'''
    path = download_path(downloads_dir, url)
    if os.path.exists(path):
        if file_hash(path, hash_type) == hash_val:
            info('  {}: using kept download'.format(desc))
            return path
        info('  {}: kept download does not match its checksum; downloading again'.format(desc))
    temp_path = path + '.part'
    try:
        with open_url(url) as response, open(temp_path, 'wb') as f:
            size = int(response.headers.get('Content-Length') or 0)
            info('  {}: downloading {:.1f} MB'.format(desc, size / 1e6))
            shutil.copyfileobj(response, f, 1024 * 1024)
    except (urllib.error.URLError, OSError) as ex:
        raise BuildError('Unable to download {}: {}'.format(url, ex)) from ex
    if file_hash(temp_path, hash_type) != hash_val:
        os.remove(temp_path)
        raise BuildError('Downloaded file does not match its expected checksum: ' + url)
    os.replace(temp_path, path)
    return path


#
# Staging
#

def prepare_build_dir(build_dir):
    '''Creates or reuses the build directory, refusing one with unrelated files in it.'''
    marker = os.path.join(build_dir, BUILD_MARKER_NAME)
    if os.path.isdir(build_dir) and os.listdir(build_dir) and not os.path.exists(marker):
        raise BuildError('Build directory is not empty and was not created by this script: ' + build_dir)
    os.makedirs(build_dir, exist_ok=True)
    with open(marker, 'w') as f:
        f.write('Created by build_installer.py; contents may be deleted\n')
    with open(os.path.join(build_dir, '.gitignore'), 'w') as f:
        f.write('*\n')
    stage_dir = os.path.join(build_dir, 'stage')
    if os.path.exists(stage_dir):
        shutil.rmtree(stage_dir)
    for name in ('downloads', 'tmp', 'output', 'stage'):
        os.makedirs(os.path.join(build_dir, name), exist_ok=True)
    return stage_dir


def stage_python(nupkg_path, dest_dir):
    '''Unpacks the 'tools' directory of the Python NuGet package.'''
    prefix = 'tools/'
    with zipfile.ZipFile(nupkg_path) as z:
        for item in z.infolist():
            if item.filename.startswith(prefix) and not item.is_dir():
                path = os.path.join(dest_dir, *item.filename[len(prefix):].split('/'))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with z.open(item) as src, open(path, 'wb') as dest:
                    shutil.copyfileobj(src, dest)
    python_exe = os.path.join(dest_dir, 'python.exe')
    if not os.path.exists(python_exe):
        raise BuildError('python.exe not found in ' + nupkg_path)
    return python_exe


def stage_packages(python_exe, reqs, dest_dir, build_dir):
    '''Downloads the Python libraries as wheel files, building those only offered as source.'''
    os.makedirs(dest_dir)
    reqs_path = os.path.join(dest_dir, 'requirements.txt')
    with open(reqs_path, 'w') as f:
        f.write('\n'.join(reqs) + '\n')
    env = dict(os.environ, PIP_CACHE_DIR=os.path.join(build_dir, 'pip_cache'), PIP_DISABLE_PIP_VERSION_CHECK='1',
               TEMP=os.path.join(build_dir, 'tmp'), TMP=os.path.join(build_dir, 'tmp'), PYTHONDONTWRITEBYTECODE='1')
    run_cmd([python_exe, '-I', '-m', 'pip', 'wheel', '--quiet', '--prefer-binary', '--wheel-dir', dest_dir,
             '-r', reqs_path], env=env)
    return sorted(name for name in os.listdir(dest_dir) if name.endswith('.whl'))


def dir_size(path):
    return sum(os.path.getsize(os.path.join(root, name)) for root, _dirs, files in os.walk(path) for name in files)


def build_stage(repo, version, reqs, build_dir):
    '''Assembles the program files to be installed; returns their directory.'''
    stage_dir = prepare_build_dir(build_dir)
    downloads_dir = os.path.join(build_dir, 'downloads')
    runtime_dir = os.path.join(stage_dir, 'runtime')
    info('Getting Python...')
    python_zip = fetch(*DOWNLOADS[0], downloads_dir)
    info('Copying RotorHazard files...')
    info('  {} files'.format(repo.extract(stage_dir)))
    info('Unpacking Python...')
    python_exe = stage_python(python_zip, os.path.join(runtime_dir, 'python'))
    info('Getting Python libraries...')
    wheels = stage_packages(python_exe, reqs, os.path.join(runtime_dir, 'packages'), build_dir)
    info('  {} libraries'.format(len(wheels)))
    for name in RUNTIME_FILES:
        shutil.copy2(os.path.join(SCRIPT_DIR, name), runtime_dir)
    os.makedirs(os.path.join(runtime_dir, 'icons'))
    for name in ICON_FILES:
        shutil.copy2(os.path.join(SCRIPT_DIR, name), os.path.join(runtime_dir, name))
    for name in PROGRAM_FILES:
        shutil.copy2(os.path.join(SCRIPT_DIR, name), stage_dir)
    with open(os.path.join(runtime_dir, 'build_info.json'), 'w') as f:
        json.dump({
            'version': version,
            'commit': repo.commit,
            'python': PYTHON_VERSION,
            'packages': wheels,
            'built': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC'),
        }, f, indent=2)
    info('  total size: {:.0f} MB'.format(dir_size(stage_dir) / 1e6))
    return stage_dir


#
# Inno Setup
#

def find_iscc(iscc_path):
    '''Path of the Inno Setup command-line compiler, or None if not found.'''
    if iscc_path:
        return os.path.abspath(iscc_path) if os.path.isfile(iscc_path) else None
    found = shutil.which('ISCC')
    if found:
        return found
    parent_dirs = [os.environ.get('ProgramFiles(x86)'), os.environ.get('ProgramFiles')]
    if os.environ.get('LOCALAPPDATA'):
        parent_dirs.append(os.path.join(os.environ['LOCALAPPDATA'], 'Programs'))
    for parent_dir in filter(None, parent_dirs):
        for name in ISCC_DIRS:
            path = os.path.join(parent_dir, name, 'ISCC.exe')
            if os.path.isfile(path):
                return path
    return None


def output_base_name(repo, version):
    '''File name for the setup program, without extension.'''
    tag = repo.tag_name(version)
    if tag:
        name = re.sub(r'^v(?=\d)', '', tag)
    else:
        name = '{}-{:%Y%m%d_%H%M%S}'.format(repo.branch_name(), repo.commit_time())
    return 'RotorHazard-Setup-' + re.sub(r'[^\w.+-]', '-', name)


def compile_installer(iscc_exe, stage_dir, version, min_python, base_name, build_dir):
    '''Compiles the setup program and writes its checksum file; returns the path of the setup program.'''
    output_dir = os.path.join(build_dir, 'output')
    env = dict(os.environ, TEMP=os.path.join(build_dir, 'tmp'), TMP=os.path.join(build_dir, 'tmp'))
    run_cmd([iscc_exe, '/Qp', '/DAppVer=' + version, '/DFileVer=' + file_version(version),
             '/DMinPython=' + min_python, '/DStageDir=' + stage_dir, '/O' + output_dir, '/F' + base_name,
             os.path.join(SCRIPT_DIR, ISS_FILE_NAME)], env=env)
    setup_path = os.path.join(output_dir, base_name + '.exe')
    with open(setup_path + '.sha256', 'w', newline='\n') as f:
        f.write('{}  {}\n'.format(file_hash(setup_path, 'sha256'), os.path.basename(setup_path)))
    return setup_path


#
# Test mode
#

def run_test(args, repo, version, reqs, build_dir):
    '''Checks inputs and shows what a build would do, without changing anything; returns the number of problems.'''
    problems = []

    def check(ok, text, problem=None):
        info('  [{}] {}'.format('ok' if ok else '!!', text))
        if not ok:
            problems.append(problem or text)

    info('\nTEST MODE: nothing will be downloaded, created, changed or deleted\n')
    info('Checks:')
    check(sys.platform == 'win32', 'Running on Windows', 'A build has to run on Windows')
    for name in (ISS_FILE_NAME, LOGO_FILE_NAME, *RUNTIME_FILES, *ICON_FILES, *PROGRAM_FILES):
        check(os.path.isfile(os.path.join(SCRIPT_DIR, name)), 'Found ' + name, 'Missing file: ' + name)
    files = repo.list_files()
    paths = [path for path, _size in files]
    for path in (SERVER_FILE, REQS_FILE):
        check(path in paths, 'Repository has ' + path, 'Missing from repository: ' + path)
    for desc, url, hash_type, hash_val in DOWNLOADS:
        path = download_path(os.path.join(build_dir, 'downloads'), url) if build_dir else None
        if path and os.path.exists(path) and file_hash(path, hash_type) == hash_val:
            check(True, '{}: kept download is good'.format(desc))
            continue
        try:
            with open_url(url, 'HEAD') as response:
                size = int(response.headers.get('Content-Length') or 0)
            check(True, '{}: available, {:.1f} MB'.format(desc, size / 1e6))
        except (urllib.error.URLError, OSError) as ex:
            check(False, '{}: not available ({})'.format(desc, ex))
    if build_dir:
        marker = os.path.join(build_dir, BUILD_MARKER_NAME)
        check(not os.path.isdir(build_dir) or not os.listdir(build_dir) or os.path.exists(marker),
              'Build directory can be used', 'Build directory has unrelated files in it: ' + build_dir)
    iscc_exe = find_iscc(args.iscc)
    if not args.stage_only:
        check(bool(iscc_exe), 'Inno Setup: ' + (iscc_exe or 'not found'),
              'Inno Setup 6.5.2 or later is needed (or use --stage-only): https://jrsoftware.org/isdl.php')

    info('\nA build would:')
    info('  1. Use the directory {}'.format(build_dir or 'given with --build-dir'))
    if build_dir and os.path.exists(os.path.join(build_dir, 'stage')):
        info('     and replace the "stage" directory in it')
    info('  2. Download what is not already kept: {}'.format(', '.join(item[0] for item in DOWNLOADS)))
    info('  3. Copy {} RotorHazard files ({:.1f} MB)'.format(len(files), sum(size for _path, size in files) / 1e6))
    info('  4. Get the Python libraries for:')
    for req in reqs:
        info('       ' + req)
    if args.stage_only:
        info('  5. Stop before making the installer (--stage-only)')
    else:
        info('  5. Create {}.exe and .sha256 in {}'.format(output_base_name(repo, version),
                                                              os.path.join(build_dir or 'the build directory', 'output')))
    if problems:
        info('\n{} problem(s) to fix before building:'.format(len(problems)))
        for text in problems:
            info('  - ' + text)
    else:
        info('\nNo problems found')
    return len(problems)


class ArgParser(argparse.ArgumentParser):
    '''Shows the full help after an argument error.'''
    def error(self, message):
        info('ERROR: {}\n'.format(message))
        self.print_help()
        sys.exit(2)


def parse_args(argv):
    parser = ArgParser(description='Build the Windows installer for the RotorHazard server.')
    parser.add_argument('--build-dir', metavar='DIR',
                        help='directory for downloads, working files and the finished installer (required unless --test is given)')
    parser.add_argument('--test', action='store_true',
                        help='check inputs and show what would be done, without changing anything')
    parser.add_argument('git_ref', metavar='GITREF', nargs='?',
                        help='git tag, branch or commit to build (default: the checked-out commit)')
    parser.add_argument('--ref', metavar='GITREF', help='same as giving GITREF by itself')
    parser.add_argument('--repo', metavar='DIR', default=os.path.join(SCRIPT_DIR, os.pardir, os.pardir),
                        help='RotorHazard git repository (default: the one this script is in)')
    parser.add_argument('--iscc', metavar='FILE', help='path of the Inno Setup compiler, ISCC.exe (default: search for it)')
    parser.add_argument('--stage-only', action='store_true',
                        help='assemble the files to be installed but do not make the installer')
    args = parser.parse_args(argv)
    if args.git_ref is not None and args.ref is not None:
        parser.error('GITREF can only be given once')
    args.ref = args.git_ref or args.ref or 'HEAD'
    if args.build_dir is None:
        if not args.test:
            parser.error('the --build-dir argument is required (unless --test is given)')
    elif not args.build_dir.strip():
        parser.error('argument --build-dir: directory name is blank')
    return args


def main(argv=None):
    args = parse_args(argv)
    build_dir = os.path.abspath(args.build_dir) if args.build_dir else None
    try:
        repo = Repo(args.repo, args.ref)
        version = read_release_version(repo)
        file_version(version)
        min_python = min_python_version(repo)
        reqs = read_requirements(repo)
        info('RotorHazard {} from {} ({})'.format(version, args.ref, repo.commit[:8]))
        changed = repo.changed_files()
        if changed:
            info('Note: {} file(s) with uncommitted changes; the committed versions are used'.format(len(changed)))
        if args.test:
            return 1 if run_test(args, repo, version, reqs, build_dir) else 0
        if sys.platform != 'win32':
            raise BuildError('A build has to run on Windows')
        iscc_exe = find_iscc(args.iscc)
        if not iscc_exe and not args.stage_only:
            raise BuildError('Inno Setup not found; install it from https://jrsoftware.org/isdl.php or use --iscc')
        stage_dir = build_stage(repo, version, reqs, build_dir)
        if args.stage_only:
            info('Done; files are in ' + stage_dir)
            return 0
        info('Making installer...')
        setup_path = compile_installer(iscc_exe, stage_dir, version, min_python, output_base_name(repo, version), build_dir)
        info('Done: {} ({:.1f} MB)'.format(setup_path, os.path.getsize(setup_path) / 1e6))
        return 0
    except BuildError as ex:
        info('ERROR: {}'.format(ex))
        return 1


if __name__ == '__main__':
    sys.exit(main())
