import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import {LabFileUploadExpired, sendLabFile} from "./lab-files-upload";

const uploadUrl = "https://storage.googleapis.com/example/lab-files/release-image?upload_id=test-session";
const eightMiB = 8 * 1024 * 1024;

class UploadRequest {
    upload: {onprogress?: (event: {loaded: number}) => void} = {};
    onload?: () => void;
    onerror?: () => void;
    onabort?: () => void;
    status = 0;
    withCredentials = true;
    headers = new Headers();
    responseHeaders = new Headers();
    abort = vi.fn(() => this.onabort?.());

    constructor(private sendHandler: (request: UploadRequest, body: Blob) => void) {}

    open = vi.fn();
    setRequestHeader = (name: string, value: string) => this.headers.set(name, value);
    getResponseHeader = (name: string) => this.responseHeaders.get(name);
    send = (body: Blob) => this.sendHandler(this, body);

    respond(status: number, headers?: HeadersInit) {
        this.status = status;
        this.responseHeaders = new Headers(headers);
        this.onload?.();
    }

    inProgress(lastByte?: number) {
        this.respond(308, lastByte === undefined ? {} : {Range: `bytes=0-${lastByte}`});
    }
}

function mockTransport() {
    const send = vi.fn<(request: UploadRequest, body: Blob) => void>();
    vi.stubGlobal("XMLHttpRequest", class extends UploadRequest {
        constructor() { super(send); }
    });
    return send;
}

describe("lab file transfers", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        vi.stubGlobal("navigator", {onLine: true});
    });

    afterEach(() => {
        vi.unstubAllGlobals();
        vi.useRealTimers();
    });

    it("reports bytes sent separately from Cloud Storage confirmation", async () => {
        const send = mockTransport()
            .mockImplementationOnce((xhr) => {
                xhr.upload.onprogress?.({loaded: 1024});
                xhr.inProgress(eightMiB - 1);
            })
            .mockImplementationOnce(xhr => xhr.respond(201));
        const onProgress = vi.fn();

        const file = new Blob([new Uint8Array(eightMiB + 12)]);
        await sendLabFile(file, uploadUrl, {onProgress});

        expect(send.mock.calls.map(([xhr, body]) => ({
            bytes: body.size,
            range: xhr.headers.get("Content-Range"),
        }))).toEqual([
            {bytes: eightMiB, range: `bytes 0-${eightMiB - 1}/${file.size}`},
            {bytes: 12, range: `bytes ${eightMiB}-${file.size - 1}/${file.size}`},
        ]);
        const first = send.mock.calls[0][0];
        expect(first.open).toHaveBeenCalledWith("PUT", uploadUrl);
        expect(first.withCredentials).toBe(false);
        expect(onProgress.mock.calls.map(([progress]) => [progress.loaded, progress.sent])).toEqual([
            [0, 0], [0, 1024], [eightMiB, eightMiB], [file.size, file.size],
        ]);
    });

    it("keeps slow data that is still moving and sizes the next non-final chunk for the measured rate", async () => {
        const send = mockTransport()
            .mockImplementationOnce(() => {})
            .mockImplementation(xhr => {
                const rangeEnd = Number(xhr.headers.get("Content-Range")?.match(/-(\d+)\//)?.[1]);
                if (rangeEnd === 2 * eightMiB - 1) xhr.respond(201);
                else xhr.inProgress(rangeEnd);
            });
        const onProgress = vi.fn();
        const file = new Blob([new Uint8Array(2 * eightMiB)]);
        const upload = sendLabFile(file, uploadUrl, {onProgress});
        const first = send.mock.calls[0][0];

        for (let tick = 1; tick <= 11; tick++) {
            await vi.advanceTimersByTimeAsync(30_000);
            first.upload.onprogress?.({loaded: tick * 256 * 1024});
        }
        first.inProgress(eightMiB - 1);
        await upload;

        expect(first.abort).not.toHaveBeenCalled();
        expect(onProgress).toHaveBeenCalledWith(expect.objectContaining({loaded: 0, sent: 256 * 1024, bytesPerSecond: expect.any(Number)}));
        const [, smaller] = send.mock.calls[1];
        expect(smaller.size).toBeLessThan(eightMiB);
        expect(smaller.size % (256 * 1024)).toBe(0);
    });

    it("probes the saved range after inactivity and retries transient probe failures separately", async () => {
        const file = new Blob([new Uint8Array(eightMiB + 10)]);
        const send = mockTransport().mockImplementationOnce(() => {});
        for (let probe = 0; probe < 6; probe++) send.mockImplementationOnce(xhr => xhr.respond(503));
        send.mockImplementationOnce(xhr => xhr.inProgress(eightMiB - 1));
        send.mockImplementationOnce(xhr => xhr.respond(201));
        const onProgress = vi.fn();

        const upload = sendLabFile(file, uploadUrl, {onProgress});
        await vi.runAllTimersAsync();
        await upload;

        expect(send.mock.calls[0][0].abort).toHaveBeenCalledOnce();
        expect(send.mock.calls.slice(1, -1).every(([xhr, body]) =>
            body.size === 0 && xhr.headers.get("Content-Range") === `bytes */${file.size}`)).toBe(true);
        expect(send.mock.calls.at(-1)?.[1].size).toBe(10);
        expect(onProgress).toHaveBeenCalledWith(expect.objectContaining({phase: "retrying", message: expect.stringContaining("stopped responding")}));
    });

    it("pauses offline, then probes before resuming a partially acknowledged upload", async () => {
        const navigation = {onLine: false};
        const networkEvents = new EventTarget();
        vi.stubGlobal("navigator", navigation);
        vi.stubGlobal("window", networkEvents);
        const send = mockTransport()
            .mockImplementationOnce(xhr => xhr.inProgress(1))
            .mockImplementationOnce(xhr => xhr.respond(201));
        const onProgress = vi.fn();
        const upload = sendLabFile(new Blob(["abcd"]), uploadUrl, {onProgress}, true);
        expect(onProgress).toHaveBeenCalledWith(expect.objectContaining({phase: "offline", loaded: 0}));
        expect(send).not.toHaveBeenCalled();

        navigation.onLine = true;
        networkEvents.dispatchEvent(new Event("online"));
        await upload;
        expect(send.mock.calls.map(([xhr]) => xhr.headers.get("Content-Range"))).toEqual(["bytes */4", "bytes 2-3/4"]);
    });

    it("honors throttling and recognizes a final chunk already saved before its response was lost", async () => {
        let throttledAt = 0;
        const send = mockTransport()
            .mockImplementationOnce(xhr => xhr.onerror?.())
            .mockImplementationOnce(xhr => {
                throttledAt = Date.now();
                xhr.respond(429, {"Retry-After": "3"});
            })
            .mockImplementationOnce(xhr => xhr.respond(200));
        const onProgress = vi.fn();
        const upload = sendLabFile(new Blob(["abcd"]), uploadUrl, {onProgress});
        await vi.runAllTimersAsync();
        await upload;

        expect(send.mock.calls.map(([xhr]) => xhr.headers.get("Content-Range"))).toEqual([
            "bytes 0-3/4", "bytes */4", "bytes */4",
        ]);
        const throttling = onProgress.mock.calls.map(([event]) => event).find(event => event.message?.includes("HTTP 429"));
        expect(throttling.phase).toBe("retrying");
        expect(throttling.retryAt).toBe(throttledAt + 3_000);
    });

    it("publishes a multi-GiB upload through Agoge when the browser loses its final response", async () => {
        const part = new Blob([new Uint8Array(eightMiB)]);
        const file = new Blob(Array(358).fill(part));
        const offset = file.size - 5 * 1024 * 1024;
        const send = mockTransport()
            .mockImplementationOnce(xhr => xhr.inProgress(offset - 1))
            .mockImplementationOnce((xhr, body) => xhr.upload.onprogress?.({loaded: body.size}));
        const finishIfStored = vi.fn().mockResolvedValue({id: "published"});
        const onProgress = vi.fn();
        const upload = sendLabFile(file, uploadUrl, {finishIfStored, onProgress}, true, offset);
        await vi.advanceTimersByTimeAsync(90_000);
        const [finalRequest, finalBody] = send.mock.calls[1];
        expect(finalRequest.headers.get("Content-Range")).toBe(`bytes ${offset}-${file.size - 1}/${file.size}`);
        expect(finalBody.size).toBe(file.size - offset);
        expect(finalRequest.abort).not.toHaveBeenCalled();
        expect(finishIfStored).not.toHaveBeenCalled();

        finalRequest.onerror?.();
        await expect(upload).resolves.toEqual({id: "published"});
        expect(finishIfStored).toHaveBeenCalledOnce();
        expect(send).toHaveBeenCalledTimes(2);
        expect(onProgress).toHaveBeenLastCalledWith(expect.objectContaining({phase: "verifying", loaded: offset}));
    });

    it("resumes only missing bytes when the final request fails and Agoge finds no object yet", async () => {
        const send = mockTransport()
            .mockImplementationOnce(xhr => xhr.onerror?.())
            .mockImplementationOnce(xhr => xhr.inProgress(1))
            .mockImplementationOnce(xhr => xhr.respond(201));
        const finishIfStored = vi.fn().mockResolvedValue(undefined);
        const upload = sendLabFile(new Blob(["abcd"]), uploadUrl, {finishIfStored});
        await vi.runAllTimersAsync();
        await upload;
        expect(finishIfStored).toHaveBeenCalledOnce();
        expect(send.mock.calls.map(([xhr]) => xhr.headers.get("Content-Range"))).toEqual([
            "bytes 0-3/4", "bytes */4", "bytes 2-3/4",
        ]);
    });

    it("checks the object before abandoning an expired resumed session", async () => {
        const send = mockTransport().mockImplementationOnce(xhr => xhr.respond(410));
        const finishIfStored = vi.fn().mockResolvedValue({id: "published"});
        await expect(sendLabFile(new Blob(["abcd"]), uploadUrl, {finishIfStored}, true, 2))
            .resolves.toEqual({id: "published"});
        expect(send.mock.calls[0][1].size).toBe(0);
        expect(finishIfStored).toHaveBeenCalledWith(expect.objectContaining({code: "expired"}));
    });

    it("retains the last confirmed offset while checking a resumed session", async () => {
        const send = mockTransport().mockImplementationOnce(xhr => xhr.inProgress());
        const onProgress = vi.fn();

        await expect(sendLabFile(new Blob(["abcd"]), uploadUrl, {onProgress}, true, 2))
            .rejects.toMatchObject({code: "acknowledgment"});

        expect(send.mock.calls[0][0].headers.get("Content-Range")).toBe("bytes */4");
        expect(onProgress).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({phase: "checking", loaded: 2}));
    });

    it("stops the retry countdown when the browser goes offline", async () => {
        const navigation = {onLine: true};
        const networkEvents = new EventTarget();
        vi.stubGlobal("navigator", navigation);
        vi.stubGlobal("window", networkEvents);
        const send = mockTransport()
            .mockImplementationOnce(xhr => xhr.onerror?.())
            .mockImplementationOnce(xhr => xhr.respond(201));
        const onProgress = vi.fn();
        const upload = sendLabFile(new Blob(["abcd"]), uploadUrl, {onProgress});
        await vi.advanceTimersByTimeAsync(0);
        navigation.onLine = false;
        networkEvents.dispatchEvent(new Event("offline"));
        await vi.advanceTimersByTimeAsync(0);

        expect(onProgress.mock.calls.at(-1)?.[0].phase).toBe("offline");
        expect(send).toHaveBeenCalledTimes(1);
        navigation.onLine = true;
        networkEvents.dispatchEvent(new Event("online"));
        await upload;
        expect(send.mock.calls[1][0].headers.get("Content-Range")).toBe("bytes */4");
    });

    it("reports acknowledgment failure when storage never confirms bytes and shrinks the data requests", async () => {
        const send = mockTransport().mockImplementation(xhr => xhr.inProgress());
        const file = new Blob([new Uint8Array(eightMiB + 10)]);
        const upload = sendLabFile(file, uploadUrl);
        const rejection = expect(upload).rejects.toMatchObject({code: "acknowledgment", status: 308});
        await vi.runAllTimersAsync();
        await rejection;

        const chunkSizes = send.mock.calls.map(([, body]) => body.size).filter(size => size > 0);
        expect(chunkSizes).toEqual([8, 4, 2, 1, 0.5, 0.25].map(mib => mib * 1024 * 1024));
    });

    it("rejects an invalid range and prevents sending the file to another origin", async () => {
        const send = mockTransport().mockImplementationOnce(xhr => xhr.inProgress(4));
        const file = new Blob(["abcd"]);
        await expect(sendLabFile(file, "https://other.example/?upload_id=private")).rejects.toMatchObject({code: "session"});
        expect(send).not.toHaveBeenCalled();
        await expect(sendLabFile(file, uploadUrl)).rejects.toMatchObject({code: "acknowledgment"});
        expect(send).toHaveBeenCalledTimes(1);
    });

    it("requires a new session when Cloud Storage says the session expired", async () => {
        mockTransport().mockImplementationOnce(xhr => xhr.respond(410));
        await expect(sendLabFile(new Blob(["abcd"]), uploadUrl)).rejects.toBeInstanceOf(LabFileUploadExpired);
    });

    it("cancels an in-flight request without retrying", async () => {
        const controller = new AbortController();
        const send = mockTransport().mockImplementationOnce(() => {});
        const upload = sendLabFile(new Blob(["abcd"]), uploadUrl, {signal: controller.signal});
        controller.abort();

        await expect(upload).rejects.toMatchObject({name: "AbortError"});
        expect(send.mock.calls[0][0].abort).toHaveBeenCalledOnce();
        expect(send).toHaveBeenCalledTimes(1);
    });

    it("cancels a paused offline upload without sending new bytes on reconnect", async () => {
        vi.stubGlobal("navigator", {onLine: false});
        const networkEvents = new EventTarget();
        vi.stubGlobal("window", networkEvents);
        const send = mockTransport();
        const controller = new AbortController();
        const upload = sendLabFile(new Blob(["abcd"]), uploadUrl, {signal: controller.signal});
        controller.abort();
        networkEvents.dispatchEvent(new Event("online"));

        await expect(upload).rejects.toMatchObject({name: "AbortError"});
        expect(send).not.toHaveBeenCalled();
    });
});
