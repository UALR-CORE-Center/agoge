import HttpError from "../../components/Common/Errors/HttpError";
import {apiService} from "../api-request.service";
import {checksumLabFile, LabFileUploadExpired, retryDelay, sendLabFile} from "./lab-files-upload";
import type {LabFileUploadOptions} from "./lab-files-upload";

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
    current_version: LabFileVersion | null;
}

export type LabFileCopyResult = {status: "copying"} | {status: "ready"; item: LabFile};

const base = "lab-files/";
const filePath = (id: string) => `${base}${encodeURIComponent(id)}/`;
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
}

// The file chooser keeps the File alive during retries. Discarding the File or
// reloading the page drops the session, including its Cloud Storage URL.
const pendingUploads = new WeakMap<File, PendingLabFileUpload>();
const isTransient = (error: unknown) => error instanceof HttpError && error.status >= 500 && error.status < 600;

async function completeUpload(path: string, signal?: AbortSignal): Promise<LabFile> {
    for (let attempt = 1; ; attempt += 1) {
        signal?.throwIfAborted();
        try {
            return await apiService.post<LabFile>(path, {});
        } catch (error) {
            if (!isTransient(error) || attempt === 3) {
                throw error;
            }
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
        const crc32c = await checksumLabFile(file, options);
        signal?.throwIfAborted();
        const session = await apiService.post<LabFileUploadSession>(path, {
            filename: file.name,
            size: file.size,
            crc32c,
            change_note: changeNote,
        });
        if (!session.upload_id || !session.upload_url) {
            throw new Error("Cloud Storage returned an invalid upload session.");
        }
        pending = {fileId: id, changeNote, uploadId: session.upload_id, uploadUrl: session.upload_url, started: false};
        pendingUploads.set(file, pending);
    }
    try {
        if (pending.uploadUrl) {
            const resume = pending.started;
            pending.started = true;
            await sendLabFile(file, pending.uploadUrl, options, resume);
            pending.uploadUrl = undefined;
        }
        signal?.throwIfAborted();
        onProgress?.({phase: "verifying", loaded: file.size, total: file.size});
        const item = await completeUpload(`${path}${encodeURIComponent(pending.uploadId)}/complete/`, signal);
        pendingUploads.delete(file);
        return item;
    } catch (error) {
        if (error instanceof LabFileUploadExpired || (error instanceof HttpError && !isTransient(error))) {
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
    versions: (id: string, source: LabFileSource = "site") => apiService.get<LabFileVersion[]>(versionsPath(id), {source}),
    download: (id: string, versionId: string, source: LabFileSource = "site") =>
        apiService.get<{url: string}>(`${versionPath(id, versionId)}download/`, {source}),
    restore: (id: string, versionId: string) => apiService.post<LabFile>(`${versionPath(id, versionId)}restore/`, {}),
    copy: (id: string, name: string, requestId: string, source: LabFileSource) =>
        apiService.post<LabFileCopyResult>(`${filePath(id)}copy/`, {name, request_id: requestId, source}),
    uploadVersion,
};
