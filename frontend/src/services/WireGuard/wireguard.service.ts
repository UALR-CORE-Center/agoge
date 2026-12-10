import {apiService} from "../api-request.service";

export interface WireGuardRemotePeer {
    id: string;
    name?: string;
    description?: string;
    device_id: string;
    remote_network_cidr: string;
    peer_public_key: string;
    hub_port?: number | null;
    hub_public_key?: string | null;
    managed_by_hub?: boolean;
    hub_available?: boolean | null;
    authorized_instructors: string[];
    assigned_unit_id?: string | null;
    enabled: boolean;
}

export type WireGuardRemotePeerEnrollment = Pick<WireGuardRemotePeer,
    "id" | "device_id" | "remote_network_cidr" | "peer_public_key" | "hub_port" | "hub_public_key" | "authorized_instructors" | "name" | "description">;

export type WireGuardRemotePeerUpdate = Partial<Pick<WireGuardRemotePeer,
    "name" | "description" | "remote_network_cidr" | "peer_public_key" | "hub_port" | "hub_public_key" | "authorized_instructors" | "enabled">>;

export interface WireGuardLabRemoteSettings {
    unit_id: string;
    remote_peer_id: string;
    remote_network_cidr: string;
    remote_peer: WireGuardRemotePeer;
    can_edit: boolean;
    blocked_reason?: string | null;
    configuration_status: string;
}

export interface WireGuardRouteStatus {
    gateway: "idle" | "starting" | "running" | "stopping" | "unavailable";
    gateway_service: "unknown" | "ready" | "failed";
    gateway_reported_at: number | null;
    direct_handshake: number | null;
    hub: {
        status: "idle" | "awaiting_assignment" | "starting" | "maintenance" | "offline"
            | "unavailable" | "awaiting_report" | "observed";
        reported_at: number | null;
        cloud_handshake: number;
        physical_handshake: number;
    } | null;
}

export interface WireGuardRemotePeerEnrollmentResult {
    remote_peer: WireGuardRemotePeer;
    enrollment_token: string;
}

// Keep the legacy transport available to callers during the API migration.
export type WireGuardKit = Omit<WireGuardRemotePeer, "remote_network_cidr"> & {equipment_subnet: string};
export type WireGuardKitEnrollment = Pick<WireGuardKit,
    "id" | "device_id" | "equipment_subnet" | "peer_public_key" | "authorized_instructors">;

export interface WireGuardEnrollmentResult {
    kit: WireGuardKit;
    enrollment_token: string;
}

export type WireGuardLabRequest = {
    build_count: number;
    expires: Date | string;
    student_image?: string;
    remote_network_cidr?: string;
} & ({remote_peer_id: string; kit_id?: string} | {remote_peer_id?: string; kit_id: string});

const toRemotePeer = (record: any): WireGuardRemotePeer => ({
    id: record.id,
    ...(record.name !== undefined ? {name: record.name} : {}),
    ...(record.description !== undefined ? {description: record.description} : {}),
    device_id: record.device_id,
    remote_network_cidr: record.remote_network_cidr ?? record.equipment_subnet,
    peer_public_key: record.peer_public_key,
    ...(record.hub_port != null ? {hub_port: record.hub_port, hub_public_key: record.hub_public_key} : {}),
    ...(record.managed_by_hub === true ? {managed_by_hub: true, hub_available: record.hub_available ?? null} : {}),
    authorized_instructors: record.authorized_instructors,
    assigned_unit_id: record.assigned_unit_id ?? null,
    enabled: record.enabled === true,
});

export const wireguardService = {
    listRemotePeers: () => apiService.get<WireGuardRemotePeer[]>("wireguard/remote-peers/", null, true,
        records => records.map(toRemotePeer)),
    enrollRemotePeer: (peer: WireGuardRemotePeerEnrollment) =>
        apiService.post<WireGuardRemotePeerEnrollmentResult>("wireguard/remote-peers/", peer, true, null,
            data => ({remote_peer: toRemotePeer(data.remote_peer ?? data.kit), enrollment_token: data.enrollment_token})),
    updateRemotePeer: (id: string, peer: WireGuardRemotePeerUpdate) =>
        apiService.patch<WireGuardRemotePeer>(`wireguard/remote-peers/${encodeURIComponent(id)}/`, peer, true,
            data => toRemotePeer(data.remote_peer ?? data)),
    getLabRemoteSettings: (unitId: string) =>
        apiService.get<WireGuardLabRemoteSettings>(`wireguard/labs/${encodeURIComponent(unitId)}/remote-peer/`, null, true,
            data => ({...data, remote_peer: toRemotePeer(data.remote_peer)})),
    getLabRouteStatus: (unitId: string) =>
        apiService.get<WireGuardRouteStatus>(`wireguard/labs/${encodeURIComponent(unitId)}/route-status/`, null, true),
    saveLabRemoteSettings: (unitId: string, settings: {remote_peer_id: string; remote_network_cidr: string}) =>
        apiService.patch<WireGuardLabRemoteSettings>(`wireguard/labs/${encodeURIComponent(unitId)}/remote-peer/`, settings, true,
            data => ({...data, remote_peer: toRemotePeer(data.remote_peer)})),
    listKits: () => apiService.get<WireGuardKit[]>("wireguard/kits/"),
    enrollKit: (kit: WireGuardKitEnrollment) =>
        apiService.post<WireGuardEnrollmentResult>("wireguard/kits/", kit),
    createLab: (request: WireGuardLabRequest) =>
        apiService.post<{build_id: string}>("wireguard/labs/", request),
};
