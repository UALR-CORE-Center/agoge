import {Client} from 'paho-mqtt';
import {apiUrl} from '../../../utilities/apiClient';
import {BASENAME} from '../../../utilities/appContext';

export class HeadsetJoinError extends Error {}

interface ViewerSettings {
    broker_url: string;
    topic_root: string;
    username: string;
    password: string;
    expires_at: string;
    client_id: string;
    session_id: string;
    receipt_token: string;
}

export interface Telemetry {
    topic: string;
    preview: string;
    time: Date;
}

export function headsetId(): string {
    const key = `agoge-digital-twin-headset:${BASENAME}`;
    try {
        const saved = window.localStorage.getItem(key);
        if (saved && /^[a-f0-9]{32}$/.test(saved)) return saved;
    } catch { /* Private browsers may disable storage. */ }
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
    try { window.localStorage.setItem(key, id); } catch { /* Still valid for this join. */ }
    return id;
}

export async function joinHeadset(code: string, device: string, signal: AbortSignal): Promise<ViewerSettings> {
    const response = await fetch(apiUrl('digital-twins/join/'), {
        method: 'POST', headers: {'Content-Type': 'application/json'}, credentials: 'omit',
        cache: 'no-store', signal, body: JSON.stringify({connection_id: code, device_id: device}),
    });
    if (response.status === 429) throw new HeadsetJoinError('Too many join attempts. Wait a minute and try again.');
    if ([404, 409, 422].includes(response.status)) throw new HeadsetJoinError('This code is unavailable. Check the code and that the lab is active.');
    if (response.status === 503) throw new HeadsetJoinError('The lab broker is unavailable. Ask your instructor to check Connected Labs, then try again.');
    if (!response.ok) throw new HeadsetJoinError('Agoge could not join the lab. Try again or ask your instructor.');
    return (await response.json()).data;
}

export function connectHeadset(settings: ViewerSettings, device: string, signal: AbortSignal,
                               onReady: () => void, onTelemetry: (value: Telemetry) => void,
                               onFailure: (reason: string) => void): void {
    const broker = new URL(settings.broker_url);
    if (broker.protocol !== 'wss:' || broker.username || broker.password) {
        throw new HeadsetJoinError('This lab needs a secure WebSocket broker for browser headsets. Ask your instructor to check the Digital Twin settings.');
    }
    const remaining = Date.parse(settings.expires_at) - Date.now();
    if (!Number.isFinite(remaining) || remaining <= 0) throw new HeadsetJoinError('This lab session has expired.');
    if (broker.pathname === '/') broker.pathname = '/mqtt';
    const client = new Client(broker.href, settings.client_id);
    const filter = settings.topic_root + '/#';
    let subscribed = false;
    let received = false;
    let heartbeat: number;
    let nextPreview = 0;

    const receipt = (state: 'connected' | 'received' | 'disconnected') => {
        if (!settings.receipt_token || !settings.session_id) return;
        // A reporting outage should not interrupt the telemetry connection.
        void fetch(apiUrl(`digital-twins/${encodeURIComponent(settings.session_id)}/receipt/`), {
            method: 'POST', credentials: 'omit', cache: 'no-store', keepalive: state === 'disconnected',
            headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + settings.receipt_token},
            body: JSON.stringify({device_id: device, state}),
        }).catch(() => {});
    };
    const expire = window.setTimeout(() => onFailure('This lab session has expired.'), remaining);
    signal.addEventListener('abort', () => {
        window.clearTimeout(expire);
        window.clearInterval(heartbeat);
        if (subscribed) receipt('disconnected');
        if (client.isConnected()) client.disconnect();
    }, {once: true});
    client.onConnectionLost = () => {
        if (!signal.aborted) onFailure('The connection to the lab closed. Rejoin if the session is still active.');
    };
    client.onMessageArrived = message => {
        if (signal.aborted || message.retained || !subscribed) return;
        const topic = message.destinationName;
        if (topic !== settings.topic_root && !topic.startsWith(settings.topic_root + '/')) return;
        received = true;
        const now = Date.now();
        if (now < nextPreview) return;
        nextPreview = now + 500;
        const bytes = message.payloadBytes;
        const payload = ArrayBuffer.isView(bytes) ? new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength) : new Uint8Array(bytes);
        const preview = new TextDecoder().decode(payload.subarray(0, 512)) + (payload.length > 512 ? '…' : '');
        onTelemetry({topic: topic.slice(settings.topic_root.length + 1), preview, time: new Date(now)});
    };
    client.connect({
        userName: settings.username, password: settings.password, useSSL: true, mqttVersion: 4,
        cleanSession: true, timeout: 12,
        onFailure: () => { if (!signal.aborted) onFailure('Could not connect to the lab broker. Check the headset connection and try again.'); },
        onSuccess: () => {
            if (signal.aborted) { client.disconnect(); return; }
            client.subscribe(filter, {
                qos: 0, timeout: 10,
                onFailure: () => { if (!signal.aborted) onFailure('The broker declined the lab subscription. Ask your instructor to check the session.'); },
                onSuccess: () => {
                    if (signal.aborted) return;
                    subscribed = true;
                    onReady();
                    receipt('connected');
                    heartbeat = window.setInterval(() => {
                        receipt(received ? 'received' : 'connected');
                        received = false;
                    }, 15_000);
                },
            });
        },
    });
}
