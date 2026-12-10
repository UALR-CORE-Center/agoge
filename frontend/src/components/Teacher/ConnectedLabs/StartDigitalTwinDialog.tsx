import {LoadingButton} from "@mui/lab";
import {Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, Stack, TextField} from "@mui/material";
import {FormEvent, useEffect, useId, useState} from "react";
import {DigitalTwinPhysicalLab, DigitalTwinRequest, digitalTwinService} from "../../../services/DigitalTwin/digital-twin.service";

interface Props {
    unitId: string | null;
    unitName?: string;
    preferredLabId?: string;
    onClose: () => void;
    onStart: (request: DigitalTwinRequest) => Promise<void>;
}

export default function StartDigitalTwinDialog({unitId, unitName, preferredLabId, onClose, onStart}: Props) {
    const titleId = useId();
    const [name, setName] = useState(unitName ?? "");
    const [duration, setDuration] = useState("2");
    const [physicalLabs, setPhysicalLabs] = useState<DigitalTwinPhysicalLab[]>([]);
    const [physicalLabId, setPhysicalLabId] = useState("");
    const [loadingLabs, setLoadingLabs] = useState(true);
    const [labError, setLabError] = useState<string | null>(null);
    const [retry, setRetry] = useState(0);
    const [requestId] = useState(() => crypto.randomUUID().replaceAll("-", ""));
    const [pending, setPending] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const selectedLab = physicalLabs.find(lab => lab.id === physicalLabId);
    const validDuration = Number.isInteger(Number(duration)) && Number(duration) >= 1 && Number(duration) <= 24;
    const canStart = Boolean(selectedLab && name.trim() && validDuration && !loadingLabs && !labError && !pending);

    useEffect(() => {
        let active = true;
        setLoadingLabs(true);
        setLabError(null);
        digitalTwinService.listPhysicalLabs().then(labs => {
            if (!active) return;
            setPhysicalLabs(labs);
            setPhysicalLabId(labs.find(lab => lab.id === preferredLabId)?.id ?? "");
        }).catch(err => {
            if (active) setLabError(err instanceof Error ? err.message : "Could not load physical labs.");
        }).finally(() => {
            if (active) setLoadingLabs(false);
        });
        return () => { active = false; };
    }, [preferredLabId, retry]);

    const handleSubmit = async (event: FormEvent) => {
        event.preventDefault();
        if (!canStart) return;
        setError(null);
        setPending(true);
        try {
            await onStart({name: name.trim(), duration_hours: Number(duration),
                physical_lab_id: physicalLabId, request_id: requestId, ...(unitId ? {unit_id: unitId} : {})});
        } catch (err) {
            setError(err instanceof Error ? err.message : "Could not start the digital twin.");
        } finally {
            setPending(false);
        }
    };

    return (
        <Dialog open onClose={pending ? undefined : onClose} aria-labelledby={titleId} maxWidth="sm" fullWidth>
            <form onSubmit={handleSubmit}>
                <DialogTitle id={titleId}>{unitId ? "Enable digital twin" : "Start Digital Twin Only session"}</DialogTitle>
                <DialogContent>
                    <Stack spacing={2} sx={{pt: 1}}>
                        {labError && <Alert severity="error" action={<Button color="inherit" onClick={() => setRetry(value => value + 1)}>Retry</Button>}>
                            {labError}
                        </Alert>}
                        {!loadingLabs && !labError && physicalLabs.length === 0 && <Alert severity="info">
                            Ask a hub administrator to configure digital twin telemetry for a physical lab and authorize this site.
                        </Alert>}
                        <TextField select required label="Physical lab" value={physicalLabId}
                            disabled={pending || loadingLabs || Boolean(labError) || physicalLabs.length === 0}
                            onChange={event => setPhysicalLabId(event.target.value)}
                            SelectProps={{native: true}} InputLabelProps={{shrink: true}}
                            helperText={loadingLabs ? "Loading physical labs…" : selectedLab
                                ? "Headsets enter this lab’s MQTT topic ID as the Lab Connection ID."
                                : "Choose the lab that publishes telemetry for this session."}>
                            <option value="" disabled>Select a physical lab</option>
                            {physicalLabs.map(lab => <option key={lab.id} value={lab.id}>{lab.name} · {lab.mqtt_topic_id}</option>)}
                        </TextField>
                        <TextField autoFocus required label="Session name" value={name} disabled={pending}
                            onChange={event => setName(event.target.value)} inputProps={{maxLength: 100}} />
                        <TextField required label="Duration (hours)" type="number" value={duration} disabled={pending}
                            onChange={event => setDuration(event.target.value)} inputProps={{min: 1, max: 24, step: 1}}
                            helperText={unitId ? "The digital twin ends by the cloud lab’s expiration." : undefined} />
                        {error && <Alert severity="error">{error}</Alert>}
                    </Stack>
                </DialogContent>
                <DialogActions>
                    <Button onClick={onClose} disabled={pending}>Cancel</Button>
                    <LoadingButton type="submit" variant="contained" loading={pending}
                        disabled={!canStart}>Start session</LoadingButton>
                </DialogActions>
            </form>
        </Dialog>
    );
}
