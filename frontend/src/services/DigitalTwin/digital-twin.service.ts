import {apiService} from "../api-request.service";

export interface DigitalTwinSession {
    id: string;
    name: string;
    connection_id: string;
    unit_id: string | null;
    status: "active" | "provisioning" | "ending";
    viewer_emails: string[];
    broker_url: string;
    topic_root: string;
    expires_at: string;
}

export interface DigitalTwinRequest {
    name: string;
    duration_hours: number;
    unit_id?: string;
    viewer_emails: string[];
    request_id: string;
}

export interface PublisherSettings {
    broker_url: string;
    topic_root: string;
    username: string;
    password: string;
    expires_at: string;
}

const sessionPath = (sessionId: string) => `digital-twins/${encodeURIComponent(sessionId)}/`;

export const digitalTwinService = {
    getConfig: () => apiService.get<{enabled: boolean}>("digital-twins/config/"),
    list: () => apiService.get<{enabled: boolean; sessions: DigitalTwinSession[]}>("digital-twins/"),
    create: (request: DigitalTwinRequest) => apiService.post<DigitalTwinSession>("digital-twins/", request),
    retry: (sessionId: string) => apiService.post<DigitalTwinSession>(`${sessionPath(sessionId)}retry/`, {}),
    publisher: (sessionId: string) => apiService.post<PublisherSettings>(`${sessionPath(sessionId)}publisher/`, {}),
    end: (sessionId: string) => apiService.del<unknown>(sessionPath(sessionId)),
};
