"""The Claude Code that the agent runs, from the host.

The agent's image has no Claude Code, so that updating it rebuilds nothing:
settings.py mounts the file this finds at /usr/local/bin/claude in the agent,
read-only, and the next `up` takes a new one. In order:

1. agent.claude in claude.toml: a Claude Code for Linux of the agent's CPU.
2. The host's own claude, when it is that already (on a Linux host with the
   native install, ~/.local/share/claude/versions/<version>).
3. Claude Code for Linux of the host's claude's version, or of the stable
   channel without one, downloaded from where the native installer gets it,
   checked against the release's manifest, and kept in DATA/claude/.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout  # noqa: E402

# Where the native installer gets Claude Code, the same layout at each: the
# name that claude.ai/install.sh now points to, then the bucket behind it,
# which earlier installers named. Neither is a documented API.
RELEASES = ('https://downloads.claude.ai/claude-code-releases',
            'https://storage.googleapis.com/claude-code-dist-86c565f3-f756-42ad-8dfa-d59b1c096819/'
            'claude-code-releases')
CACHE = layout.DATA / 'claude'
VERSION = re.compile(r'\d+\.\d+\.\d+')
# ELF's e_machine for each platform.
MACHINES = {'linux-x64': 62, 'linux-arm64': 183}


def linux_platform(machine=None):
    """The release platform of the agent: Docker runs it on the host's CPU."""
    machine = (machine or platform.machine()).lower()
    if machine in ('x86_64', 'amd64'):
        return 'linux-x64'
    if machine in ('aarch64', 'arm64'):
        return 'linux-arm64'
    raise ValueError(f'no Claude Code for Linux on {machine}; set agent.claude in claude.toml')


def runs_in_agent(path, release):
    """Whether path is a 64-bit little-endian ELF executable for release's CPU."""
    try:
        with open(path, 'rb') as file:
            header = file.read(20)
    except OSError:
        return False
    return (len(header) == 20 and header[:4] == b'\x7fELF' and header[4] == 2 and header[5] == 1
            and int.from_bytes(header[18:20], 'little') == MACHINES[release])


def host_claude():
    found = shutil.which('claude')
    return Path(found).resolve() if found else None


def version_of(path):
    """The version that `claude --version` prints, or None."""
    try:
        result = subprocess.run([str(path), '--version'], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    match = VERSION.search(result.stdout)
    return match.group(0) if result.returncode == 0 and match else None


def fetch(url, out=None):
    """url's content, or with out, written to that file as it arrives (a binary is
    hundreds of megabytes)."""
    with urllib.request.urlopen(url, timeout=60) as response:
        if out is None:
            return response.read()
        shutil.copyfileobj(response, out, 1024 * 1024)
        return None


def download(version, release, cache=CACHE, get=fetch):
    """Claude Code version for release, from the cache or downloaded and checked."""
    target = cache / f'{version}-{release}' / 'claude'
    if target.is_file():
        return target
    errors = []
    for base in RELEASES:
        try:
            return download_from(base, version, release, target, get)
        except OSError as error:
            errors.append(f'{base}: {error}')
    raise ValueError(f'cannot download Claude Code {version} for {release}: {"; ".join(errors)}')


def download_from(base, version, release, target, get):
    """The release from base, checked against base's manifest; OSError when base
    does not serve it, ValueError when what it serves does not match."""
    try:
        manifest = json.loads(get(f'{base}/{version}/manifest.json'))
        checksum = manifest['platforms'][release]['checksum']
    except (ValueError, KeyError, TypeError) as error:
        raise OSError(f'no manifest for {release}: {error}') from None
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'.claude-{os.getpid()}')
    try:
        with open(temporary, 'wb') as out:
            get(f'{base}/{version}/{release}/claude', out)
        digest = hashlib.sha256()
        with open(temporary, 'rb') as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b''):
                digest.update(chunk)
        if digest.hexdigest() != checksum:
            raise ValueError(f'Claude Code {version} for {release} does not match its manifest\'s checksum')
        temporary.chmod(0o755)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def resolve(configured='', machine=None, host=host_claude, cache=CACHE, get=fetch):
    """The file to mount as the agent's claude."""
    release = linux_platform(machine)
    if configured:
        path = Path(configured)
        if not runs_in_agent(path, release):
            raise ValueError(f'agent.claude: {path} is not Claude Code for {release}')
        return path
    found = host()
    if found and runs_in_agent(found, release):
        return found
    version = version_of(found) if found else None
    if version is None:
        try:
            version = fetch_stable(get)
        except (OSError, ValueError) as error:
            raise ValueError(f'cannot find the stable version of Claude Code: {error}') from None
    return download(version, release, cache, get)


def fetch_stable(get=fetch):
    errors = []
    for base in RELEASES:
        try:
            version = get(f'{base}/stable').decode().strip()
        except OSError as error:
            errors.append(f'{base}: {error}')
            continue
        if VERSION.fullmatch(version):
            return version
        errors.append(f'{base}: unexpected version {version[:40]!r}')
    raise ValueError('; '.join(errors))
