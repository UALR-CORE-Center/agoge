import React, {useEffect, useId, useState} from "react";
import {Alert, Box, Link, Stack, Typography} from "@mui/material";
import {WireGuardLease} from "../../../services/Unit/unit.model";
import {wireguardService, type WireGuardRouteStatus} from "../../../services/WireGuard/wireguard.service";
import {wireGuardHubEndpoint} from "../../../services/WireGuard/wireguard.utils";

const gatewayLabels = {
    idle: "Stopped while idle",
    starting: "Starting",
    running: "Running",
    stopping: "Stopping",
    unavailable: "Unavailable",
};

const hubLabels = {
    idle: "Idle",
    awaiting_assignment: "Awaiting lab connection",
    starting: "Starting",
    maintenance: "Checked out for maintenance",
    offline: "Offline",
    unavailable: "Status unavailable",
    awaiting_report: "Awaiting current hub report",
    observed: "Running",
};

function timeLabel(epoch: number) {
    return new Date(epoch * 1000).toLocaleString();
}

function handshakeLabel(epoch: number, now: number) {
    if (!epoch || epoch > now + 10) return "Awaiting handshake";
    return now - epoch <= 180 ? `Connected · ${timeLabel(epoch)}`
        : `Handshake stale · ${timeLabel(epoch)}`;
}

const Hop: React.FC<{name: string; status: string; children?: React.ReactNode}> = ({name, status, children}) => (
    <Box component="li" sx={{borderLeft: 2, borderColor: "divider", pl: 1.5}}>
        <Typography variant="body2" component="div"><strong>{name}</strong> · {status}</Typography>
        {children && <Typography variant="body2" color="text.secondary" component="div">{children}</Typography>}
    </Box>
);

export const WireGuardRoute: React.FC<{unitId: string; lease: WireGuardLease}> = ({unitId, lease}) => {
    const title = useId();
    const [route, setRoute] = useState<WireGuardRouteStatus | null>(null);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
        let closed = false;
        let timer: ReturnType<typeof setTimeout>;
        async function refresh() {
            try {
                const status = await wireguardService.getLabRouteStatus(unitId);
                if (!closed) {
                    setRoute(status);
                    setFailed(false);
                }
            } catch {
                if (!closed) {
                    setRoute(null);
                    setFailed(true);
                }
            }
            if (!closed) timer = setTimeout(refresh, 15000);
        }
        void refresh();
        return () => {
            closed = true;
            clearTimeout(timer);
        };
    }, [unitId]);

    const now = Date.now() / 1000;
    const hub = route?.hub;
    const hubPort = lease.hub_port;
    const hubObserved = hub?.status === "observed" && !!hub.reported_at
        && now - hub.reported_at >= -10 && now - hub.reported_at <= 60;
    const peerStatus = hubPort ? (hubObserved ? handshakeLabel(hub.physical_handshake, now)
        : hub?.status === "idle" ? "Idle" : "Handshake unavailable")
        : route?.gateway === "idle" ? "Idle" : route?.direct_handshake != null
        ? handshakeLabel(route.direct_handshake, now) : "Handshake unavailable";
    return (
        <Box component="section" aria-labelledby={title} sx={{mt: 2}}>
            <Typography id={title} component="h3" variant="subtitle1">WireGuard route</Typography>
            {failed && <Alert severity="info" sx={{my: 1}}>Live route status could not be loaded. Agoge will retry.</Alert>}
            <Stack component="ol" spacing={1} sx={{listStyle: "none", pl: 0, mt: 1}}>
                <Hop name="Student network" status="Configured">{lease.student_subnets.join(", ")}</Hop>
                <Hop name="Cloud gateway" status={route ? gatewayLabels[route.gateway] : "Status unavailable"}>
                    {route?.gateway_service === "ready" ? "WireGuard service ready"
                        : route?.gateway_service === "failed" ? "WireGuard service reported a problem"
                        : route?.gateway === "running" ? "Waiting for gateway service telemetry" : null}
                </Hop>
                {hubPort && <Hop name="Shared hub" status={!hub ? "Status unavailable" : !hubObserved && hub.status === "observed"
                    ? "Awaiting current hub report" : hubLabels[hub.status]}>
                    {wireGuardHubEndpoint(hubPort)}
                    {hubObserved ? ` · From cloud gateway: ${handshakeLabel(hub.cloud_handshake, now)}` : ""}
                </Hop>}
                <Hop name="Physical router" status={peerStatus}>{lease.remote_peer_id || lease.kit_id}</Hop>
                <Hop name="Equipment LAN" status="Configured">{lease.remote_network_cidr || lease.equipment_subnet}</Hop>
            </Stack>
            <Typography variant="body2">Check equipment reachability from a running student workstation.</Typography>
            {!!hubPort && <Typography variant="body2">Ask an administrator to register or check this router under{" "}
                <Link href="https://hub.agoge-labs.com/_shared/physical-labs">Physical labs in the Agoge Hub</Link>.
            </Typography>}
        </Box>
    );
};
