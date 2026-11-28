"""Compose reads the host mode's state directory; no daemon needed."""
import json
import platform
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

CORE = Path(__file__).resolve().parents[1] / '.devcontainer/claude'


def environment():
    return {k: v for k, v in os.environ.items() if not k.startswith(('CLAUDE_DEVCONTAINER_', 'COMPOSE_'))}


@unittest.skipUnless(shutil.which('docker'), 'Docker Compose CLI required')
class HostModeComposeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='cdc-host-')
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name)
        self.repo = self.top / 'repo'
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                        'commit', '--allow-empty', '-qm', 'fixture'], check=True)
        # A repository's own settings, which host mode must not read.
        (self.repo / '.devcontainer').mkdir()
        (self.repo / '.devcontainer/claude.toml').write_text('[docker]\nenabled = true\n')
        self.state = self.top / 'state'
        # Claude Code for the agent as agent.claude names it, whatever this host has.
        claude = self.top / 'claude'
        machine = 183 if platform.machine().lower() in ('aarch64', 'arm64') else 62
        claude.write_bytes(b'\x7fELF\x02\x01\x01' + bytes(11) + machine.to_bytes(2, 'little') + bytes(44))
        (self.top / 'config/claude-devcontainer').mkdir(parents=True)
        (self.top / 'config/claude-devcontainer/claude.toml').write_text(f'[agent]\nclaude = "{claude}"\n')
        self.env = dict(environment(), XDG_CONFIG_HOME=str(self.top / 'config'),
                        XDG_STATE_HOME=str(self.top / 'xdg-state'),
                        CLAUDE_DEVCONTAINER_WORKSPACE=str(self.repo),
                        CLAUDE_DEVCONTAINER_CONFIG_DIR=str(self.state),
                        CLAUDE_DEVCONTAINER_PROJECT='claude-repo')
        subprocess.run([sys.executable, str(CORE / 'scripts/settings.py'), 'generate'],
                       env=self.env, check=True, cwd=self.repo)
        (self.state / '.generated/networks.env').write_text(
            'CLAUDE_DEVCONTAINER_PROXY_NET=10.231.90\nCLAUDE_DEVCONTAINER_DIND_NET=10.231.91\n')

    def config(self):
        result = subprocess.run(['docker', 'compose', '-f', str(CORE / 'host/compose.yaml'),
                                 'config', '--format', 'json'], env=self.env, check=True,
                                capture_output=True, text=True)
        return json.loads(result.stdout)

    def test_project_is_named_after_the_workspace(self):
        self.assertEqual(self.config()['name'], 'claude-repo')

    def test_agent_runs_the_named_claude(self):
        volumes = self.config()['services']['agent']['volumes']
        self.assertIn(('bind', str(self.top / 'claude'), '/usr/local/bin/claude', True),
                      [(v['type'], v['source'], v['target'], v.get('read_only', False)) for v in volumes])

    def test_agent_knows_the_hosts_folder(self):
        environment = self.config()['services']['agent']['environment']
        self.assertEqual(environment['CLAUDE_DEVCONTAINER_WORKSPACE'], str(self.repo.resolve()))

    def test_only_the_proxy_knows_the_host(self):
        services = self.config()['services']
        self.assertIn('host.docker.internal=host-gateway', services['proxy']['extra_hosts'])
        self.assertFalse([host for host in services['agent']['extra_hosts'] if 'host-gateway' in host
                          or host.startswith('host.docker.internal')])

    def test_state_directory_stands_in_for_devcontainer(self):
        config = self.config()
        agent = config['services']['agent']
        self.assertEqual(Path(agent['build']['additional_contexts']['workspace-config']), self.state)
        self.assertEqual(Path(config['services']['proxy']['build']['additional_contexts']['workspace-config']),
                         self.state)
        sources = {mount['target']: mount.get('source') for mount in agent['volumes']}
        self.assertEqual(Path(sources['/run/host/generated']), self.state / '.generated')
        self.assertEqual(Path(sources['/run/host/nix-env']), self.state / '.nix-env')

    def test_repository_settings_are_ignored(self):
        settings_env = (self.state / '.generated/settings.env').read_text()
        self.assertIn("CLAUDE_DEVCONTAINER_DIND='0'", settings_env)
        self.assertFalse((self.repo / '.devcontainer/.generated').exists())


if __name__ == '__main__':
    unittest.main()
