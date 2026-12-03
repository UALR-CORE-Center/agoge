import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import HttpError from "../../components/Common/Errors/HttpError";
import {apiService} from "../api-request.service";
import {labFilesService} from "./lab-files.service";

vi.mock("../api-request.service", () => ({apiService: {post: vi.fn()}}));

const post = vi.mocked(apiService.post);
const path = "lab-files/file-id/uploads/";
const completePath = `${path}upload-id/complete/`;
const session = {
    upload_id: "upload-id",
    upload_url: "https://storage.googleapis.com/example/lab-files/file-id?upload_id=test-session",
};
const item = {id: "file-id", current_version: {id: session.upload_id, number: 1}};

describe("lab file publishing", () => {
    beforeEach(() => {post.mockReset();});
    afterEach(() => {vi.unstubAllGlobals();});

    it("retries a lost publish response for the same upload without uploading again", async () => {
        const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(new Response(null, {status: 200}));
        vi.stubGlobal("fetch", fetchMock);
        const error = new HttpError(503, "Temporarily unavailable");
        post.mockResolvedValueOnce(session).mockRejectedValueOnce(error)
            .mockRejectedValueOnce(error).mockRejectedValueOnce(error).mockResolvedValueOnce(item);
        const file = new File(["123456789"], "sample.img");

        await expect(labFilesService.uploadVersion(item.id, file, "")).rejects.toBe(error);
        await expect(labFilesService.uploadVersion(item.id, file, "")).resolves.toEqual(item);

        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(post.mock.calls).toEqual([
            [path, {filename: "sample.img", size: 9, crc32c: "4waSgw==", change_note: ""}],
            [completePath, {}],
            [completePath, {}],
            [completePath, {}],
            [completePath, {}],
        ]);
    });

    it("checks the active upload session before resuming a paused file", async () => {
        const abort = new AbortController();
        const fetchMock = vi.fn<typeof fetch>()
            .mockImplementationOnce(() => {
                abort.abort();
                return Promise.reject(abort.signal.reason);
            })
            .mockResolvedValueOnce(new Response(null, {status: 308, headers: {Range: "bytes=0-1"}}))
            .mockResolvedValueOnce(new Response(null, {status: 200}));
        vi.stubGlobal("fetch", fetchMock);
        post.mockResolvedValueOnce(session).mockResolvedValueOnce(item);
        const file = new File(["abcd"], "sample.img");

        await expect(labFilesService.uploadVersion(item.id, file, "", {signal: abort.signal}))
            .rejects.toMatchObject({name: "AbortError"});
        await expect(labFilesService.uploadVersion(item.id, file, "")).resolves.toEqual(item);

        expect(fetchMock.mock.calls.map(([, request]) => new Headers(request?.headers).get("Content-Range")))
            .toEqual(["bytes 0-3/4", "bytes */4", "bytes 2-3/4"]);
        expect(post.mock.calls.map(([endpoint]) => endpoint)).toEqual([path, completePath]);
    });

    it("surfaces a checkout conflict immediately without retrying publication", async () => {
        vi.stubGlobal("fetch", vi.fn<typeof fetch>().mockResolvedValueOnce(new Response(null, {status: 200})));
        const error = new HttpError(409, "The file is checked out by another instructor.");
        post.mockResolvedValueOnce(session).mockRejectedValueOnce(error);

        await expect(labFilesService.uploadVersion(item.id, new File(["data"], "sample.img"), "")).rejects.toBe(error);

        expect(post.mock.calls.map(([endpoint]) => endpoint)).toEqual([path, completePath]);
    });
});
