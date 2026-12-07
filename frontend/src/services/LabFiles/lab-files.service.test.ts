import {beforeEach, describe, expect, it, vi} from "vitest";
import HttpError from "../../components/Common/Errors/HttpError";
import {apiService} from "../api-request.service";
import {labFilesService} from "./lab-files.service";
import {LabFileUploadError, LabFileUploadExpired, retryDelay, sendLabFile} from "./lab-files-upload";

vi.mock("../api-request.service", () => ({apiService: {post: vi.fn()}}));
vi.mock("./lab-files-upload", async importOriginal => ({
    ...await importOriginal<typeof import("./lab-files-upload")>(),
    sendLabFile: vi.fn(),
    retryDelay: vi.fn(),
}));

const post = vi.mocked(apiService.post);
const transfer = vi.mocked(sendLabFile);
const delay = vi.mocked(retryDelay);
const path = "lab-files/file-id/uploads/";
const completePath = `${path}upload-id/complete/`;
const session = {
    upload_id: "upload-id",
    upload_url: "https://storage.googleapis.com/example/lab-files/file-id?upload_id=test-session",
};
const item = {id: "file-id", current_version: {id: session.upload_id, number: 1}};

describe("lab file publishing", () => {
    beforeEach(() => {
        post.mockReset();
        transfer.mockReset();
        transfer.mockResolvedValue(undefined);
        delay.mockReset();
        delay.mockResolvedValue(undefined);
    });

    it.each([
        new HttpError(503, "Temporarily unavailable"),
        new HttpError(409, "Upload incomplete", "lab_file_upload_incomplete"),
    ])("retries verification after HTTP $status for the same upload without uploading again", async error => {
        post.mockResolvedValueOnce(session).mockRejectedValueOnce(error)
            .mockRejectedValueOnce(error).mockRejectedValueOnce(error).mockResolvedValueOnce(item);
        const file = new File(["123456789"], "sample.img");
        const onProgress = vi.fn();

        await expect(labFilesService.uploadVersion(item.id, file, "", {onProgress}))
            .rejects.toMatchObject({code: "lab_file_verify_retry", status: error.status});
        await expect(labFilesService.uploadVersion(item.id, file, "")).resolves.toEqual(item);

        expect(transfer).toHaveBeenCalledTimes(1);
        expect(onProgress).toHaveBeenCalledWith(expect.objectContaining({phase: "starting"}));
        expect(onProgress).toHaveBeenCalledWith(expect.objectContaining({phase: "verifying", message: expect.stringContaining("3 of 3")}));
        expect(post.mock.calls.map(([endpoint, body]) => [endpoint, body])).toEqual([
            [path, {filename: "sample.img", size: 9, crc32c: "4waSgw==", change_note: ""}],
            [completePath, {}],
            [completePath, {}],
            [completePath, {}],
            [completePath, {}],
        ]);
    });

    it("checks the active upload session before resuming a paused file", async () => {
        const abort = new AbortController();
        transfer.mockImplementationOnce((_file, _url, options) => {
            options?.onProgress?.({phase: "uploading", loaded: 2, total: 4});
            abort.abort();
            return Promise.reject(abort.signal.reason);
        });
        post.mockResolvedValueOnce(session).mockResolvedValueOnce(item);
        const file = new File(["abcd"], "sample.img");

        await expect(labFilesService.uploadVersion(item.id, file, "", {signal: abort.signal}))
            .rejects.toMatchObject({name: "AbortError"});
        await expect(labFilesService.uploadVersion(item.id, file, "")).resolves.toEqual(item);

        expect(transfer.mock.calls.map(([, uploadUrl, , resume, confirmed]) => [uploadUrl, resume, confirmed]))
            .toEqual([[session.upload_url, false, 0], [session.upload_url, true, 2]]);
        expect(post.mock.calls.map(([endpoint]) => endpoint)).toEqual([path, completePath]);
    });

    it("uses the same upload ID to publish a final write with a lost acknowledgment", async () => {
        transfer.mockImplementationOnce(async (_file, _url, options) =>
            options?.finishIfStored?.(new LabFileUploadError("network", "Response lost")));
        post.mockResolvedValueOnce(session).mockResolvedValueOnce(item);
        await expect(labFilesService.uploadVersion(item.id, new File(["data"], "sample.img"), ""))
            .resolves.toEqual(item);
        expect(post.mock.calls.map(([endpoint]) => endpoint)).toEqual([path, completePath]);
    });

    it("preserves the reservation when both the session and the server-side check are unavailable", async () => {
        transfer.mockImplementation(async (_file, _url, options) => options?.finishIfStored?.(new LabFileUploadExpired(410)));
        post.mockResolvedValueOnce(session).mockRejectedValueOnce(new HttpError(503, "Unavailable")).mockResolvedValueOnce(item);
        const file = new File(["data"], "sample.img");
        await expect(labFilesService.uploadVersion(item.id, file, "")).rejects.toMatchObject({status: 503});
        await expect(labFilesService.uploadVersion(item.id, file, "")).resolves.toEqual(item);
        expect(post.mock.calls.map(([endpoint]) => endpoint)).toEqual([path, completePath, completePath]);
    });

    it("continues the transfer only after a recoverable verification error", async () => {
        transfer.mockImplementationOnce(async (_file, _url, options) => {
            const lost = new LabFileUploadError("network", "Response lost");
            expect(await options?.finishIfStored?.(lost)).toBeUndefined();
            return options?.finishIfStored?.(lost);
        });
        const mismatch = new HttpError(400, "The checksum differs.");
        post.mockResolvedValueOnce(session)
            .mockRejectedValueOnce(new HttpError(409, "Upload incomplete", "lab_file_upload_incomplete"))
            .mockRejectedValueOnce(mismatch);
        await expect(labFilesService.uploadVersion(item.id, new File(["data"], "sample.img"), "")).rejects.toBe(mismatch);
        expect(post.mock.calls.map(([endpoint]) => endpoint)).toEqual([path, completePath, completePath]);
    });

    it("surfaces a checkout conflict immediately without retrying publication", async () => {
        const error = new HttpError(409, "The file is checked out by another instructor.");
        post.mockResolvedValueOnce(session).mockRejectedValueOnce(error);

        await expect(labFilesService.uploadVersion(item.id, new File(["data"], "sample.img"), "")).rejects.toBe(error);

        expect(post.mock.calls.map(([endpoint]) => endpoint)).toEqual([path, completePath]);
    });

    it.each([
        new LabFileUploadExpired(),
        new LabFileUploadError("session", "Cloud Storage returned an invalid upload session."),
    ])("uses the prepared checksum when replacing a session after '$code'", async error => {
        const otherSession = {...session, upload_id: "new-upload", upload_url: `${session.upload_url}-new`};
        transfer.mockRejectedValueOnce(error);
        post.mockResolvedValueOnce(session).mockResolvedValueOnce(otherSession).mockResolvedValueOnce(item);
        const file = new File(["123456789"], "sample.img");

        await expect(labFilesService.uploadVersion(item.id, file, "")).rejects.toBe(error);
        const onProgress = vi.fn();
        await expect(labFilesService.uploadVersion(item.id, file, "", {onProgress})).resolves.toEqual(item);

        expect(onProgress.mock.calls.map(([event]) => event.phase)).toEqual(["starting", "verifying"]);
        expect(post.mock.calls.map(([endpoint]) => endpoint)).toEqual([path, path, `${path}new-upload/complete/`]);
        expect(post.mock.calls[1][1]).toMatchObject({crc32c: "4waSgw=="});
    });
});
