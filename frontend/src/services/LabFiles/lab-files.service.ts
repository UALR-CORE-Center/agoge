import HttpError from "../../components/Common/Errors/HttpError";
import {apiService} from "../api-request.service";
import {checksumLabFile} from "./lab-files-checksum";
import {LabFileUploadError, retryDelay, sendLabFile} from "./lab-files-upload";
import type {LabFileUploadOptions} from "./lab-files-upload";

export {LabFileUploadExpired} from "./lab-files-upload";
export type {LabFileUploadOptions, LabFileUploadProgress} from "./lab-files-upload";

export type LabFileKind = "raspberry_pi_image" | "configuration" | "other";
export type LabFileSource = "site" | "shared";

export interface LabFileCreate {
    name: string;
    description: string;
    kind: LabFileKind;
    board_model?: string | null;
    architecture?: string | null;
}

export interface LabFileVersion {
    id: string;
    number: number;
    filename: string;
    size: number;
    crc32c: string;
    change_note: string;
    created_at: string;
}

export interface LabFile extends LabFileCreate {
    id: string;
    source: LabFileSource;
    can_edit: boolean;
    owner_project: string | null;
    checkout: {by: string; expires_at: string; mine: boolean} | null;
    pending_upload?: {id: string; filename: string} | null;
    current_version: LabFileVersion | null;
}

export type LabFileCopyResult = {status: "copying"} | {status: "ready"; item: LabFile};

const base = "lab-files/";
const filePath = (id: string) => `${base}${encodeURIComponent(id)}/`;
const completePath = (fileId: string, uploadId: string) =>
    `${filePath(fileId)}uploads/${encodeURIComponent(uploadId)}/complete/`;
const versionsPath = (id: string) => `${filePath(id)}versions/`;
const versionPath = (id: string, versionId: string) => `${versionsPath(id)}${encodeURIComponent(versionId)}/`;

interface LabFileUploadSession {
    upload_id: string;
    upload_url: string;
}

interface PendingLabFileUpload {
    fileId: string;
    changeNote: string;
    uploadId: string;
    uploadUrl?: string;
    started: boolean;
    lastConfirmed: number;
}

// The file chooser keeps the File alive during retries. Discarding the File or
// reloading the page drops the session, including its Cloud Storage URL.
const pendingUploads = new WeakMap<File, PendingLabFileUpload>();
const preparedChecksums = new WeakMap<File, string>();
const apiTimeoutMs = 60_000;
const isTransientStatus = (status: number) => [408, 429].includes(status) || (status >= 500 && status < 600);

async function postUpload<T>(path: string, body: Record<string, unknown>, signal?: AbortSignal): Promise<T> {
    signal?.throwIfAborted();
    try {
        return await apiService.post<T>(path, body, true, null, undefined, {signal, timeout: apiTimeoutMs});
    } catch (error) {
        signal?.throwIfAborted();
        throw error;
    }
}

async function completeUpload(path: string, size: number, {signal, onProgress}: LabFileUploadOptions): Promise<LabFile> {
    for (let attempt = 1; ; attempt += 1) {
        try {
            return await postUpload<LabFile>(path, {}, signal);
        } catch (error) {
            if (!(error instanceof HttpError) || (!isTransientStatus(error.status) && error.code !== "lab_file_upload_incomplete")) throw error;
            if (attempt === 3) {
                throw new HttpError(
                    error.status,
                    "The file reached Cloud Storage. Agoge could not confirm publication. Retry verification to continue.",
                    "lab_file_verify_retry",
                );
            }
            onProgress?.({
                phase: "verifying", loaded: size, total: size,
                message: `Publication has not been confirmed. Retrying verification (${attempt + 1} of 3).`,
            });
            await retryDelay(attempt, signal);
        }
    }
}

async function uploadVersion(id: string, file: File, changeNote: string, options: LabFileUploadOptions = {}): Promise<LabFile> {
    const {signal, onProgress} = options;
    if (!file.size) {
        throw new Error("Choose a file that contains data.");
    }
    signal?.throwIfAborted();
    const path = `${filePath(id)}uploads/`;
    let pending = pendingUploads.get(file);
    if (!pending || pending.fileId !== id || pending.changeNote !== changeNote) {
        let crc32c = preparedChecksums.get(file);
        if (crc32c === undefined) {
            crc32c = await checksumLabFile(file, options);
            preparedChecksums.set(file, crc32c);
        }
        signal?.throwIfAborted();
        onProgress?.({phase: "starting", loaded: 0, total: file.size});
        const session = await postUpload<LabFileUploadSession>(path, {
            filename: file.name,
            size: file.size,
            crc32c,
            change_note: changeNote,
        }, signal);
        if (!session.upload_id || !session.upload_url) {
            throw new Error("Cloud Storage returned an invalid upload session.");
        }
        pending = {
            fileId: id, changeNote, uploadId: session.upload_id, uploadUrl: session.upload_url,
            started: false, lastConfirmed: 0,
        };
        pendingUploads.set(file, pending);
    }
    const publicationPath = completePath(id, pending.uploadId);
    try {
        if (pending.uploadUrl) {
            const activeUpload = pending;
            const resume = pending.started;
            pending.started = true;
            const recovered = await sendLabFile(file, pending.uploadUrl, {
                signal,
                onProgress: progress => {
                    activeUpload.lastConfirmed = progress.loaded;
                    onProgress?.(progress);
                },
                finishIfStored: async transferError => {
                    try {
                        return await postUpload<LabFile>(publicationPath, {}, signal);
                    } catch (error) {
                        if (error instanceof HttpError && error.code === "lab_file_upload_incomplete") return;
                        // Another session probe may still work when Agoge is temporarily unreachable.
                        // An expired session must stay recoverable until Agoge can check the object.
                        if (error instanceof HttpError && isTransientStatus(error.status) && transferError.code !== "expired") return;
                        throw error;
                    }
                },
            }, resume, pending.lastConfirmed);
            if (recovered) {
                pendingUploads.delete(file);
                return recovered;
            }
            pending.uploadUrl = undefined;
        }
        signal?.throwIfAborted();
        onProgress?.({phase: "verifying", loaded: file.size, total: file.size});
        const item = await completeUpload(publicationPath, file.size, options);
        pendingUploads.delete(file);
        return item;
    } catch (error) {
        if ((error instanceof LabFileUploadError && (error.code === "expired" || error.code === "session"))
            || (error instanceof HttpError && !isTransientStatus(error.status) && error.code !== "lab_file_verify_retry")) {
            pendingUploads.delete(file);
        }
        throw error;
    }
}

export const labFilesService = {
    list: () => apiService.get<LabFile[]>(base),
    create: (body: LabFileCreate) => apiService.post<LabFile>(base, body),
    checkout: (id: string) => apiService.post<LabFile>(`${filePath(id)}checkout/`, {}),
    cancelCheckout: (id: string) => apiService.post<LabFile>(`${filePath(id)}cancel/`, {}),
    verifyPendingUpload: (id: string, uploadId: string) => postUpload<LabFile>(completePath(id, uploadId), {}),
    versions: (id: string, source: LabFileSource = "site") => apiService.get<LabFileVersion[]>(versionsPath(id), {source}),
    download: (id: string, versionId: string, source: LabFileSource = "site") =>
        apiService.get<{url: string}>(`${versionPath(id, versionId)}download/`, {source}),
    restore: (id: string, versionId: string) => apiService.post<LabFile>(`${versionPath(id, versionId)}restore/`, {}),
    copy: (id: string, name: string, requestId: string, source: LabFileSource) =>
        apiService.post<LabFileCopyResult>(`${filePath(id)}copy/`, {name, request_id: requestId, source}),
    uploadVersion,
};
