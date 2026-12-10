import {apiService} from "../api-request.service";

export interface DigitalTwinSession {
    id: string;
    name: string;
    connection_id: string;
    unit_id: string | null;
    physical_lab_id?: string | null;
    physical_lab_name?: string | null;
    status: "active" | "provisioning" | "ending";
    viewer_emails: string[];
    broker_url: string;
    topic_root: string;
    expires_at: string;
}

export interface DigitalTwinPhysicalLab {
    id: string;
    name: string;
    mqtt_topic_id: string;
}

export interface DigitalTwinRequest {
    name: string;
    duration_hours: number;
    physical_lab_id: string;
    unit_id?: string;
    request_id: string;
}

export interface PublisherSettings {
    broker_url: string;
    topic_root: string;
    username: string;
    password: string;
    expires_at: string;
}

export interface DigitalTwinConnectionStatus {
    broker_status: "reachable" | "unavailable";
    telemetry_status: "available" | "unavailable";
    checked_at: string;
    publisher_connected: boolean | null;
    headset_count: number | null;
    last_published_at: string | null;
    last_received_at: string | null;
    headsets: {
        client_id: string;
        status: "receiving" | "connected" | "disconnected" | "quiet";
        last_reported_at: string;
        last_received_at: string | null;
    }[];
}

export interface MqttPowerStatus {
    vm_status: "PROVISIONING" | "STAGING" | "RUNNING" | "STOPPING" | "SUSPENDING" | "SUSPENDED"
        | "REPAIRING" | "TERMINATED" | null;
    broker_ready: boolean;
}

const sessionPath = (sessionId: string) => `digital-twins/${encodeURIComponent(sessionId)}/`;

export const digitalTwinService = {
    getConfig: () => apiService.get<{enabled: boolean}>("digital-twins/config/"),
    list: () => apiService.get<{enabled: boolean; sessions: DigitalTwinSession[]}>("digital-twins/"),
    listPhysicalLabs: () => apiService.get<DigitalTwinPhysicalLab[]>("digital-twins/physical-labs/"),
    getBrokerStatus: () => apiService.get<{power: MqttPowerStatus | null}>("digital-twins/broker/"),
    startBroker: () => apiService.post<MqttPowerStatus>("digital-twins/broker/start/", {}),
    create: (request: DigitalTwinRequest) => apiService.post<DigitalTwinSession>("digital-twins/", request),
    retry: (sessionId: string) => apiService.post<DigitalTwinSession>(`${sessionPath(sessionId)}retry/`, {}),
    publisher: (sessionId: string) => apiService.post<PublisherSettings>(`${sessionPath(sessionId)}publisher/`, {}),
    monitor: (sessionId: string) => apiService.get<DigitalTwinConnectionStatus>(`${sessionPath(sessionId)}monitor/`),
    end: (sessionId: string) => apiService.del<unknown>(sessionPath(sessionId)),
};
