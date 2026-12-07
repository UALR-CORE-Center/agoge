import {afterEach, describe, expect, it, vi} from "vitest";
import {checksumLabFile} from "./lab-files-checksum";

describe("lab file preparation", () => {
    afterEach(() => vi.unstubAllGlobals());

    it("computes CRC32C in Cloud Storage byte order and reports preparation progress", async () => {
        vi.stubGlobal("Worker", undefined);
        const onProgress = vi.fn();

        await expect(checksumLabFile(new Blob(["123456789"]), {onProgress})).resolves.toBe("4waSgw==");
        expect(onProgress.mock.calls).toEqual([
            [{phase: "preparing", loaded: 0, total: 9}],
            [{phase: "preparing", loaded: 9, total: 9}],
        ]);
    });

    it("terminates checksum work immediately when the user pauses", async () => {
        const worker = {postMessage: vi.fn(), terminate: vi.fn()};
        vi.stubGlobal("Worker", class { constructor() { return worker; } });
        const abort = new AbortController();
        const file = new Blob(["123456789"]);
        const computation = checksumLabFile(file, {signal: abort.signal});

        expect(worker.postMessage).toHaveBeenCalledWith(file);
        abort.abort();

        await expect(computation).rejects.toMatchObject({name: "AbortError"});
        expect(worker.terminate).toHaveBeenCalledOnce();
    });
});
