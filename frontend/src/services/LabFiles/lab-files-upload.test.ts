import {afterEach, describe, expect, it, vi} from "vitest";
import {checksumLabFile, sendLabFile} from "./lab-files-upload";

const uploadUrl = "https://storage.googleapis.com/example/lab-files/release-image?upload_id=test-session";
const eightMiB = 8 * 1024 * 1024;

function inProgress(lastByte?: number) {
    return new Response(null, {
        status: 308,
        headers: lastByte === undefined ? {} : {Range: `bytes=0-${lastByte}`},
    });
}

describe("lab file transfers", () => {
    afterEach(() => vi.unstubAllGlobals());

    it("encodes a CRC32C checksum in Cloud Storage's byte order", async () => {
        await expect(checksumLabFile(new Blob(["123456789"]))).resolves.toBe("4waSgw==");
    });

    it("uploads bounded chunks and reports acknowledged bytes", async () => {
        const fetchMock = vi.fn<typeof fetch>()
            .mockResolvedValueOnce(inProgress(eightMiB - 1))
            .mockResolvedValueOnce(new Response(null, {status: 200}));
        const onProgress = vi.fn();
        vi.stubGlobal("fetch", fetchMock);

        const file = new Blob([new Uint8Array(eightMiB + 12)]);
        await sendLabFile(file, uploadUrl, {onProgress});

        expect(fetchMock.mock.calls.map(([, request]) => ({
            bytes: (request?.body as Blob).size,
            range: new Headers(request?.headers).get("Content-Range"),
        }))).toEqual([
            {bytes: eightMiB, range: `bytes 0-${eightMiB - 1}/${file.size}`},
            {bytes: 12, range: `bytes ${eightMiB}-${file.size - 1}/${file.size}`},
        ]);
        expect(fetchMock.mock.calls[0][1]).toMatchObject({credentials: "omit", referrerPolicy: "no-referrer"});
        expect(onProgress.mock.calls.map(([progress]) => progress.loaded)).toEqual([0, eightMiB, file.size]);
    });

    it("queries the persisted offset after a dropped response", async () => {
        const file = new Blob(["abcd"]);
        const fetchMock = vi.fn<typeof fetch>()
            .mockRejectedValueOnce(new TypeError("Network error"))
            .mockResolvedValueOnce(inProgress(1))
            .mockResolvedValueOnce(new Response(null, {status: 201}));
        vi.stubGlobal("fetch", fetchMock);

        await sendLabFile(file, uploadUrl);

        expect(fetchMock.mock.calls.map(([, request]) => new Headers(request?.headers).get("Content-Range")))
            .toEqual(["bytes 0-3/4", "bytes */4", "bytes 2-3/4"]);
        expect((fetchMock.mock.calls[1][1]?.body as Blob).size).toBe(0);
    });

    it("recognizes completion when Cloud Storage accepted the final bytes before disconnecting", async () => {
        const fetchMock = vi.fn<typeof fetch>()
            .mockRejectedValueOnce(new TypeError("Network error"))
            .mockResolvedValueOnce(new Response(null, {status: 200}));
        vi.stubGlobal("fetch", fetchMock);

        await sendLabFile(new Blob(["abcd"]), uploadUrl);

        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(new Headers(fetchMock.mock.calls[1][1]?.headers).get("Content-Range")).toBe("bytes */4");
    });

    it("rejects an invalid range and prevents sending the file to another origin", async () => {
        const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(inProgress(4));
        vi.stubGlobal("fetch", fetchMock);

        const file = new Blob(["abcd"]);
        await expect(sendLabFile(file, "https://other.example/?upload_id=private")).rejects.toThrow("invalid upload session");
        expect(fetchMock).not.toHaveBeenCalled();
        await expect(sendLabFile(file, uploadUrl)).rejects.toThrow("unexpected upload range");
        expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it("stops the in-flight upload without issuing another request", async () => {
        const controller = new AbortController();
        const fetchMock = vi.fn<typeof fetch>().mockImplementationOnce((_, request) => new Promise((_, reject) => {
            request?.signal?.addEventListener("abort", () => reject(request.signal?.reason), {once: true});
        }));
        vi.stubGlobal("fetch", fetchMock);

        const upload = sendLabFile(new Blob(["abcd"]), uploadUrl, {signal: controller.signal});
        controller.abort();

        await expect(upload).rejects.toMatchObject({name: "AbortError"});
        expect(fetchMock).toHaveBeenCalledTimes(1);
    });
});
