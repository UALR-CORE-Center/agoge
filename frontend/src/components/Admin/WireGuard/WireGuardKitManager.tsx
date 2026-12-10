import React, {useEffect, useState} from "react";
import {Alert, Box, Button, CircularProgress, Divider, FormControlLabel, Stack, Switch, TextField, Typography} from "@mui/material";
import {WireGuardRemotePeerEnrollmentResult, WireGuardRemotePeer, wireguardService} from "../../../services/WireGuard/wireguard.service";
import {wireGuardHubEndpoint, wireGuardHubHost} from "../../../services/WireGuard/wireguard.utils";
import {useClipboard} from "../../../hooks/useClipboard";

const emptyForm = {id: "", name: "", description: "", device_id: "", remote_network_cidr: "", peer_public_key: "", authorized_instructors: "", enabled: true,
    viaHub: false, hub_port: "", hub_public_key: ""};

export const WireGuardRemotePeerManager: React.FC = () => {
    const [remotePeers, setRemotePeers] = useState<WireGuardRemotePeer[]>([]);
    const [form, setForm] = useState(emptyForm);
    const [loading, setLoading] = useState(false);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [enrolled, setEnrolled] = useState<WireGuardRemotePeerEnrollmentResult | null>(null);
    const [editingId, setEditingId] = useState<string | null>(null);
    const editingPeer = remotePeers.find(peer => peer.id === editingId);
    const {copy} = useClipboard();

    const load = async () => {
        setLoading(true);
        setError(null);
        try { setRemotePeers(await wireguardService.listRemotePeers()); }
        catch (err) { setError(err instanceof Error ? err.message : "Could not load registered remote peers."); }
        finally { setLoading(false); }
    };
    useEffect(() => { void load(); }, []);

    const register = async (event: React.FormEvent) => {
        event.preventDefault();
        setSaving(true);
        setError(null);
        try {
            const port = Number(form.hub_port);
            if (form.viaHub && (!Number.isInteger(port) || port < 52000 || port > 52999 || !form.hub_public_key.trim())) {
                throw new Error("Enter the assigned UDP port from 52000 to 52999 and the shared hub’s public key.");
            }
            const hub = form.viaHub ? {hub_port: port, hub_public_key: form.hub_public_key.trim()}
                : editingPeer?.hub_port ? {hub_port: null, hub_public_key: null} : {};
            const fields = {
                remote_network_cidr: form.remote_network_cidr.trim(),
                peer_public_key: form.peer_public_key.trim(),
                authorized_instructors: form.authorized_instructors.split(/[\s,;]+/).filter(Boolean),
            };
            let peer: WireGuardRemotePeer;
            if (editingId) {
                peer = await wireguardService.updateRemotePeer(editingId, {
                    ...(!editingPeer?.assigned_unit_id ? {...fields, ...hub, enabled: form.enabled} : {}),
                    name: form.name.trim(), description: form.description.trim(),
                });
            } else {
                const result = await wireguardService.enrollRemotePeer({
                    ...fields, ...hub, id: form.id.trim(), device_id: form.device_id.trim(),
                    ...(form.name.trim() ? {name: form.name.trim()} : {}),
                    ...(form.description.trim() ? {description: form.description.trim()} : {}),
                });
                peer = result.remote_peer;
                setEnrolled(result);
            }
            setForm(emptyForm);
            setEditingId(null);
            setRemotePeers(previous => [...previous.filter(item => item.id !== peer.id), peer]);
        } catch (err) { setError(err instanceof Error ? err.message : "Could not save this remote lab."); }
        finally { setSaving(false); }
    };

    return <Box sx={{p: {xs: 1.5, sm: 3}}}>
        <Typography variant="h5" component="h2" gutterBottom>Remote labs and WireGuard peers</Typography>
        <Typography sx={{mb: 2}}>
            Register direct remote peers and authorize their instructors. Use the application hub to configure
            physical labs shared across sites. Enter only WireGuard public keys and keep private keys on their devices.
        </Typography>
        {error && <Alert severity="error" sx={{mb: 2}}>{error}</Alert>}
        {enrolled && <Alert severity="success" sx={{mb: 2}}>
            <Typography sx={{fontWeight: 700}}>Remote peer {enrolled.remote_peer.id} registered</Typography>
            <Typography>Save this enrollment token on the remote device now. It is shown once and grants access to this remote peer's assigned lab configuration.</Typography>
            <TextField label="One-time enrollment token" value={enrolled.enrollment_token} fullWidth margin="normal"
                inputProps={{readOnly: true, autoComplete: "off"}} />
            <Stack direction={{xs: "column", sm: "row"}} spacing={1}>
                <Button onClick={() => copy(enrolled.enrollment_token)}>Copy enrollment token</Button>
                <Button onClick={() => setEnrolled(null)}>I saved the token</Button>
            </Stack>
        </Alert>}
        <Box component="form" onSubmit={register} sx={{display: "grid", gap: 2, maxWidth: 720}}>
            <Typography variant="h6" component="h3">{editingId ? "Edit remote lab" : "Add a remote lab"}</Typography>
            <TextField label="Remote lab name" value={form.name}
                helperText="A recognizable name instructors can select when building a lab."
                onChange={event => setForm({...form, name: event.target.value})} />
            <TextField label="Remote lab description" multiline minRows={2} value={form.description}
                onChange={event => setForm({...form, description: event.target.value})} />
            <TextField label="Remote peer ID" required value={form.id} disabled={!!editingId}
                helperText="A stable identifier for this remote lab, such as remote-lab-01."
                onChange={event => setForm({...form, id: event.target.value})} />
            <TextField label="Remote device identity" required value={form.device_id} disabled={!!editingId}
                helperText="Use the registered serial number or another unique device identifier."
                onChange={event => setForm({...form, device_id: event.target.value})} />
            <TextField label="Remote LAN (IPv4 CIDR)" required placeholder="172.30.0.0/24" value={form.remote_network_cidr}
                disabled={!!editingPeer?.assigned_unit_id}
                helperText="Enter the private LAN behind the remote peer, such as 172.30.0.0/24. This becomes the routed remote lab network; the server checks for overlap before building."
                onChange={event => setForm({...form, remote_network_cidr: event.target.value})} />
            <TextField label="Remote peer WireGuard public key" required value={form.peer_public_key}
                disabled={!!editingPeer?.assigned_unit_id}
                onChange={event => setForm({...form, peer_public_key: event.target.value})} />
            <Box>
                <FormControlLabel label="Connect through the shared WireGuard hub" control={<Switch checked={form.viaHub}
                    disabled={!!editingPeer?.assigned_unit_id}
                    onChange={event => setForm({...form, viaHub: event.target.checked})} />} />
                {!form.viaHub && <Typography variant="body2" color="text.secondary">
                    Direct connection. The physical router connects to the individual cloud gateway.
                </Typography>}
            </Box>
            {form.viaHub && <>
                <TextField label="Assigned hub UDP port" type="number" required value={form.hub_port}
                    inputProps={{min: 52000, max: 52999, step: 1}}
                    disabled={!!editingPeer?.assigned_unit_id}
                    helperText="Use the port assigned to this physical lab by the hub administrator (52000–52999)."
                    onChange={event => setForm({...form, hub_port: event.target.value})} />
                <TextField label="Hub WireGuard public key" required value={form.hub_public_key}
                    disabled={!!editingPeer?.assigned_unit_id}
                    helperText="Use the shared hub’s public key. The remote peer key above belongs to the physical router."
                    onChange={event => setForm({...form, hub_public_key: event.target.value})} />
                <Alert severity="info">
                    Match the remote peer ID, router public key, LAN and port to this site’s registration on the hub.
                    Configure the physical router to connect to {form.hub_port ? wireGuardHubEndpoint(Number(form.hub_port)) : wireGuardHubHost + " on its assigned port"}.
                    Use the hub public key, set PersistentKeepalive to 25 seconds and route the student networks through this peer.
                    Agoge starts the cloud gateway and requests the shared hub when the first student starts.
                </Alert>
            </>}
            <TextField label="Authorized instructor emails" required multiline minRows={2} value={form.authorized_instructors}
                disabled={!!editingPeer?.assigned_unit_id}
                helperText="Separate emails with commas or new lines."
                onChange={event => setForm({...form, authorized_instructors: event.target.value})} />
            {editingPeer?.assigned_unit_id && <Alert severity="info">
                This physical lab is assigned to {editingPeer.assigned_unit_id}. Change that lab's remote connection settings
                from its instructor page when all sessions and the gateway have stopped. Release the assignment before editing
                the hub settings, LAN, physical router key, instructor access or enabled status.
            </Alert>}
            {editingId && <FormControlLabel label="Remote lab enabled" control={<Switch checked={form.enabled}
                disabled={!!editingPeer?.assigned_unit_id}
                onChange={event => setForm({...form, enabled: event.target.checked})} />} />}
            <Stack direction="row" spacing={1}>
                <Button type="submit" variant="contained" disabled={saving || !!enrolled}>
                    {saving ? "Saving…" : editingId ? "Save remote lab" : "Register remote peer"}
                </Button>
                {editingId && <Button disabled={saving} onClick={() => {
                    setEditingId(null); setForm(emptyForm); setError(null);
                }}>Cancel editing</Button>}
            </Stack>
        </Box>
        <Divider sx={{my: 3}} />
        <Stack direction="row" spacing={2} alignItems="center" sx={{mb: 2}}>
            <Typography variant="h6" component="h3">Remote lab inventory</Typography>
            <Button onClick={() => void load()} disabled={loading}>Refresh remote peers</Button>
            {loading && <CircularProgress size={20} aria-label="Loading remote peers" />}
        </Stack>
        {!loading && remotePeers.length === 0 && <Typography>No remote peers have been registered.</Typography>}
        <Stack spacing={2}>
            {remotePeers.map(peer => <Box key={peer.id} sx={{border: 1, borderColor: "divider", borderRadius: 1, p: 2, overflowWrap: "anywhere"}}>
                <Typography sx={{fontWeight: 700}}>{peer.name ? `${peer.name} — ` : ""}{peer.id}{!peer.managed_by_hub && ` — ${peer.device_id}`}</Typography>
                {peer.description && <Typography>{peer.description}</Typography>}
                <Typography>Remote LAN (IPv4 CIDR): {peer.remote_network_cidr}</Typography>
                <Typography>{peer.hub_port ? `Shared hub · ${wireGuardHubEndpoint(peer.hub_port)}` : "Direct connection"}</Typography>
                <Typography>Status: {!peer.enabled ? "Disabled" : peer.assigned_unit_id ? `Assigned to lab ${peer.assigned_unit_id}` :
                    peer.hub_available === false ? "In use through the hub" : "Available"}</Typography>
                {peer.managed_by_hub ? <Typography>Managed in the application hub · Available to this site’s instructors</Typography> :
                    <Typography>Instructors: {peer.authorized_instructors.join(", ")}</Typography>}
                {!peer.managed_by_hub && <Button disabled={saving || !!enrolled} aria-label={`Edit remote lab ${peer.name || peer.id}`} onClick={() => {
                    setEditingId(peer.id); setError(null);
                    setForm({id: peer.id, name: peer.name || "", description: peer.description || "", device_id: peer.device_id,
                        remote_network_cidr: peer.remote_network_cidr, peer_public_key: peer.peer_public_key,
                        viaHub: peer.hub_port != null, hub_port: peer.hub_port?.toString() || "", hub_public_key: peer.hub_public_key || "",
                        authorized_instructors: peer.authorized_instructors.join(", "), enabled: peer.enabled});
                }}>Edit remote lab</Button>}
            </Box>)}
        </Stack>
    </Box>;
};

export {WireGuardRemotePeerManager as WireGuardKitManager};
