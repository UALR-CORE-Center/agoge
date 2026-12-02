"""Fixed, Linux guest-side runner for instructor-owned assessment test VMs."""

import http.client
import json
import re
import signal
import time


ASSESSMENT_HTTP_PORTS = frozenset({80, 3000, 5000, 8000, 8080})
ASSESSMENT_HTTP_TEST_MARKER = 'agoge-assessment-http-test'
ASSESSMENT_HTTP_TEST_REQUEST = 'agoge-assessment-http-request'
ASSESSMENT_HTTP_TEST_VERSION = '1'
ASSESSMENT_HTTP_TEST_TTL = 30
_METADATA_PREFIX = '/computeMetadata/v1/instance/'
_ATTRIBUTES = _METADATA_PREFIX + f'guest-attributes/{ASSESSMENT_HTTP_TEST_MARKER}/'
_MAX_COMMAND_BYTES = 2048
_NONCE = re.compile(r'[a-f0-9]{32}')
_PATH = re.compile(r'/(?:[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*/?)?')
_RESERVED_PATH_SEGMENTS = frozenset({
    'admin', 'computemetadata', 'debug', 'env', 'internal', 'metadata', 'metrics', 'shutdown',
})


def is_http_target(port, path):
    """Accept a local, unencoded HTTP service path on a supported web port."""
    if type(port) is not int or port not in ASSESSMENT_HTTP_PORTS:
        return False
    if not isinstance(path, str) or len(path) > 240 or not _PATH.fullmatch(path):
        return False
    return not ({part.lower() for part in path.split('/')} & _RESERVED_PATH_SEGMENTS)


def _timed_out(*_):
    raise TimeoutError


def local_http_status(port, path):
    """Make one fixed GET to loopback and return only the status code."""
    if not is_http_target(port, path):
        raise ValueError('Unsupported HTTP assessment target')
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        connection.request('GET', path, headers={'Connection': 'close'})
        status = connection.getresponse().status
        return status if 100 <= status <= 599 else None
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def _request_metadata(method, path, body=None):
    # This trusted control channel is fixed independently of the assessment
    # target. Commands cannot influence the metadata destination or headers.
    connection = http.client.HTTPConnection('169.254.169.254', 80, timeout=2)
    try:
        connection.request(method, path, body=body, headers={'Metadata-Flavor': 'Google'})
        response = connection.getresponse()
        if method == 'GET' and response.status == 200 and response.getheader('Metadata-Flavor') == 'Google':
            data = response.read(_MAX_COMMAND_BYTES + 1)
            if len(data) <= _MAX_COMMAND_BYTES:
                return data
        return b''
    except (OSError, http.client.HTTPException):
        return b''
    finally:
        connection.close()


def _command(payload, now):
    try:
        command = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(command, dict) or set(command) != {'nonce', 'expires_at', 'port', 'path'}:
        return None
    nonce = command['nonce']
    expiry = command['expires_at']
    if (not isinstance(nonce, str) or not _NONCE.fullmatch(nonce)
            or type(expiry) is not int or not now < expiry <= now + ASSESSMENT_HTTP_TEST_TTL
            or not is_http_target(command['port'], command['path'])):
        return None
    return command


def main():
    signal.signal(signal.SIGALRM, _timed_out)
    _request_metadata('PUT', _ATTRIBUTES + 'ready', ASSESSMENT_HTTP_TEST_VERSION.encode())
    last_nonce = None
    while True:
        payload = _request_metadata('GET', _METADATA_PREFIX + 'attributes/' + ASSESSMENT_HTTP_TEST_REQUEST)
        command = _command(payload, time.time())
        if command and last_nonce != command['nonce']:
            last_nonce = command['nonce']
            signal.alarm(4)
            try:
                status = local_http_status(command['port'], command['path'])
            finally:
                signal.alarm(0)
            if time.time() < command['expires_at']:
                result = json.dumps({'nonce': last_nonce, 'status_code': status}, separators=(',', ':'))
                _request_metadata('PUT', _ATTRIBUTES + 'result', result.encode())
        time.sleep(3)


if __name__ == '__main__':
    main()
