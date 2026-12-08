import React, {FormEvent, useEffect, useRef, useState} from 'react';
import {connectHeadset, headsetId, joinHeadset, HeadsetJoinError, type Telemetry} from './headset';
import './join.css';

export default function DigitalTwinJoin() {
    const [code, setCode] = useState('');
    const [phase, setPhase] = useState<'idle' | 'joining' | 'connecting' | 'connected'>('idle');
    const [error, setError] = useState('');
    const [telemetry, setTelemetry] = useState<Telemetry | null>(null);
    const active = useRef<AbortController | null>(null);

    useEffect(() => {
        document.title = 'Join a digital twin · Agoge';
        const leave = () => {
            active.current?.abort();
            active.current = null;
            setPhase('idle');
            setCode('');
            setTelemetry(null);
        };
        window.addEventListener('pagehide', leave);
        return () => {
            window.removeEventListener('pagehide', leave);
            active.current?.abort();
        };
    }, []);

    const stop = () => {
        active.current?.abort();
        active.current = null;
        setTelemetry(null);
        setPhase('idle');
    };
    const join = async (event: FormEvent<HTMLFormElement>) => {
        event.preventDefault();
        if (active.current || !/^[0-9]{5}$/.test(code)) return;
        const attempt = new AbortController();
        active.current = attempt;
        setError('');
        setTelemetry(null);
        setPhase('joining');
        const fail = (reason: string) => {
            if (attempt.signal.aborted) return;
            stop();
            setError(reason);
        };
        try {
            const device = headsetId();
            const settings = await joinHeadset(code, device, attempt.signal);
            if (attempt.signal.aborted) return;
            setPhase('connecting');
            connectHeadset(settings, device, attempt.signal, () => setPhase('connected'), setTelemetry, fail);
        } catch (cause) {
            fail(cause instanceof HeadsetJoinError ? cause.message : 'Could not reach the lab. Check your connection and try again.');
        }
    };

    return <main className="twin-join">
        <div className="twin-join-panel">
            <img src={import.meta.env.BASE_URL + 'images/core-wordmark.png'} alt="CORE Center" width="144"/>
            <h1>Join a digital twin</h1>
            {phase === 'idle' ? <form onSubmit={join}>
                <label htmlFor="twin-code">Lab Connection ID</label>
                <p id="twin-code-help">Enter the five-digit code from your instructor.</p>
                <input id="twin-code" type="text" inputMode="numeric" pattern="[0-9]{5}" maxLength={5}
                    autoComplete="off" required aria-describedby="twin-code-help" value={code}
                    onChange={event => { setCode(event.target.value.replace(/[^0-9]/g, '')); setError(''); }}/>
                {error && <p role="alert">{error}</p>}
                <button type="submit" disabled={code.length !== 5}>Join</button>
            </form> : <>
                <p>Lab <strong>{code}</strong></p>
                <p role="status">{phase === 'joining' ? 'Joining lab…' : phase === 'connecting' ? 'Connecting to the broker…'
                    : telemetry ? 'Receiving live telemetry.' : 'Connected. Waiting for telemetry.'}</p>
                {telemetry && <details>
                    <summary>Latest telemetry</summary>
                    <p>{telemetry.topic} · <time dateTime={telemetry.time.toISOString()}>{telemetry.time.toLocaleTimeString()}</time></p>
                    <pre>{telemetry.preview}</pre>
                </details>}
                <button type="button" onClick={() => { stop(); setCode(''); }}>{phase === 'connected' ? 'Leave lab' : 'Cancel'}</button>
            </>}
        </div>
    </main>;
}
