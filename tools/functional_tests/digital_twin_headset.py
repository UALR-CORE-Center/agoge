"""Connect a test viewer to a deployed Digital Twin session."""

import argparse
import getpass
import ssl
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import requests
from paho.mqtt import client as mqtt


RECEIPT_INTERVAL_SECONDS = 15


def post(api_url, path, token, body):
    response = requests.post(
        f'{api_url}/digital-twins/{path}/',
        headers={'Authorization': f'Bearer {token}'},
        json=body,
        timeout=5,
        allow_redirects=False,
    )
    if not response.ok or response.is_redirect:
        raise RuntimeError(f'Agoge {path.rsplit("/", 1)[-1]} request returned HTTP {response.status_code}.')
    return response.json().get('data')


def run_viewer(api_url, connection_id, token):
    device = {'device_id': uuid4().hex}
    settings = post(api_url, 'join', token, {'connection_id': connection_id, **device})
    broker = urlsplit(settings['broker_url'])
    if broker.scheme not in {'mqtts', 'wss'} or not broker.hostname:
        raise RuntimeError('Agoge returned an invalid TLS broker URL.')

    websocket = broker.scheme == 'wss'
    topic_root = settings['topic_root']
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=settings['client_id'],
        protocol=mqtt.MQTTv5,
        transport='websockets' if websocket else 'tcp',
        reconnect_on_failure=False,
    )
    client.username_pw_set(settings['username'], settings['password'])
    client.tls_set_context(ssl.create_default_context())
    client.connect_timeout = 5
    if websocket:
        client.ws_set_options(path=broker.path or '/mqtt')

    pending_receipt = False
    subscribed_to_telemetry = False
    next_report = 0.0
    receipt_path = f'{settings["session_id"]}/receipt'

    def report(state):
        post(api_url, receipt_path, token, {**device, 'state': state})

    def connected(client, _userdata, _flags, reason, _properties):
        if reason.is_failure:
            raise RuntimeError('MQTT connection rejected.')
        client.subscribe(f'{topic_root}/#', qos=1)

    def subscribed(_client, _userdata, _mid, reasons, _properties):
        nonlocal subscribed_to_telemetry
        if not reasons or any(reason.is_failure for reason in reasons):
            raise RuntimeError('MQTT subscription rejected.')
        subscribed_to_telemetry = True
        print(f'Viewer {settings["client_id"]} connected. Waiting for live telemetry.', flush=True)

    def received(_client, _userdata, message):
        nonlocal pending_receipt
        if not message.retain and (message.topic == topic_root or message.topic.startswith(f'{topic_root}/')):
            pending_receipt = True

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = received
    try:
        client.connect(broker.hostname, broker.port or (443 if websocket else 8883), keepalive=30)
        while client.loop(timeout=0.5) == mqtt.MQTT_ERR_SUCCESS:
            if subscribed_to_telemetry and monotonic() >= next_report:
                report('received' if pending_receipt else 'connected')
                if pending_receipt:
                    print('Live telemetry received. Receipt sent to Agoge.', flush=True)
                pending_receipt = False
                next_report = monotonic() + RECEIPT_INTERVAL_SECONDS
        raise RuntimeError('MQTT connection closed.')
    finally:
        client.disconnect()
        if subscribed_to_telemetry:
            try:
                report('disconnected')
            except (RuntimeError, ValueError, requests.RequestException):
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-url', required=True, help='HTTPS base URL of the Agoge site API')
    parser.add_argument('--connection-id', required=True, help='Lab Connection ID shared by the instructor')
    args = parser.parse_args()
    api_url = urlsplit(args.api_url)
    if (api_url.scheme != 'https' or not api_url.hostname or api_url.username or api_url.password
            or api_url.query or api_url.fragment):
        parser.error('--api-url must be an HTTPS URL without embedded credentials')
    token = getpass.getpass('Approved viewer Firebase ID token: ').strip()
    if not token:
        parser.error('a Firebase ID token is required')
    try:
        run_viewer(args.api_url.rstrip('/'), args.connection_id, token)
    except KeyboardInterrupt:
        print('\nViewer disconnected.')
    except RuntimeError as error:
        parser.exit(1, f'{error}\n')
    except (OSError, ValueError, KeyError, TypeError, requests.RequestException):
        parser.exit(1, 'Could not connect to the current Agoge session. Check the API URL, token, and broker.\n')


if __name__ == '__main__':
    main()
