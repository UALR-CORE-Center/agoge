import {LoadingButton} from "@mui/lab";
import {Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, Stack, TextField} from "@mui/material";
import {FormEvent, useId, useState} from "react";
import {DigitalTwinRequest} from "../../../services/DigitalTwin/digital-twin.service";

interface Props {
    unitId: string | null;
    unitName?: string;
    onClose: () => void;
    onStart: (request: DigitalTwinRequest) => Promise<void>;
}

export default function StartDigitalTwinDialog({unitId, unitName, onClose, onStart}: Props) {
    const titleId = useId();
    const [name, setName] = useState(unitName ?? "");
    const [duration, setDuration] = useState("2");
    const [visitors, setVisitors] = useState("");
    const [requestId] = useState(() => crypto.randomUUID().replaceAll("-", ""));
    const [pending, setPending] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const emails = [...new Set(visitors.toLowerCase().split(/[\s,;]+/).filter(Boolean))];
    const invalidEmail = emails.some(email => !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email));
    const tooManyEmails = emails.length > 100;
    const validViewers = !invalidEmail && !tooManyEmails;
    const validDuration = Number.isInteger(Number(duration)) && Number(duration) >= 1 && Number(duration) <= 24;

    const handleSubmit = async (event: FormEvent) => {
        event.preventDefault();
        if (!name.trim() || !validDuration || !validViewers || pending) return;
        setError(null);
        setPending(true);
        try {
            await onStart({name: name.trim(), duration_hours: Number(duration), viewer_emails: emails,
                request_id: requestId, ...(unitId ? {unit_id: unitId} : {})});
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
                        <TextField autoFocus required label="Session name" value={name} disabled={pending}
                            onChange={event => setName(event.target.value)} inputProps={{maxLength: 100}} />
                        <TextField required label="Duration (hours)" type="number" value={duration} disabled={pending}
                            onChange={event => setDuration(event.target.value)} inputProps={{min: 1, max: 24, step: 1}}
                            helperText={unitId ? "The digital twin ends by the cloud lab’s expiration." : undefined} />
                        <TextField label="Viewer emails" multiline minRows={2} value={visitors} disabled={pending}
                            onChange={event => setVisitors(event.target.value)} error={!validViewers}
                            helperText={invalidEmail ? "Enter valid email addresses separated by commas or new lines."
                                : tooManyEmails ? "Enter up to 100 viewer emails."
                                    : "Enter the students’ Agoge sign-in emails. Separate addresses with commas or new lines."} />
                        {error && <Alert severity="error">{error}</Alert>}
                    </Stack>
                </DialogContent>
                <DialogActions>
                    <Button onClick={onClose} disabled={pending}>Cancel</Button>
                    <LoadingButton type="submit" variant="contained" loading={pending}
                        disabled={!name.trim() || !validDuration || !validViewers}>Start session</LoadingButton>
                </DialogActions>
            </form>
        </Dialog>
    );
}
