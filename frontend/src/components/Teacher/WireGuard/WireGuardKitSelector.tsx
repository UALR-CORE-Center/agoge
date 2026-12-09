import React, {useEffect, useState} from "react";
import {Alert, Box, Button, FormControl, FormHelperText, InputLabel, MenuItem, Select, Typography} from "@mui/material";
import {WireGuardRemotePeer, wireguardService} from "../../../services/WireGuard/wireguard.service";
import {physicalLabRoute} from "../../../services/WireGuard/wireguard.utils";

interface Props {
    open: boolean;
    value: string;
    onChange: (id: string) => void;
    onAvailabilityChange: (available: boolean) => void;
    onPeerChange?: (peer: WireGuardRemotePeer | undefined) => void;
}

export const WireGuardRemotePeerSelector: React.FC<Props> = ({open, value, onChange, onAvailabilityChange, onPeerChange}) => {
    const [remotePeers, setRemotePeers] = useState<WireGuardRemotePeer[]>([]);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [retry, setRetry] = useState(0);

    useEffect(() => {
        if (!open) return;
        let current = true;
        setLoading(true);
        setError(null);
        onAvailabilityChange(false);
        wireguardService.listRemotePeers().then(items => {
            if (!current) return;
            const available = items.filter(peer => peer.enabled && peer.hub_available !== false && !peer.assigned_unit_id);
            setRemotePeers(available);
            const currentPeer = available.find(peer => peer.id === value);
            if (!currentPeer) onChange("");
            onPeerChange?.(currentPeer);
            onAvailabilityChange(available.length > 0);
        }).catch(err => {
            if (current) setError(err instanceof Error ? err.message : "Could not load registered remote peers.");
        }).finally(() => {
            if (current) setLoading(false);
        });
        return () => { current = false; };
        // A selection does not reload the inventory. Reopening or retrying does.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [open, retry]);

    const selectedPeer = remotePeers.find(peer => peer.id === value);
    return <Box sx={{my: 2}}>
        <Typography variant="subtitle1" component="h3">Physical lab connection</Typography>
        <Typography variant="body2" sx={{mb: 1}}>
            Choose the physical lab for this community. Students get access from their workstations when
            they start a session. Only available labs authorized for your account appear here.
        </Typography>
        {error && <Alert severity="error" action={<Button color="inherit" onClick={() => setRetry(n => n + 1)}>Retry</Button>}>
            {error}
        </Alert>}
        {!loading && !error && remotePeers.length === 0 && <Alert severity="info">
            No physical labs are available for your account. Ask a hub administrator to authorize this site,
            or a site administrator to register a direct peer.
        </Alert>}
        <FormControl fullWidth required margin="normal" disabled={loading || !!error || remotePeers.length === 0}>
            <InputLabel id="wireguard-remote-peer-label">Physical lab (Remote peer)</InputLabel>
            <Select labelId="wireguard-remote-peer-label" label="Physical lab (Remote peer)" value={selectedPeer ? value : ""}
                onChange={event => {
                    onChange(event.target.value);
                    onPeerChange?.(remotePeers.find(peer => peer.id === event.target.value));
                }}>
                {remotePeers.map(peer => <MenuItem key={peer.id} value={peer.id}>
                    {peer.name ? `${peer.name} — ` : ""}{peer.id}{!peer.managed_by_hub && ` — ${peer.device_id}`} ({peer.remote_network_cidr}) · {physicalLabRoute(peer.hub_port)}
                </MenuItem>)}
            </Select>
            <FormHelperText>{loading ? "Loading authorized remote peers…" : selectedPeer
                ? `Remote LAN (IPv4 CIDR): ${selectedPeer.remote_network_cidr}. Student access is limited to this remote lab network.`
                : "Choose the remote peer for the lab the students will access."}</FormHelperText>
        </FormControl>
        {selectedPeer?.hub_port && <Alert severity="info" sx={{mt: 1}}>
            The first student starts the cloud gateway and connects it through the shared hub.
            The last student to leave releases this connection. The hub stays on while other labs are using it.
        </Alert>}
    </Box>;
};

export {WireGuardRemotePeerSelector as WireGuardKitSelector};
