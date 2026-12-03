import {Add, ContentCopy, MonitorHeartOutlined, Refresh, SettingsInputAntenna} from "@mui/icons-material";
import {LoadingButton} from "@mui/lab";
import {
    Alert, Box, Button, Chip, CircularProgress, Container, Dialog, DialogActions, DialogContent,
    DialogTitle, IconButton, Link as MuiLink, Paper, Stack, TextField, Typography,
} from "@mui/material";
import {useEffect, useState} from "react";
import {Link, useLocation, useSearchParams} from "react-router-dom";
import {useClipboard} from "../../../hooks/useClipboard";
import {URL_TEACHER_CONNECTED_LABS, URL_TEACHER_UNIT} from "../../../router/urls";
import {
    DigitalTwinRequest, DigitalTwinSession, digitalTwinService, PublisherSettings,
} from "../../../services/DigitalTwin/digital-twin.service";
import DigitalTwinMonitor from "./DigitalTwinMonitor";
import StartDigitalTwinDialog from "./StartDigitalTwinDialog";

const statusLabels: Record<DigitalTwinSession["status"], string> = {
    active: "Session active",
    provisioning: "Preparing connection",
    ending: "Ending session",
};

const errorMessage = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;

export default function ConnectedLabs() {
    const {copy} = useClipboard();
    const [params] = useSearchParams();
    const location = useLocation();
    const unitId = params.get("unit");
    const unitName = typeof location.state?.unitName === "string" ? location.state.unitName : undefined;
    const digitalTwinName = !unitId && typeof location.state?.digitalTwinName === "string"
        ? location.state.digitalTwinName : undefined;
    const [sessions, setSessions] = useState<DigitalTwinSession[]>([]);
    const [enabled, setEnabled] = useState(false);
    const [loading, setLoading] = useState(true);
    const [refresh, setRefresh] = useState(0);
    const [listError, setListError] = useState<string | null>(null);
    const [actionError, setActionError] = useState<string | null>(null);
    const [starting, setStarting] = useState(Boolean(digitalTwinName));
    const [launchName, setLaunchName] = useState(digitalTwinName);
    const [busyId, setBusyId] = useState<string | null>(null);
    const [monitorSessionId, setMonitorSessionId] = useState<string | null>(null);
    const [endSession, setEndSession] = useState<DigitalTwinSession | null>(null);
    const [publisher, setPublisher] = useState<PublisherSettings | null>(null);

    useEffect(() => {
        if (digitalTwinName) {
            setLaunchName(digitalTwinName);
            setStarting(true);
        }
    }, [digitalTwinName]);

    useEffect(() => {
        let cancelled = false;
        setLoading(true);
        setListError(null);
        digitalTwinService.list().then(result => {
            if (cancelled) return;
            setSessions(result.sessions);
            setEnabled(result.enabled);
        }).catch(error => {
            if (!cancelled) setListError(errorMessage(error, "Could not load digital twin sessions."));
        }).finally(() => {
            if (!cancelled) setLoading(false);
        });
        return () => { cancelled = true; };
    }, [refresh]);

    const visibleSessions = unitId ? sessions.filter(session => session.unit_id === unitId) : sessions;

    const updateSession = (session: DigitalTwinSession) => {
        setSessions(previous => [session, ...previous.filter(item => item.id !== session.id)]);
    };

    const startSession = async (request: DigitalTwinRequest) => {
        try {
            updateSession(await digitalTwinService.create(request));
            setActionError(null);
            setStarting(false);
        } catch (error) {
            setRefresh(value => value + 1);
            throw error;
        }
    };

    const handleAction = async (session: DigitalTwinSession, action: "publisher" | "retry" | "end") => {
        setBusyId(session.id);
        setActionError(null);
        try {
            if (action === "publisher") {
                setPublisher(await digitalTwinService.publisher(session.id));
            } else if (action === "retry") {
                updateSession(await digitalTwinService.retry(session.id));
            } else {
                await digitalTwinService.end(session.id);
                setSessions(previous => previous.filter(item => item.id !== session.id));
            }
        } catch (error) {
            setActionError(errorMessage(error, "Could not update the digital twin session."));
            setRefresh(value => value + 1);
        } finally {
            setBusyId(null);
            setEndSession(null);
        }
    };

    return (
        <Container maxWidth="md" sx={{py: 2}}>
            <Stack spacing={2}>
                <Typography variant="h4" component="h1">Connected Labs</Typography>
                {unitId && (
                    <MuiLink component={Link} to={`${URL_TEACHER_UNIT}/${encodeURIComponent(unitId)}`}>
                        Back to {unitName || "cloud lab"}
                    </MuiLink>
                )}
                <Typography component="p">
                    {unitId ? "Connect this cloud lab’s telemetry to a VR headset using its existing gateway number."
                        : "Start a Digital Twin Only session for headset viewing without building cloud lab resources."}
                </Typography>
                <Stack direction={{xs: "column", sm: "row"}} spacing={1} alignItems={{sm: "center"}}>
                    {enabled && (!unitId || visibleSessions.length === 0) && (
                        <Button variant="contained" startIcon={<Add />} disabled={loading || Boolean(listError) || busyId !== null}
                            onClick={() => { setLaunchName(undefined); setStarting(true); }}>
                            {unitId ? "Enable digital twin" : "Start digital twin"}
                        </Button>
                    )}
                    <Button startIcon={<Refresh />} disabled={loading || busyId !== null}
                        onClick={() => setRefresh(value => value + 1)}>Refresh sessions</Button>
                    {unitId && (
                        <Button component={Link} to={URL_TEACHER_CONNECTED_LABS}>All digital twin sessions</Button>
                    )}
                </Stack>
                {loading && <CircularProgress aria-label="Loading digital twin sessions" size={24} />}
                {listError && <Alert severity="error">{listError}</Alert>}
                {actionError && <Alert severity="error" onClose={() => setActionError(null)}>{actionError}</Alert>}
                {!loading && !listError && !enabled && (
                    <Alert severity="info">Ask your Agoge administrator to configure digital twin access for this site.</Alert>
                )}
                {!loading && !listError && enabled && visibleSessions.length === 0 && (
                    <Typography color="text.secondary">No digital twin sessions.</Typography>
                )}
                {visibleSessions.map(session => {
                    const expired = Date.parse(session.expires_at) <= Date.now();
                    const available = enabled && session.status === "active" && !expired;
                    const monitorOpen = available && monitorSessionId === session.id;
                    const monitorId = `connection-monitor-${session.id}`;
                    return (
                        <Paper key={session.id} variant="outlined" component="section" aria-label={session.name} sx={{p: 2}}>
                            <Stack spacing={1.25}>
                                <Box sx={{display: "flex", flexWrap: "wrap", alignItems: "center", columnGap: 1}}>
                                    <Typography variant="h6" component="h2" sx={{overflowWrap: "anywhere"}}>
                                        {session.name}
                                    </Typography>
                                    <Chip size="small" label={expired && session.status === "active" ? "Expired" : statusLabels[session.status]} />
                                </Box>
                                <Typography variant="body2" color="text.secondary">
                                    {session.unit_id ? "Cloud Network Connection and Digital Twin" : "Digital Twin Only"}
                                    {` · Expires ${new Date(session.expires_at).toLocaleString()}`}
                                </Typography>
                                {available && (
                                    <>
                                        <Box sx={{display: "flex", flexWrap: "wrap", alignItems: "center", columnGap: 1}}>
                                            <Typography component="p" fontWeight={700}>Lab Connection ID</Typography>
                                            <Typography component="code" sx={{fontSize: "1.1rem"}}>
                                                {session.connection_id}
                                            </Typography>
                                            <IconButton aria-label="Copy Lab Connection ID" size="small"
                                                onClick={() => copy(session.connection_id)}><ContentCopy fontSize="small" /></IconButton>
                                        </Box>
                                        <Typography variant="body2">
                                            Share this ID with authorized students to enter in the headset app.
                                        </Typography>
                                    </>
                                )}
                                <Stack direction={{xs: "column", sm: "row"}} alignItems={{sm: "center"}} spacing={1}>
                                    {available && (
                                        <Button variant="outlined" startIcon={<MonitorHeartOutlined />}
                                            aria-expanded={monitorOpen} aria-controls={monitorOpen ? monitorId : undefined}
                                            onClick={() => setMonitorSessionId(monitorOpen ? null : session.id)}>
                                            {monitorOpen ? "Hide connection monitor" : "Monitor connections"}
                                        </Button>
                                    )}
                                    {available && (
                                        <Button variant="outlined" startIcon={<SettingsInputAntenna />} disabled={busyId !== null}
                                            onClick={() => void handleAction(session, "publisher")}>Configure publisher</Button>
                                    )}
                                    {enabled && !expired && session.status === "provisioning" && (
                                        <Button variant="outlined" disabled={busyId !== null}
                                            onClick={() => void handleAction(session, "retry")}>Retry setup</Button>
                                    )}
                                    <Button color="error" disabled={busyId !== null} onClick={() => setEndSession(session)}>
                                        {session.status === "ending" ? "Retry ending" : "End digital twin"}
                                    </Button>
                                </Stack>
                                {monitorOpen && <DigitalTwinMonitor key={session.id} id={monitorId} sessionId={session.id} />}
                            </Stack>
                        </Paper>
                    );
                })}
            </Stack>
            {starting && enabled && <StartDigitalTwinDialog key={unitId ?? "standalone"} unitId={unitId} unitName={unitName ?? launchName?.slice(0, 100)}
                onClose={() => setStarting(false)} onStart={startSession} />}
            <Dialog open={endSession !== null} onClose={busyId ? undefined : () => setEndSession(null)}
                aria-labelledby="end-digital-twin-title">
                <DialogTitle id="end-digital-twin-title">End digital twin session?</DialogTitle>
                <DialogContent>
                    <Typography>Headsets will stop receiving telemetry for {endSession?.name}.</Typography>
                </DialogContent>
                <DialogActions>
                    <Button disabled={busyId !== null} onClick={() => setEndSession(null)}>Cancel</Button>
                    <LoadingButton loading={busyId !== null} color="error" variant="contained"
                        onClick={() => endSession && void handleAction(endSession, "end")}>End session</LoadingButton>
                </DialogActions>
            </Dialog>
            {publisher && (
                <Dialog open onClose={() => setPublisher(null)} aria-labelledby="publisher-settings-title" fullWidth maxWidth="sm">
                    <DialogTitle id="publisher-settings-title">MQTT publisher settings</DialogTitle>
                    <DialogContent>
                        <Stack spacing={2} sx={{pt: 1}}>
                            <Typography>Use these settings on the device or gateway that sends lab telemetry.</Typography>
                            {[
                                {label: "Broker URL", value: publisher.broker_url},
                                {label: "Topic prefix", value: publisher.topic_root},
                                {label: "Username", value: publisher.username},
                                {label: "Password", value: publisher.password},
                            ].map(({label, value}) => (
                                <Stack direction="row" alignItems="center" spacing={1} key={label}>
                                    <TextField label={label} value={value} fullWidth InputProps={{readOnly: true}}
                                        type={label === "Password" ? "password" : "text"} />
                                    <IconButton aria-label={`Copy ${label.toLowerCase()}`} onClick={() => copy(value)}>
                                        <ContentCopy fontSize="small" />
                                    </IconButton>
                                </Stack>
                            ))}
                        </Stack>
                    </DialogContent>
                    <DialogActions><Button onClick={() => setPublisher(null)}>Done</Button></DialogActions>
                </Dialog>
            )}
        </Container>
    );
}
