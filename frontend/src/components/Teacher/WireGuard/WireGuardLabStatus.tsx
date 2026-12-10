import React from "react";
import {Alert, Box, Chip, Stack, Typography} from "@mui/material";
import {WireGuardEndpoint, WireGuardLease} from "../../../services/Unit/unit.model";
import {wireGuardDnsSuffix, wireGuardReadiness} from "../../../services/WireGuard/wireguard.utils";
import {WorkoutStates} from "../../../types/AgogeStates";
import {WireGuardRoute} from "./WireGuardRoute";

function hubStatus(idle: boolean, ready: ReturnType<typeof wireGuardReadiness>) {
    if (idle) return "The cloud gateway is idle. No student configuration is needed.";
    if (!ready.available) return "Check the cloud lab’s lifecycle status before testing access.";
    if (!ready.telemetry) return "Waiting for a recent report from the cloud gateway.";
    if (!ready.service) return "Check the cloud gateway’s WireGuard service.";
    if (!ready.tunnel) return "The gateway has no recent handshake with the hub. Ask the hub administrator to check the connection.";
    return "The cloud gateway has reached the hub. Check the physical router’s handshake on the hub dashboard to verify the second link.";
}

export const WireGuardLabStatus: React.FC<{
    endpoint: WireGuardEndpoint;
    lease?: WireGuardLease | null;
    unitState?: number | string;
    unitId?: string;
}> = ({endpoint, lease, unitState, unitId}) => {
    const ready = wireGuardReadiness(endpoint.status, lease);
    const viaHub = !!lease?.hub_port;
    const tunnel = viaHub ? "Cloud-to-hub tunnel" : "Remote tunnel";
    // Unit and workout lifecycle state codes share READY. A reserved endpoint
    // alone can also mean BUILDING/STARTING; only a completed idle lab is stopped.
    const idle = Number(unitState) === WorkoutStates.READY && endpoint.status === "reserved"
        && lease?.status === "reserved" && lease.endpoint_id === endpoint.id
        && Number.isFinite(lease.expires) && lease.expires > Date.now() / 1000;
    if (unitId && lease) {
        return <WireGuardRoute key={`${unitId}:${lease.kit_id}:${lease.hub_port ?? "direct"}`}
            unitId={unitId} lease={lease} />;
    }
    return <Box sx={{mt: 1.5, overflowWrap: "anywhere"}}>
        <Typography variant="subtitle2">Remote lab telemetry</Typography>
        {viaHub ? <Typography variant="body2">
            The first student starts the gateway and requests the shared hub. The last student releases this lab’s
            connection. The hub stops once all labs have disconnected.
        </Typography> : <>
            <Typography variant="body2">DNS suffix: {wireGuardDnsSuffix(endpoint.hostname)}</Typography>
            <Typography variant="body2">UDP port: {endpoint.port}</Typography>
        </>}
        <Chip sx={{mt: 1}} label={idle ? "Gateway stopped (idle)" : ready.available ? "Gateway running" : "Gateway unavailable"}
            color={ready.available ? "success" : "default"} size="small" />
        {lease ? <>
            <Typography sx={{mt: 1}}>{viaHub ? "Physical lab" : "Remote peer"}: <strong>{lease.remote_peer_id || lease.kit_id}</strong> ({lease.device_id})</Typography>
            <Typography variant="body2">Remote LAN: {lease.remote_network_cidr || lease.equipment_subnet}</Typography>
            <Typography variant="body2">Student networks: {lease.student_subnets.join(", ")}</Typography>
            <Typography variant="body2">Tunnel addresses: gateway {lease.gateway_address}, remote peer {lease.peer_address}</Typography>
            <Stack direction="row" sx={{my: 1, gap: 1, flexWrap: "wrap"}}>
                <Chip label={!ready.telemetry ? "Gateway service status unknown"
                    : ready.service ? "Gateway service ready" : "Gateway service not ready"}
                    color={ready.service ? "success" : "default"} size="small" />
                <Chip label={!ready.telemetry ? `${tunnel} status unknown`
                    : ready.tunnel ? `${tunnel} connected` : `${tunnel} not connected`}
                    color={ready.tunnel ? "success" : "default"} size="small" />
            </Stack>
            {lease.health_error && <Alert severity="warning" sx={{my: 1}}>Gateway telemetry: {lease.health_error}</Alert>}
            {lease.health_timestamp && <Typography variant="body2">
                Last gateway report: {new Date(lease.health_timestamp * 1000).toLocaleString()}{!ready.fresh ? " (stale)" : ""}
            </Typography>}
            {!!lease.latest_handshake && <Typography variant="body2">
                {viaHub ? "Last hub handshake" : "Last remote peer handshake"}: {new Date(lease.latest_handshake * 1000).toLocaleString()}
            </Typography>}
            <Typography variant="body2">
                {viaHub ? hubStatus(idle, ready)
                    : idle
                    ? "The lab is built and its gateway is stopped while idle. The first student start starts the gateway; the last student stop stops it."
                    : !ready.available
                    ? "The gateway endpoint is unavailable. Check the lab lifecycle status."
                    : !ready.telemetry
                    ? "The gateway is running. Service and tunnel telemetry have not been reported recently. A remote peer connection is optional for lab completion."
                    : ready.service && !ready.tunnel
                    ? "The gateway is configured. Check that the registered remote peer is online and its WireGuard client is running."
                    : !ready.service ? "The gateway reports a service configuration issue. Inspect its startup logs; service telemetry does not determine lab completion."
                    : "The gateway reports a recent authenticated WireGuard handshake with the selected remote peer."}
            </Typography>
        </> : <Typography variant="body2" sx={{mt: 1}}>
            This gateway has no managed remote peer configuration. Endpoint allocation alone does not verify tunnel connectivity.
        </Typography>}
    </Box>;
};
