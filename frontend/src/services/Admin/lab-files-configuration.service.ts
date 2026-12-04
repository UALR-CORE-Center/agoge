import {URL_ADMIN_API_PROJECT_BASE} from "../../router/urls";
import {apiService} from "../api-request.service";

export type LabFilesConnectionStatus = "ready" | "needs_setup" | "unavailable";

export interface LabFilesConfiguration {
    project: string;
    shared_project: string;
    bucket: string;
    database: string;
    status: LabFilesConnectionStatus;
    checks: {
        id: "catalog" | "bucket" | "upload_origin" | "download_signing";
        status: LabFilesConnectionStatus | "not_checked";
        message: string;
    }[];
}

export const labFilesConfigurationService = {
    getStatus: () => apiService.get<LabFilesConfiguration>(`${URL_ADMIN_API_PROJECT_BASE}lab-files/`),
};
