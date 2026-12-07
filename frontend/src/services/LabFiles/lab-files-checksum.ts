import {computeLabFileChecksum, type LabFileChecksumResult} from "./lab-files-crc32c";
import type {LabFileUploadOptions} from "./lab-files-upload";

const readError = "The browser could not read the selected file. Check that it is available on your device and select it again.";

function checksumInWorker(
    blob: Blob, report: (loaded: number) => void, signal?: AbortSignal,
): Promise<string | undefined> {
    signal?.throwIfAborted();
    if (typeof Worker === "undefined") return Promise.resolve(undefined);

    let worker: Worker;
    try {
        worker = new Worker(new URL("./lab-files-checksum.worker.ts", import.meta.url), {type: "module"});
    } catch {
        return Promise.resolve(undefined);
    }

    return new Promise((resolve, reject) => {
        const cleanup = () => {
            signal?.removeEventListener("abort", abort);
            worker.terminate();
        };
        const abort = () => {
            cleanup();
            reject(signal?.reason);
        };
        worker.onmessage = ({data}: MessageEvent<LabFileChecksumResult>) => {
            if (data.type === "progress") {
                report(data.loaded);
                return;
            }
            cleanup();
            if (data.type === "complete") resolve(data.checksum);
            else reject(new Error(readError));
        };
        worker.onerror = event => {
            event.preventDefault();
            cleanup();
            resolve(undefined);
        };
        signal?.addEventListener("abort", abort, {once: true});
        try {
            worker.postMessage(blob);
        } catch {
            cleanup();
            resolve(undefined);
        }
    });
}

export async function checksumLabFile(blob: Blob, {signal, onProgress}: LabFileUploadOptions = {}): Promise<string> {
    signal?.throwIfAborted();
    let reported = 0;
    const report = (loaded: number) => {
        if (loaded <= reported) return;
        reported = loaded;
        onProgress?.({phase: "preparing", loaded, total: blob.size});
    };
    onProgress?.({phase: "preparing", loaded: 0, total: blob.size});
    const checksum = await checksumInWorker(blob, report, signal);
    signal?.throwIfAborted();
    if (checksum !== undefined) return checksum;
    try {
        return await computeLabFileChecksum(blob, report, signal);
    } catch {
        signal?.throwIfAborted();
        throw new Error(readError);
    }
}
