export interface LabFileUploadProgress {
    phase: "preparing" | "starting" | "uploading" | "checking" | "retrying" | "offline" | "verifying";
    loaded: number;
    total: number;
    sent?: number;
    bytesPerSecond?: number;
    retryAt?: number;
    message?: string;
}

export interface LabFileUploadOptions {
    signal?: AbortSignal;
    onProgress?: (progress: LabFileUploadProgress) => void;
}

type UploadErrorCode = "session" | "network" | "inactivity" | "http" | "acknowledgment" | "expired";

export class LabFileUploadError extends Error {
    constructor(readonly code: UploadErrorCode, message: string, readonly status?: number) {
        super(message);
        this.name = "LabFileUploadError";
    }
}

export class LabFileUploadExpired extends LabFileUploadError {
    constructor(status?: number) {
        super("expired", "The Cloud Storage upload session expired. Start the upload again.", status);
    }
}

// Non-final Cloud Storage chunks must have a size that is a multiple of 256 KiB.
const chunkAlignment = 256 * 1024;
const largestChunk = 8 * 1024 * 1024;
const targetChunkSeconds = 20;
const inactivityMs = 45_000;
const finalResponseMs = 2 * 60_000;
const recoveryWindowMs = 10 * 60_000;
const maxChunkFailures = 6;
const maxProbeFailures = 10;

function validateSessionUrl(value: string): string {
    let url: URL;
    try {
        url = new URL(value);
    } catch {
        throw new LabFileUploadError("session", "Cloud Storage returned an invalid upload session.");
    }
    if (url.origin !== "https://storage.googleapis.com" || url.username || url.password) {
        throw new LabFileUploadError("session", "Cloud Storage returned an invalid upload session.");
    }
    return url.href;
}

type StorageResponse = {status: number; range: string | null; retryAfter: string | null};
type TransferResult = StorageResponse | LabFileUploadError;

function networkFailure(): LabFileUploadError {
    return new LabFileUploadError("network", "The browser did not receive a response from Cloud Storage.");
}

function putUploadRange(
    url: string,
    range: string,
    body: Blob,
    signal?: AbortSignal,
    onSent?: (bytes: number) => void,
    finalChunk = false,
): Promise<TransferResult> {
    signal?.throwIfAborted();
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        let settled = false;
        let timer: ReturnType<typeof setTimeout>;
        let sent = 0;
        const cleanUp = () => {
            settled = true;
            clearTimeout(timer);
            signal?.removeEventListener("abort", cancel);
            globalThis.window?.removeEventListener("offline", offline);
        };
        const finish = (result: TransferResult) => {
            if (settled) return;
            cleanUp();
            resolve(result);
        };
        const cancel = () => {
            cleanUp();
            reject(signal?.reason);
            xhr.abort();
        };
        const offline = () => {
            finish(networkFailure());
            xhr.abort();
        };
        const resetInactivity = () => {
            clearTimeout(timer);
            timer = setTimeout(() => {
                finish(new LabFileUploadError("inactivity", "Cloud Storage stopped responding to the upload."));
                xhr.abort();
            }, finalChunk && sent === body.size ? finalResponseMs : inactivityMs);
        };

        try {
            if (onSent) {
                xhr.upload.onprogress = event => {
                    if (settled) return;
                    const uploaded = Math.min(event.loaded, body.size);
                    if (uploaded <= sent) return;
                    sent = uploaded;
                    resetInactivity();
                    onSent(sent);
                };
            }
            xhr.open("PUT", url);
            xhr.withCredentials = false;
            xhr.setRequestHeader("Content-Range", range);
            xhr.onload = () => finish(xhr.status ? {
                status: xhr.status,
                range: xhr.getResponseHeader("Range"),
                retryAfter: xhr.getResponseHeader("Retry-After"),
            } : networkFailure());
            xhr.onerror = xhr.onabort = () => finish(networkFailure());
            signal?.addEventListener("abort", cancel, {once: true});
            globalThis.window?.addEventListener("offline", offline, {once: true});
            resetInactivity();
            xhr.send(body);
        } catch {
            finish(networkFailure());
        }
    });
}

function confirmedOffset(response: StorageResponse, previous: number, attempted: number): number | undefined {
    const match = response.range?.match(/^bytes=0-(\d+)$/i);
    const received = response.range === null ? 0 : Number(match?.[1]) + 1;
    if (Number.isSafeInteger(received) && received >= previous && received <= attempted) return received;
}

function backoffMs(attempt: number): number {
    // Bounded exponential backoff with jitter so interrupted transfers do not all resume together.
    return Math.round(Math.min(1_000 * 2 ** (attempt - 1), 45_000) * (0.75 + Math.random() * 0.25));
}

function waitDelay(delayMs: number, signal?: AbortSignal, stopWhenOffline = false): Promise<void> {
    signal?.throwIfAborted();
    return new Promise((resolve, reject) => {
        const cleanup = () => {
            clearTimeout(timer);
            signal?.removeEventListener("abort", cancel);
            if (stopWhenOffline) globalThis.window?.removeEventListener("offline", finish);
        };
        const cancel = () => {
            cleanup();
            reject(signal?.reason);
        };
        const finish = () => {
            cleanup();
            resolve();
        };
        const timer = setTimeout(finish, delayMs);
        signal?.addEventListener("abort", cancel, {once: true});
        if (stopWhenOffline) globalThis.window?.addEventListener("offline", finish, {once: true});
    });
}

export function retryDelay(attempt: number, signal?: AbortSignal): Promise<void> {
    return waitDelay(backoffMs(attempt), signal);
}

function browserOnline(): boolean {
    return globalThis.navigator?.onLine !== false;
}

function waitForOnline(timeLeftMs: number, signal?: AbortSignal): Promise<void> {
    signal?.throwIfAborted();
    return new Promise((resolve, reject) => {
        const cleanup = () => {
            clearTimeout(timer);
            signal?.removeEventListener("abort", cancel);
            globalThis.window?.removeEventListener("online", reconnect);
        };
        const reconnect = () => {
            cleanup();
            resolve();
        };
        const cancel = () => {
            cleanup();
            reject(signal?.reason);
        };
        const timer = setTimeout(() => {
            cleanup();
            reject(new LabFileUploadError("network", "The browser stayed offline. Retry when your connection returns to continue the upload."));
        }, timeLeftMs);
        signal?.addEventListener("abort", cancel, {once: true});
        globalThis.window?.addEventListener("online", reconnect, {once: true});
        if (browserOnline()) reconnect();
    });
}

function retryAfterMs(header: string | null): number {
    if (!header) return 0;
    return /^\d+$/.test(header) ? Number(header) * 1_000 : Math.max(0, Date.parse(header) - Date.now()) || 0;
}

function storageRejection(status: number): LabFileUploadError {
    if (status === 404 || status === 410) return new LabFileUploadExpired(status);
    if (status === 408) {
        return new LabFileUploadError("http", "Cloud Storage timed out while receiving the request (HTTP 408).", status);
    }
    if (status === 429) {
        return new LabFileUploadError("http", "Cloud Storage is limiting upload requests (HTTP 429).", status);
    }
    if (status >= 500) {
        return new LabFileUploadError("http", `Cloud Storage temporarily failed to accept the upload (HTTP ${status}).`, status);
    }
    return new LabFileUploadError("http", `Cloud Storage could not accept the upload (HTTP ${status}).`, status);
}

function chunkSizeForRate(bytesPerSecond: number): number {
    const aligned = Math.floor(bytesPerSecond * targetChunkSeconds / chunkAlignment) * chunkAlignment;
    return Math.min(largestChunk, Math.max(chunkAlignment, aligned));
}

interface TransferOptions<T> extends LabFileUploadOptions {
    finishIfStored?: (transferError: LabFileUploadError) => Promise<T | undefined>;
}

export async function sendLabFile<T = never>(
    blob: Blob,
    uploadUrl: string,
    {signal, onProgress, finishIfStored}: TransferOptions<T> = {},
    resume = false,
    lastConfirmed = 0,
): Promise<T | undefined> {
    signal?.throwIfAborted();
    const url = validateSessionUrl(uploadUrl);
    let offset = resume ? lastConfirmed : 0;
    let attempted = resume ? blob.size : 0;
    let probe = resume;
    let chunkSize = largestChunk;
    let chunkFailures = 0;
    let probeFailures = 0;
    let recoveryDeadline: number | undefined;
    let bytesPerSecond: number | undefined;
    const report = (phase: LabFileUploadProgress["phase"], extra: Partial<LabFileUploadProgress> = {}) => {
        onProgress?.({phase, loaded: offset, total: blob.size, ...extra});
    };

    for (;;) {
        signal?.throwIfAborted();
        if (!browserOnline()) {
            recoveryDeadline ??= Date.now() + recoveryWindowMs;
            report("offline", {message: "Your browser reports it is offline. The upload will resume when the connection returns."});
            await waitForOnline(Math.max(0, recoveryDeadline - Date.now()), signal);
            probe = true;
        }

        const end = Math.min(offset + chunkSize, blob.size);
        if (!probe) attempted = end;
        const range = probe ? `bytes */${blob.size}` : `bytes ${offset}-${end - 1}/${blob.size}`;
        const body = probe ? new Blob() : blob.slice(offset, end);
        const started = Date.now();
        report(probe ? "checking" : "uploading", {sent: offset});
        const response = await putUploadRange(url, range, body, signal, probe ? undefined : sent => {
            const elapsedSeconds = (Date.now() - started) / 1_000;
            report("uploading", {
                sent: offset + sent,
                bytesPerSecond: elapsedSeconds >= 0.25 ? sent / elapsedSeconds : bytesPerSecond,
                message: offset + sent === blob.size ? "Waiting for Cloud Storage to confirm the final chunk." : undefined,
            });
        }, !probe && end === blob.size);
        signal?.throwIfAborted();

        let error: LabFileUploadError;
        let retryAfter = 0;
        let retryable = true;
        const received = !(response instanceof LabFileUploadError) && response.status === 308
            ? confirmedOffset(response, offset, attempted) : undefined;
        if (response instanceof LabFileUploadError) {
            error = response;
        } else if (response.status === 200 || response.status === 201) {
            if (attempted !== blob.size) {
                throw new LabFileUploadError("acknowledgment", "Cloud Storage ended the session before confirming the entire file.", response.status);
            }
            offset = blob.size;
            report("uploading", {sent: offset});
            return;
        } else if (received !== undefined) {
            const advanced = received > offset;
            if (advanced) {
                const seconds = (Date.now() - started) / 1_000;
                if (!probe && seconds >= 1) {
                    bytesPerSecond = (received - offset) / seconds;
                    chunkSize = chunkSizeForRate(bytesPerSecond);
                }
                offset = received;
                chunkFailures = probeFailures = 0;
                recoveryDeadline = undefined;
            }
            if (offset < blob.size && (advanced || probe)) {
                probeFailures = 0;
                probe = false;
                continue;
            }
            error = new LabFileUploadError("acknowledgment", "Cloud Storage has not confirmed more upload progress. If this repeats, check the site's browser upload configuration.", response.status);
        } else if (response.status === 308) {
            retryable = false;
            error = new LabFileUploadError(
                "acknowledgment",
                "The browser could not read a valid saved upload range from Cloud Storage. Check the site's browser upload configuration and retry.",
                response.status,
            );
        } else {
            error = storageRejection(response.status);
            retryable = response.status === 408 || response.status === 429 || (response.status >= 500 && response.status < 600);
            retryAfter = retryAfterMs(response.retryAfter);
        }

        // The final PUT can commit even when its acknowledgment and subsequent session probes fail.
        if (attempted === blob.size && finishIfStored && (browserOnline() || !retryable)) {
            report("verifying", {message: "Agoge is checking the stored file's size and checksum before publishing."});
            const published = await finishIfStored(error);
            if (published !== undefined) return published;
        }
        if (!retryable) throw error;

        recoveryDeadline ??= Date.now() + recoveryWindowMs;
        const attempt = probe ? ++probeFailures : ++chunkFailures;
        const limit = probe ? maxProbeFailures : maxChunkFailures;
        const remainingMs = recoveryDeadline - Date.now();
        const delay = Math.max(backoffMs(attempt), retryAfter);
        if (attempt >= limit || delay >= remainingMs) throw error;
        if (!probe) chunkSize = Math.max(chunkAlignment, Math.floor(chunkSize / 2 / chunkAlignment) * chunkAlignment);
        // An unacknowledged write may have reached storage. Check the saved range before sending more bytes.
        probe = true;
        if (browserOnline()) {
            report("retrying", {retryAt: Date.now() + delay, message: error.message});
            await waitDelay(delay, signal, retryAfter === 0);
        }
    }
}
