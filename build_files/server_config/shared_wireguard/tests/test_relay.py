"""Run the installed hub agent against simulated GCE and network namespaces."""

import base64
from contextlib import nullcontext
import json
import subprocess
import urllib.error
from unittest.mock import Mock

import pytest

from build_files.server_config.shared_wireguard import hub_agent as hub


BOOT_ID = '2df06bc5-fd13-4bdc-b0cc-1f962835afa3'


def key(byte):
    return base64.b64encode(bytes([byte]) * 32).decode()


def pair(index=0):
    return dict(port=52000 + index, cloud_key=key(10 + index), physical_key=key(20 + index),
                equipment_subnet='192.168.5.0/24', student_subnets=['10.0.0.0/24', '10.1.2.0/24'], expires=2000)


class Kernel:
    def __init__(self):
        self.host = {hub.INTERFACE}
        self.spaces = {'unrelated': {}}
        self.calls = []

    def __call__(self, *args, data=None):
        self.calls.append(args)
        assert key(1) not in str(args)
        if args == ('wg', 'show', 'interfaces'):
            return ' '.join(self.host)
        if args == ('ip', 'netns', 'list'):
            return '\n'.join(name + ' (id: 0)' for name in self.spaces)
        if args[:3] == ('ip', 'netns', 'add'):
            assert args[3] not in self.spaces
            self.spaces[args[3]] = {'interfaces': set(), 'routes': []}
        elif args[:3] == ('ip', 'netns', 'delete'):
            assert not self.spaces[args[3]]['interfaces']
            del self.spaces[args[3]]
        elif args[:3] == ('ip', 'link', 'add'):
            self.host.add(args[4])
        elif args[:3] == ('ip', 'link', 'delete'):
            self.host.remove(args[4])
        elif args[:3] == ('ip', 'link', 'set'):
            assert args[5] == 'netns'
            self.host.remove(args[4])
            self.spaces[args[6]]['interfaces'].add(args[4])
        elif args[:3] == ('ip', 'netns', 'exec'):
            ns = self.spaces[args[3]]
            if args[4:] == ('wg', 'show', 'interfaces'):
                return ' '.join(ns['interfaces'])
            if args[4] == 'nft':
                ns['filter'] = data
            elif args[4] == 'sysctl':
                assert 'net.ipv4.ip_forward=1' in args
                ns['forward'] = True
            elif args[4:6] == ('wg', 'setconf'):
                assert args[6] in ns['interfaces']
                assert args[7] == '/dev/stdin'
                ns['config'] = data
            elif args[-1] in ('latest-handshakes', 'transfer'):
                keys = [line.split(' = ')[1] for line in ns['config'].splitlines() if line.startswith('PublicKey')]
                if args[-1] == 'latest-handshakes':
                    return f'{keys[0]}\t960\n{keys[1]}\t980'
                cloud, physical = ns.get('rx', (320, 640))
                return f'{keys[1]}\t{physical}\t32\n{keys[0]}\t{cloud}\t64'
            else:
                raise AssertionError(args)
        elif args[:2] == ('ip', '-n'):
            ns = self.spaces[args[2]]
            if args[3:5] == ('link', 'set'):
                assert ns['filter'] and ns['config'] and ns['forward']
                ns['active'] = True
            elif args[3:5] == ('link', 'delete'):
                ns['interfaces'].remove(args[-1])
            elif args[3:5] == ('route', 'add'):
                assert ns['active'] and args[-1] in ns['interfaces']
                ns['routes'].append(args[5])
            else:
                raise AssertionError(args)
        else:
            raise AssertionError(args)
        return ''


@pytest.fixture
def relay(tmp_path, monkeypatch):
    kernel = Kernel()
    monkeypatch.setattr(hub, 'RUN_DIR', tmp_path)
    boot_id_path = tmp_path / 'boot-id'
    boot_id_path.write_text(BOOT_ID + '\n', encoding='ascii')
    monkeypatch.setattr(hub, 'BOOT_ID_PATH', boot_id_path)
    monkeypatch.setattr(hub, 'apply', Mock(return_value=(key(1), key(2), 51820)))
    monkeypatch.setattr(hub, 'read_links', Mock(return_value={'revision': 'b' * 64, 'links': [pair(), pair(1)]}))
    monkeypatch.setattr(hub, 'publish_status', Mock())
    monkeypatch.setattr(hub.time, 'time', lambda: 1000)
    monkeypatch.setattr(hub, 'run', kernel)
    return kernel


def test_identical_lab_cidrs_are_routed_inside_distinct_namespaces(tmp_path, relay):
    hub.refresh(tmp_path)
    assert relay.host == {hub.INTERFACE}
    assert len(relay.spaces) == 3
    for index in range(2):
        link = pair(index)
        ns = next(v for k, v in relay.spaces.items() if k.startswith(f"agoge-hub-{link['port']}-"))
        assert ns['routes'] == link['student_subnets'] + [link['equipment_subnet']]
        assert f"ListenPort = {link['port']}" in ns['config']
        assert f"PublicKey = {link['cloud_key']}\nAllowedIPs = 10.254.254.1/32, 10.0.0.0/24, 10.1.2.0/24" in ns['config']
        assert f"PublicKey = {link['physical_key']}\nAllowedIPs = 10.254.254.2/32, 192.168.5.0/24" in ns['config']
        assert ns['config'].count('[Peer]') == 2
        assert ns['filter'].count('policy drop;') == 2
        assert 'ip daddr 192.168.5.0/24 ct state new,established,related accept' in ns['filter']
        assert 'ip saddr 192.168.5.0/24 ip daddr { 10.0.0.0/24, 10.1.2.0/24 } ct state established,related accept' in ns['filter']
    report = hub.publish_status.call_args.args[0]
    assert report == {'revision': 'b' * 64, 'refreshed_at': 1000, 'public_key': key(2), 'boot_id': BOOT_ID, 'links': [
        {'port': port, 'cloud_handshake': 960, 'physical_handshake': 980,
         'cloud_received_bytes': 320, 'physical_received_bytes': 640} for port in (52000, 52001)
    ]}
    assert key(1) not in json.dumps(report)


def test_report_tracks_received_keepalives_without_a_new_handshake(tmp_path, relay):
    hub.refresh(tmp_path)
    relay_namespace = next(name for name in relay.spaces if name.startswith('agoge-hub-52000-'))
    relay.spaces[relay_namespace]['rx'] = (320, 672)
    hub.refresh(tmp_path)
    report = hub.publish_status.call_args.args[0]
    cloud, other = report['links']
    assert report['boot_id'] == BOOT_ID
    assert cloud['physical_received_bytes'] == 672
    assert other['physical_received_bytes'] == 640
    assert cloud['physical_handshake'] == other['physical_handshake'] == 980


def test_renew_replace_expire_and_revoke_are_scoped(tmp_path, relay):
    hub.refresh(tmp_path)
    first, second = [name for name in relay.spaces if name != 'unrelated']
    manifest = hub.read_links.return_value
    manifest['revision'] = 'd' * 64
    manifest['links'][0]['expires'] += 300
    manifest['links'][1]['student_subnets'].reverse()
    relay.calls.clear()
    hub.refresh(tmp_path)
    assert all('add' not in args and 'delete' not in args and 'setconf' not in args for args in relay.calls)
    manifest['links'][0]['cloud_key'] = key(31)
    hub.refresh(tmp_path)
    assert first not in relay.spaces and second in relay.spaces and len(relay.spaces) == 3
    deletion = relay.calls.index(('ip', 'netns', 'delete', first))
    assert relay.calls[deletion + 1][:3] == ('ip', 'netns', 'add')
    manifest['links'][0]['expires'] = 1000
    hub.refresh(tmp_path)
    assert set(relay.spaces) == {'unrelated', second}
    assert [row['port'] for row in hub.publish_status.call_args.args[0]['links']] == [52001]
    hub.read_links.return_value = None
    hub.refresh(tmp_path)
    assert list(relay.spaces) == ['unrelated']
    assert hub.publish_status.call_args.args[0]['links'] == []
    assert hub.publish_status.call_args.args[0]['public_key'] == key(2)


@pytest.mark.parametrize('patch', [
    {'cloud_key': key(2)}, {'physical_key': key(10)}, {'physical_key': key(21)},
    {'port': 52001}, {'port': 51820}, {'port': 53000}, {'port': '52001'},
    {'equipment_subnet': '10.254.254.0/24'}, {'student_subnets': ['10.0.0.0/8']},
    {'student_subnets': ['192.168.5.0/26']}, {'student_subnets': ['0.0.0.0/0']},
    {'student_subnets': []}, {'equipment_subnet': '169.254.169.254/32'},
    {'cloud_key': 'broken'}, {'private_key': key(9)}, {'expires': True},
])
def test_invalid_manifest_fails_closed_without_touching_other_namespaces(tmp_path, relay, patch):
    hub.refresh(tmp_path)
    hub.read_links.return_value['links'][0].update(patch)
    with pytest.raises(ValueError):
        hub.refresh(tmp_path)
    assert list(relay.spaces) == ['unrelated']
    assert relay.host == {hub.INTERFACE}
    hub.publish_status.assert_called_once()


def test_cleans_interrupted_setup_and_refuses_to_cache_metadata_on_error(tmp_path, relay):
    hub.refresh(tmp_path)
    first = next(name for name in relay.spaces if name.startswith('agoge-hub-52000-'))
    (tmp_path / first).unlink()
    relay.host.add('agwg52999')
    hub.refresh(tmp_path)
    assert ('ip', 'netns', 'delete', first) in relay.calls
    assert relay.host == {hub.INTERFACE}
    hub.read_links.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        hub.refresh(tmp_path)
    assert list(relay.spaces) == ['unrelated']


def test_firewall_failure_never_enables_a_new_tunnel(tmp_path, relay, monkeypatch):
    def fail(*args, **kwargs):
        if 'nft' in args:
            raise subprocess.CalledProcessError(1, args)
        return relay(*args, **kwargs)
    monkeypatch.setattr(hub, 'run', fail)
    with pytest.raises(subprocess.CalledProcessError):
        hub.refresh(tmp_path)
    assert list(relay.spaces) == ['unrelated']
    assert all('up' not in args for args in relay.calls)
    hub.publish_status.assert_not_called()


def test_metadata_uses_instance_attributes_and_no_proxy_redirects(monkeypatch):
    missing = urllib.error.HTTPError('metadata', 404, 'missing', {}, None)
    fetch = Mock(side_effect=[missing, nullcontext(Mock(read=Mock(return_value=b'{"links":[]}'))),
                              nullcontext(Mock(status=200))])
    monkeypatch.setattr(hub.HTTP, 'open', fetch)
    assert hub.read_links() is None
    assert hub.read_links() == {'links': []}
    hub.publish_status({'links': []})
    get, _, put = [call.args[0] for call in fetch.call_args_list]
    assert get.full_url == hub.METADATA + 'attributes/agoge-hub-links'
    assert get.get_header('Metadata-flavor') == 'Google'
    assert put.full_url == hub.METADATA + 'guest-attributes/agoge-hub/status'
    assert put.get_method() == 'PUT' and json.loads(put.data) == {'links': []}
    with pytest.raises(ValueError):
        hub.NoRedirect().redirect_request()
