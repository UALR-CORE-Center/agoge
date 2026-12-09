// @vitest-environment jsdom
// @vitest-environment-options {"url":"https://app.example.edu/ualr/digital-twins/join/"}
import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import DigitalTwinJoin from './DigitalTwinJoin';

const mqtt = vi.hoisted(() => ({
    connect: vi.fn(), subscribe: vi.fn(), disconnect: vi.fn(), isConnected: vi.fn(() => true),
    onConnectionLost: () => {}, onMessageArrived: (_message: unknown) => {},
}));
const Client = vi.hoisted(() => vi.fn(() => mqtt));
vi.mock('paho-mqtt', () => ({Client}));

const settings = {session_id: 's1', client_id: 'headset-1', topic_root: 'agoge/twin/site/s1',
    broker_url: 'wss://mqtt.example.edu/mqtt', expires_at: new Date(Date.now() + 3600_000).toISOString(),
    username: 'viewer', password: 'secret', receipt_token: 'receipt-only'};
const request = vi.fn();
beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal('fetch', request);
    request.mockResolvedValue({ok: true, json: async () => ({data: settings})});
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function submit() {
    fireEvent.change(screen.getByLabelText('Lab Connection ID'), {target: {value: '12345'}});
    fireEvent.click(screen.getByRole('button', {name: 'Join'}));
}

describe('Public digital twin headset join', () => {
    it('resolves the code on this site with no user token and only reports a connection after subscription', async () => {
        render(<DigitalTwinJoin/>);
        expect(request).not.toHaveBeenCalled();
        submit();
        await waitFor(() => expect(mqtt.connect).toHaveBeenCalledOnce());
        const [joinUrl, join] = request.mock.calls[0];
        expect(joinUrl).toMatch(/\/ualr\/digital-twins\/join\/$/);
        expect(join.credentials).toBe('omit');
        expect(join.headers).toEqual({'Content-Type': 'application/json'});
        const {device_id} = JSON.parse(join.body);
        expect(device_id).toMatch(/^[0-9a-f]{32}$/);
        expect(localStorage.getItem('agoge-digital-twin-headset:/ualr')).toBe(device_id);
        expect(JSON.parse(join.body).connection_id).toBe('12345');
        expect(Client).toHaveBeenCalledWith(settings.broker_url, settings.client_id);
        act(() => mqtt.connect.mock.calls[0][0].onSuccess());
        expect(mqtt.subscribe.mock.calls[0][0]).toBe(settings.topic_root + '/#');
        expect(request).toHaveBeenCalledTimes(1);
        act(() => mqtt.subscribe.mock.calls[0][1].onSuccess());
        expect(screen.getByRole('status').textContent).toContain('Waiting for telemetry');
        const [receiptUrl, receipt] = request.mock.calls[1];
        expect(receiptUrl).toMatch(/\/ualr\/digital-twins\/s1\/receipt\/$/);
        expect(receipt.headers.Authorization).toBe('Bearer receipt-only');
        expect(JSON.parse(receipt.body)).toEqual({device_id, state: 'connected'});
        act(() => mqtt.onMessageArrived({destinationName: settings.topic_root + '/state',
            payloadBytes: new TextEncoder().encode('current state'), retained: false}));
        expect(screen.getByText('current state')).toBeTruthy();
        fireEvent.click(screen.getByRole('button', {name: 'Leave lab'}));
        expect(JSON.parse(request.mock.lastCall![1].body).state).toBe('disconnected');
        expect(mqtt.disconnect).toHaveBeenCalledOnce();
        expect((screen.getByLabelText('Lab Connection ID') as HTMLInputElement).value).toBe('');
        expect(document.body.textContent).not.toContain('secret');
    });

    it.each([[404, 'This code is unavailable'], [422, 'This code is unavailable'], [429, 'Too many join attempts']])(
        'allows a fresh code entry after API status %i', async (status, expected) => {
            request.mockResolvedValue({ok: false, status});
            render(<DigitalTwinJoin/>); submit();
            expect((await screen.findByRole('alert')).textContent).toContain(expected);
            expect(Client).not.toHaveBeenCalled();
            expect(screen.getByRole('button', {name: 'Join'})).toBeTruthy();
        });

    it('explains an unavailable browser listener and never opens an insecure socket', async () => {
        request.mockResolvedValue({ok: true, json: async () => ({data: {...settings, broker_url: 'mqtts://mqtt.example.edu:8883'}})});
        render(<DigitalTwinJoin/>); submit();
        expect((await screen.findByRole('alert')).textContent).toContain('secure WebSocket');
        expect(Client).not.toHaveBeenCalled();
    });

    it('does not open a broker connection for a canceled HTTP join', async () => {
        let resolve: (response: unknown) => void;
        request.mockImplementation(() => new Promise(r => { resolve = r; }));
        render(<DigitalTwinJoin/>); submit();
        fireEvent.click(screen.getByRole('button', {name: 'Cancel'}));
        expect(request.mock.calls[0][1].signal.aborted).toBe(true);
        await act(async () => { resolve({ok: true, json: async () => ({data: settings})}); });
        expect(Client).not.toHaveBeenCalled();
    });
});
