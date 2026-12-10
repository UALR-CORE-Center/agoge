import {PowerSettingsNew} from "@mui/icons-material";
import {LoadingButton} from "@mui/lab";
import {Alert, Paper, Stack, Typography} from "@mui/material";
import {useEffect, useState} from "react";
import {digitalTwinService, MqttPowerStatus} from "../../../services/DigitalTwin/digital-twin.service";

const powerLabels: Record<NonNullable<MqttPowerStatus["vm_status"]>, string> = {
    PROVISIONING: "Starting",
    STAGING: "Starting",
    RUNNING: "Running, broker unavailable",
    STOPPING: "Stopping",
    SUSPENDING: "Suspending",
    SUSPENDED: "Suspended",
    REPAIRING: "Repairing",
    TERMINATED: "Stopped",
};

export default function MqttBrokerControl() {
    const [power, setPower] = useState<MqttPowerStatus | null>(null);
    const [checkFailed, setCheckFailed] = useState(false);
    const [starting, setStarting] = useState(false);
    const [startError, setStartError] = useState<string | null>(null);

    useEffect(() => {
        if (starting) return;
        let closed = false;
        let timeout: number;

        const check = async () => {
            if (!document.hidden) {
                try {
                    const result = await digitalTwinService.getBrokerStatus();
                    if (closed) return;
                    setPower(result.power);
                    setCheckFailed(false);
                    if (!result.power) return;
                } catch {
                    if (closed) return;
                    setCheckFailed(true);
                }
            }
            timeout = window.setTimeout(() => void check(), 15_000);
        };

        void check();
        return () => {
            closed = true;
            window.clearTimeout(timeout);
        };
    }, [starting]);

    const start = async () => {
        setStarting(true);
        setStartError(null);
        try {
            setPower(await digitalTwinService.startBroker());
        } catch (error) {
            setStartError(error instanceof Error ? error.message : "Could not start the MQTT server.");
        } finally {
            setStarting(false);
        }
    };

    if (!power && !checkFailed && !startError) return null;

    const label = starting ? "Starting" : checkFailed || !power?.vm_status ? "Status unavailable"
        : power.broker_ready ? "Ready" : powerLabels[power.vm_status];

    return (
        <Paper variant="outlined" component="section" aria-labelledby="mqtt-server-title" sx={{p: 2}}>
            <Stack spacing={1}>
                <Stack direction={{xs: "column", sm: "row"}} justifyContent="space-between" alignItems={{sm: "center"}} spacing={1}>
                    <div>
                        <Typography component="h2" variant="subtitle1" fontWeight={700} id="mqtt-server-title">
                            Shared MQTT server
                        </Typography>
                        <Typography role="status" color="text.secondary" variant="body2">{label}</Typography>
                    </div>
                    {(starting || (!checkFailed && power?.vm_status === "TERMINATED")) && (
                        <LoadingButton size="small" variant="outlined" startIcon={<PowerSettingsNew />}
                            loading={starting} loadingPosition="start" onClick={() => void start()}
                            sx={{alignSelf: {xs: "flex-start", sm: "center"}}}>
                            Start MQTT server
                        </LoadingButton>
                    )}
                </Stack>
                {checkFailed && <Alert severity="warning">Could not refresh the MQTT server status.</Alert>}
                {startError && <Alert severity="error">{startError}</Alert>}
            </Stack>
        </Paper>
    );
}
