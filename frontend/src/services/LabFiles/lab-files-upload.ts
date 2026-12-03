export interface LabFileUploadProgress {
    phase: "preparing" | "uploading" | "verifying";
    loaded: number;
    total: number;
}

export interface LabFileUploadOptions {
    signal?: AbortSignal;
    onProgress?: (progress: LabFileUploadProgress) => void;
}

export class LabFileUploadExpired extends Error {
    constructor() {
        super("The upload session expired. Start the upload again.");
    }
}

// Cloud Storage requires non-final upload chunks to be multiples of 256 KiB.
const chunkSize = 8 * 1024 * 1024;
const requestTimeoutMs = 5 * 60 * 1000;
const maxRequestsWithoutProgress = 6;
const crcTable = Uint32Array.from({length: 256}, (_, byte) => {
    let crc = byte;
    for (let bit = 0; bit < 8; bit += 1) {
        crc = (crc >>> 1) ^ ((crc & 1) ? 0x82f63b78 : 0);
    }
    return crc;
});

export async function checksumLabFile(blob: Blob, {signal, onProgress}: LabFileUploadOptions = {}): Promise<string> {
    signal?.throwIfAborted();
    let crc = 0xffffffff;
    onProgress?.({phase: "preparing", loaded: 0, total: blob.size});
    for (let offset = 0; offset < blob.size; offset += chunkSize) {
        const end = Math.min(offset + chunkSize, blob.size);
        const bytes = new Uint8Array(await blob.slice(offset, end).arrayBuffer());
        signal?.throwIfAborted();
        for (const byte of bytes) {
            crc = crcTable[(crc ^ byte) & 0xff] ^ (crc >>> 8);
        }
        onProgress?.({phase: "preparing", loaded: end, total: blob.size});
    }

    const checksum = new Uint8Array(4);
    new DataView(checksum.buffer).setUint32(0, (crc ^ 0xffffffff) >>> 0);
    return btoa(String.fromCharCode(...checksum));
}

function validateSessionUrl(value: string): URL {
    let url: URL;
    try {
        url = new URL(value);
    } catch {
        throw new Error("Cloud Storage returned an invalid upload session.");
    }
    if (url.origin !== "https://storage.googleapis.com" || url.username || url.password) {
        throw new Error("Cloud Storage returned an invalid upload session.");
    }
    return url;
}

async function putUploadRange(
    url: URL, range: string, body: Blob, signal?: AbortSignal,
): Promise<Response | null> {
    signal?.throwIfAborted();
    const request = new AbortController();
    const abort = () => request.abort();
    signal?.addEventListener("abort", abort, {once: true});
    const timeout = setTimeout(abort, requestTimeoutMs);
    try {
        const response = await fetch(url, {
            method: "PUT",
            headers: {"Content-Range": range},
            body,
            signal: request.signal,
            credentials: "omit",
            referrerPolicy: "no-referrer",
        });
        return [408, 429].includes(response.status) || response.status >= 500 ? null : response;
    } catch {
        signal?.throwIfAborted();
        // Treat a dropped response as ambiguous and query the stored byte range.
        return null;
    } finally {
        clearTimeout(timeout);
        signal?.removeEventListener("abort", abort);
    }
}

function confirmedOffset(response: Response, previous: number, attempted: number): number {
    const range = response.headers.get("Range");
    const match = range?.match(/^bytes=0-(\d+)$/i);
    const received = range === null ? 0 : Number(match?.[1]) + 1;
    if (!Number.isSafeInteger(received) || received < previous || received > attempted) {
        throw new Error("Cloud Storage returned an unexpected upload range. Try the upload again.");
    }
    return received;
}

export function retryDelay(attempt: number, signal?: AbortSignal): Promise<void> {
    signal?.throwIfAborted();
    return new Promise((resolve, reject) => {
        const abort = () => {
            clearTimeout(timer);
            reject(signal?.reason);
        };
        const timer = setTimeout(() => {
            signal?.removeEventListener("abort", abort);
            resolve();
        }, Math.min(250 * 2 ** (attempt - 1), 4000));
        signal?.addEventListener("abort", abort, {once: true});
    });
}

export async function sendLabFile(
    blob: Blob, uploadUrl: string, {signal, onProgress}: LabFileUploadOptions = {}, resume = false,
): Promise<void> {
    signal?.throwIfAborted();
    const url = validateSessionUrl(uploadUrl);
    let offset = 0;
    let attempted = resume ? blob.size : 0;
    let probe = resume;
    let requestsWithoutProgress = 0;
    onProgress?.({phase: "uploading", loaded: 0, total: blob.size});

    for (;;) {
        const end = Math.min(offset + chunkSize, blob.size);
        if (!probe) {
            attempted = end;
        }
        const range = probe ? `bytes */${blob.size}` : `bytes ${offset}-${end - 1}/${blob.size}`;
        const body = probe ? new Blob() : blob.slice(offset, end);
        const response = await putUploadRange(url, range, body, signal);
        signal?.throwIfAborted();

        if (response?.status === 200 || response?.status === 201) {
            if (attempted !== blob.size) {
                throw new Error("Cloud Storage ended the session before the entire file was uploaded. Try the upload again.");
            }
            onProgress?.({phase: "uploading", loaded: blob.size, total: blob.size});
            return;
        }
        if (response && response.status !== 308) {
            if (response.status === 404 || response.status === 410) {
                throw new LabFileUploadExpired();
            }
            throw new Error(`Cloud Storage could not accept the upload (HTTP ${response.status}).`);
        }

        const received = response ? confirmedOffset(response, offset, attempted) : offset;
        const advanced = received > offset;
        if (advanced) {
            offset = received;
            onProgress?.({phase: "uploading", loaded: offset, total: blob.size});
            requestsWithoutProgress = 0;
        } else {
            requestsWithoutProgress += 1;
            if (requestsWithoutProgress === maxRequestsWithoutProgress) {
                throw new Error("The upload stopped making progress. Check your connection and try again.");
            }
            await retryDelay(requestsWithoutProgress, signal);
        }
        // Resolve an ambiguous write before sending more data. A status response
        // that confirms no changes allows the same byte range to be sent again.
        probe = !response || offset === blob.size || (!probe && !advanced);
    }
}
