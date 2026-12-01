import {Refresh} from "@mui/icons-material";
import {LoadingButton} from "@mui/lab";
import {
    Alert, Box, Chip, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, Typography,
} from "@mui/material";
import {ReactNode, useEffect, useState} from "react";
import {DigitalTwinConnectionStatus, digitalTwinService} from "../../../services/DigitalTwin/digital-twin.service";

const REFRESH_DELAY_MS = 15_000;

const formatTime = (value: string | null, fallback: string) =>
    value ? new Date(value).toLocaleString() : fallback;

const connectionLabels = {connected: "Connected", disconnected: "Disconnected", unknown: "Unknown"} as const;
const headsetLabels = {
    receiving: "Recent receipt",
    connected: "Connected",
    disconnected: "Disconnected",
    quiet: "No recent report",
} as const;

function MonitorMetric({label, children}: {label: string; children: ReactNode}) {
    return (
        <Box>
            <Typography component="dt" variant="body2" color="text.secondary">{label}</Typography>
            <Typography component="dd" variant="body2" sx={{m: 0, mt: 0.5, fontWeight: 600}}>{children}</Typography>
        </Box>
    );
}

export default function DigitalTwinMonitor({id, sessionId}: {id: string; sessionId: string}) {
    const [status, setStatus] = useState<DigitalTwinConnectionStatus | null>(null);
    const [loading, setLoading] = useState(true);
    const [failed, setFailed] = useState(false);
    const [refresh, setRefresh] = useState(0);

    useEffect(() => {
        let closed = false;
        let timeout: number;

        const scheduleNextCheck = () => {
            timeout = window.setTimeout(() => {
                if (document.hidden) scheduleNextCheck();
                else void check();
            }, REFRESH_DELAY_MS);
        };

        const check = async () => {
            setLoading(true);
            try {
                const result = await digitalTwinService.monitor(sessionId);
                if (closed) return;
                setStatus(result);
                setFailed(false);
            } catch {
                if (!closed) setFailed(true);
            } finally {
                if (!closed) {
                    setLoading(false);
                    scheduleNextCheck();
                }
            }
        };

        void check();
        return () => {
            closed = true;
            window.clearTimeout(timeout);
        };
    }, [refresh, sessionId]);

    const publisherState = status?.publisher_connected === true ? "connected"
        : status?.publisher_connected === false ? "disconnected" : "unknown";

    return (
        <Box component="section" id={id} aria-labelledby={`${id}-title`} sx={{
            borderTop: 1, borderColor: "divider", pt: 1.5,
        }}>
            <Stack spacing={1.5}>
                <Stack direction={{xs: "column", sm: "row"}} justifyContent="space-between" alignItems={{sm: "center"}} spacing={0.5}>
                    <Typography component="h3" variant="subtitle1" fontWeight={700} id={`${id}-title`}>
                        Connection monitor
                    </Typography>
                    <LoadingButton size="small" startIcon={<Refresh />} loading={loading} loadingPosition="start"
                        onClick={() => setRefresh(value => value + 1)} sx={{alignSelf: {xs: "flex-start", sm: "center"}}}>
                        Refresh monitor
                    </LoadingButton>
                </Stack>
                {!status && loading && <Typography variant="body2" role="status">Checking connections…</Typography>}
                {failed && (
                    <Alert severity="warning">
                        Could not refresh connection status.{status && " Showing the last successful check."}
                    </Alert>
                )}
                {status && (
                    <>
                        <Box component="dl" sx={{
                            display: "grid", gridTemplateColumns: {xs: "repeat(2, minmax(0, 1fr))", sm: "repeat(3, minmax(0, 1fr))"},
                            rowGap: 1.5, columnGap: 2, m: 0,
                        }}>
                            <MonitorMetric label="MQTT broker">{status.broker_status === "reachable" ? "Reachable" : "Unavailable"}</MonitorMetric>
                            <MonitorMetric label="Lab publisher">{connectionLabels[publisherState]}</MonitorMetric>
                            <MonitorMetric label="Connected headsets">{status.headset_count ?? "Unavailable"}</MonitorMetric>
                            <MonitorMetric label="Last telemetry observed">
                                {formatTime(status.last_published_at, status.telemetry_status === "available" ? "None observed yet" : "Unavailable")}
                            </MonitorMetric>
                            <MonitorMetric label="Last headset receipt">
                                {formatTime(status.last_received_at, "No report yet")}
                            </MonitorMetric>
                            <MonitorMetric label="Last checked">{formatTime(status.checked_at, "Unavailable")}</MonitorMetric>
                        </Box>
                        {status.broker_status === "reachable" && status.telemetry_status === "unavailable" && (
                            <Alert severity="info">The broker responded. The telemetry check is unavailable.</Alert>
                        )}
                        {status.headsets.length > 0 && (
                            <TableContainer>
                                <Table size="small" aria-label="Headset receipt reports">
                                    <TableHead>
                                        <TableRow>
                                            <TableCell scope="col">Headset client ID</TableCell>
                                            <TableCell scope="col">Reported activity</TableCell>
                                            <TableCell scope="col">Last report</TableCell>
                                            <TableCell scope="col">Last received</TableCell>
                                        </TableRow>
                                    </TableHead>
                                    <TableBody>
                                        {status.headsets.map(headset => (
                                            <TableRow key={headset.client_id}>
                                                <TableCell component="th" scope="row" sx={{overflowWrap: "anywhere"}}>{headset.client_id}</TableCell>
                                                <TableCell>
                                                    <Chip size="small" label={headsetLabels[headset.status]}
                                                        color={headset.status === "receiving" || headset.status === "connected"
                                                            ? "success" : "default"} />
                                                </TableCell>
                                                <TableCell>{formatTime(headset.last_reported_at, "No report yet")}</TableCell>
                                                <TableCell>{formatTime(headset.last_received_at, "No report yet")}</TableCell>
                                            </TableRow>
                                        ))}
                                    </TableBody>
                                </Table>
                            </TableContainer>
                        )}
                        <Typography variant="caption" color="text.secondary">
                            Telemetry times reflect messages observed during checks. Headset activity and receipt times come from headset reports.
                        </Typography>
                    </>
                )}
            </Stack>
        </Box>
    );
}
