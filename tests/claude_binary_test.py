"""Which Claude Code the agent runs (scripts/claude_binary.py); no network or Docker needed."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.devcontainer/claude/scripts'))
spec = importlib.util.spec_from_file_location('claude_binary', ROOT / '.devcontainer/claude/scripts/claude_binary.py')
claude_binary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(claude_binary)


def elf(machine):
    """The start of a 64-bit little-endian ELF executable for machine (e_machine)."""
    return b'\x7fELF\x02\x01\x01' + bytes(11) + machine.to_bytes(2, 'little') + bytes(44)


class ClaudeBinaryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache = self.root / 'cache'

    def file(self, name, content):
        path = self.root / name
        path.write_bytes(content)
        path.chmod(0o755)
        return path

    def releases(self, version='2.1.300', binary=b'linux claude', base=None):
        """A fake release server at base (the first of RELEASES): the stable
        channel, a manifest, the binary; and what was fetched."""
        base = base or claude_binary.RELEASES[0]
        self.fetched = []
        manifest = {'version': version, 'platforms': {
            'linux-x64': {'checksum': hashlib.sha256(binary).hexdigest()},
            'linux-arm64': {'checksum': hashlib.sha256(binary).hexdigest()}}}
        pages = {f'{base}/stable': version.encode(),
                 f'{base}/{version}/manifest.json': json.dumps(manifest).encode(),
                 f'{base}/{version}/linux-x64/claude': binary,
                 f'{base}/{version}/linux-arm64/claude': binary}

        def get(url, out=None):
            self.fetched.append(url)
            if url not in pages:
                raise OSError(f'404 {url}')
            if out is None:
                return pages[url]
            out.write(pages[url])
        return get

    def test_platforms(self):
        self.assertEqual(claude_binary.linux_platform('x86_64'), 'linux-x64')
        self.assertEqual(claude_binary.linux_platform('AMD64'), 'linux-x64')
        self.assertEqual(claude_binary.linux_platform('arm64'), 'linux-arm64')
        self.assertEqual(claude_binary.linux_platform('aarch64'), 'linux-arm64')
        with self.assertRaisesRegex(ValueError, 'agent.claude'):
            claude_binary.linux_platform('riscv64')

    def test_only_an_elf_for_the_agents_cpu_runs_in_it(self):
        self.assertTrue(claude_binary.runs_in_agent(self.file('x64', elf(62)), 'linux-x64'))
        self.assertTrue(claude_binary.runs_in_agent(self.file('arm', elf(183)), 'linux-arm64'))
        self.assertFalse(claude_binary.runs_in_agent(self.file('x64', elf(62)), 'linux-arm64'))
        # npm's claude is a script, macOS's a Mach-O.
        self.assertFalse(claude_binary.runs_in_agent(self.file('cli.js', b'#!/usr/bin/env node\n' + bytes(20)), 'linux-x64'))
        self.assertFalse(claude_binary.runs_in_agent(self.file('macho', b'\xcf\xfa\xed\xfe' + bytes(40)), 'linux-arm64'))
        self.assertFalse(claude_binary.runs_in_agent(self.root / 'missing', 'linux-x64'))

    def test_the_hosts_own_when_it_runs_in_the_agent(self):
        host = self.file('claude', elf(62))
        get = self.releases()
        self.assertEqual(claude_binary.resolve('', 'x86_64', host=lambda: host, cache=self.cache, get=get), host)
        self.assertEqual(self.fetched, [])

    def test_the_hosts_version_for_linux_otherwise(self):
        # A macOS claude that says its version.
        host = self.file('claude', b'#!/bin/sh\necho "2.1.300 (Claude Code)"\n')
        get = self.releases('2.1.300')
        path = claude_binary.resolve('', 'arm64', host=lambda: host, cache=self.cache, get=get)
        self.assertEqual(path, self.cache / '2.1.300-linux-arm64/claude')
        self.assertEqual(path.read_bytes(), b'linux claude')
        self.assertTrue(path.stat().st_mode & 0o111)
        self.assertFalse([url for url in self.fetched if url.endswith('/stable')])
        # Kept: the next up downloads nothing.
        self.fetched.clear()
        self.assertEqual(claude_binary.resolve('', 'arm64', host=lambda: host, cache=self.cache, get=get), path)
        self.assertEqual(self.fetched, [])

    def test_stable_without_a_claude_on_the_host(self):
        get = self.releases('2.1.326')
        path = claude_binary.resolve('', 'x86_64', host=lambda: None, cache=self.cache, get=get)
        self.assertEqual(path, self.cache / '2.1.326-linux-x64/claude')

    def test_the_bucket_when_the_installers_name_serves_nothing(self):
        get = self.releases('2.1.326', base=claude_binary.RELEASES[1])
        path = claude_binary.resolve('', 'x86_64', host=lambda: None, cache=self.cache, get=get)
        self.assertEqual(path.read_bytes(), b'linux claude')
        self.assertEqual(self.fetched[0], f'{claude_binary.RELEASES[0]}/stable')
        self.assertTrue(all(url.startswith(claude_binary.RELEASES[1]) for url in self.fetched[1:2]))

    def test_names_each_source_when_none_serves(self):
        get = self.releases(base='https://elsewhere.example')
        with self.assertRaisesRegex(ValueError, 'downloads.claude.ai.*storage.googleapis.com'):
            claude_binary.resolve('', 'x86_64', host=lambda: None, cache=self.cache, get=get)

    def test_refuses_a_download_that_does_not_match_its_checksum(self):
        get = self.releases('2.1.326')
        broken = lambda url, out=None: out.write(b'tampered') if url.endswith('/claude') else get(url, out)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            claude_binary.resolve('', 'x86_64', host=lambda: None, cache=self.cache, get=broken)
        self.assertEqual([path.name for path in (self.cache / '2.1.326-linux-x64').iterdir()], [])

    def test_agent_claude_names_one(self):
        named = self.file('mine', elf(183))
        get = self.releases()
        self.assertEqual(claude_binary.resolve(str(named), 'aarch64', host=lambda: None, cache=self.cache, get=get),
                         named)
        self.assertEqual(self.fetched, [])
        with self.assertRaisesRegex(ValueError, 'agent.claude: .* is not Claude Code for linux-x64'):
            claude_binary.resolve(str(named), 'x86_64', cache=self.cache, get=get)


if __name__ == '__main__':
    unittest.main()
