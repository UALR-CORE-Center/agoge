"""Opt-in two-lab integration exercise. The helper runs only in isolated namespaces."""
import concurrent.futures
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch


def test_overlapping_labs_in_real_linux_namespaces():
    import pytest

    if os.getenv('AGOGE_TEST_ISOLATED_RELAY') != '1':
        pytest.skip('Set AGOGE_TEST_ISOLATED_RELAY=1 on a disposable Linux test VM to run')
    if sys.platform != 'linux' or os.geteuid() != 0:
        pytest.fail('This opt-in test requires root on a Linux test VM.')
    for binary in ('unshare', 'mount', 'ip', 'nft', 'wg', 'sysctl', 'ping'):
        assert shutil.which(binary), f'Install {binary} on the test VM.'
    subprocess.run([
        'unshare', '--mount', '--net', '--propagation', 'private',
        sys.executable, '-I', str(Path(__file__).resolve()), '--isolated-child',
    ], check=True, timeout=100)


def isolated_child():
    # util-linux unshare execs this child after changing both namespaces.
    # Refuse to run even one networking command if either is shared.
    for kind in ('net', 'mnt'):
        own = os.stat('/proc/self/ns/' + kind)
        parent = os.stat(f'/proc/{os.getppid()}/ns/{kind}')
        if os.path.samestat(own, parent):
            raise RuntimeError(f'Refusing to use the parent {kind} namespace')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import hub_agent as hub

    # No inherited named namespaces, /run markers, state files or nftables.
    # All mounts and sockets disappear when this process exits, even on error.
    hub.run('mount', '--make-rprivate', '/')
    hub.run('mount', '-t', 'tmpfs', '-o', 'nosuid,nodev,size=16m', 'tmpfs', '/run')
    if hub.run('ip', 'netns', 'list') or hub.run('wg', 'show', 'interfaces'):
        raise RuntimeError('Fresh test namespaces expected')
    hub.run('ip', 'link', 'set', 'lo', 'up')

    def endpoint(name, host_address, remote_network, hub_key, port):
        private = hub.run('wg', 'genkey')
        public = hub.run('wg', 'pubkey', data=private + '\n')
        hub.run('ip', 'netns', 'add', name)
        # Like the relay itself, the client is born in the disposable outer
        # namespace where its encrypted packets can reach loopback.
        hub.run('ip', 'link', 'add', 'dev', name, 'type', 'wireguard')
        hub.run('ip', 'link', 'set', 'dev', name, 'netns', name)
        hub.run('ip', 'netns', 'exec', name, 'wg', 'setconf', name, '/dev/stdin',
                data=(f'[Interface]\nPrivateKey = {private}\n[Peer]\nPublicKey = {hub_key}\n'
                      f'Endpoint = 127.0.0.1:{port}\nAllowedIPs = {remote_network}\nPersistentKeepalive = 1\n'))
        hub.run('ip', '-n', name, 'addr', 'add', host_address + '/32', 'dev', name)
        hub.run('ip', '-n', name, 'link', 'set', 'dev', name, 'mtu', '1420', 'up')
        hub.run('ip', '-n', name, 'route', 'add', remote_network, 'dev', name)
        return public

    def ping(source, destination):
        result = subprocess.run(['ip', 'netns', 'exec', source, 'ping', '-n', '-4', '-c', '1', '-W', '1',
                                 destination], capture_output=True, timeout=5)
        if result.returncode not in (0, 1):
            raise RuntimeError(f'Ping command failed for {source}: {result.stderr.decode()}')
        return result.returncode == 0

    with tempfile.TemporaryDirectory(dir='/run') as directory:
        state = Path(directory)
        (state / 'peers.json').write_text('[]')
        (state / 'listen-port').write_text('51820')
        public = hub.run('wg', 'pubkey', data=hub.hub_key(state) + '\n')
        student = '10.66.0.8'
        equipment = ('192.168.7.20', '192.168.7.21')
        pairs = []
        for i in range(2):
            port = 52000 + i
            pairs.append(dict(
                port=port, student_subnets=['10.66.0.0/24'], equipment_subnet='192.168.7.0/24',
                cloud_key=endpoint(f'cloud{i}', student, '192.168.7.0/24', public, port),
                physical_key=endpoint(f'router{i}', equipment[i], '10.66.0.0/24', public, port),
                expires=int(time.time()) + 300,
            ))
        manifest = {'revision': 'a' * 64, 'links': pairs}
        # Replace only GCE I/O. Use actual WireGuard, routing, nft and clocks.
        with patch.object(hub, 'read_links', return_value=manifest), patch.object(hub, 'publish_status') as publish:
            deadline = time.monotonic() + 35
            while True:
                hub.refresh(state)
                observed = publish.call_args.args[0]['links']
                if len(observed) == 2 and all(r['cloud_handshake'] and r['physical_handshake'] for r in observed):
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError('All four real WireGuard handshakes are required.')
                time.sleep(1)
            initial = {row['port']: row for row in observed}
            deadline = time.monotonic() + 5
            while True:
                hub.refresh(state)
                observed = publish.call_args.args[0]['links']
                if all(row[key] > initial[row['port']][key] for row in observed
                       for key in ('cloud_received_bytes', 'physical_received_bytes')):
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError('Keepalives should advance counters before any lab traffic.')
                time.sleep(1)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                def check(i):
                    assert ping(f'cloud{i}', equipment[i]), 'Assigned equipment was unreachable'
                    assert not ping(f'cloud{i}', equipment[1-i]), 'Traffic crossed lab boundaries'
                    assert not ping(f'router{i}', student), 'Unsolicited traffic reached the student'

                list(pool.map(check, range(2)))
            manifest.update(revision='b' * 64, links=pairs[1:])
            hub.refresh(state)
            assert not ping('cloud0', equipment[0]), 'Retired link remained usable'
            assert ping('cloud1', equipment[1]), 'Retiring one lab broke the other'
            manifest.update(revision='c' * 64, links=[])
            hub.refresh(state)
            assert 'agoge-hub-' not in hub.run('ip', 'netns', 'list')


if __name__ == '__main__' and sys.argv[1:] == ['--isolated-child']:
    isolated_child()
