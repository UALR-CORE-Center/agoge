import {Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, LinearProgress, Stack, TextField, Typography} from '@mui/material';
import {type FormEvent, useEffect, useId, useRef, useState} from 'react';
import {labFilesService, type LabFile} from '../../../../services/LabFiles/lab-files.service';

interface Props {
    item: LabFile;
    userId: string;
    copyRequests: Map<string, string>;
    onCopied: (item: LabFile) => void;
    onClose: () => void;
}

export const LabFileCopyDialog = ({item, userId, copyRequests, onCopied, onClose}: Props) => {
    const titleId = useId();
    const [name, setName] = useState(`${item.name.slice(0, 88)} (site copy)`);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string>();
    const controller = useRef<AbortController>();

    useEffect(() => () => controller.current?.abort(), []);

    async function submit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        const copyName = name.trim();
        if (controller.current || !copyName) return;
        const requestKey = `agoge-lab-file-copy:${JSON.stringify([window.location.pathname, userId, item.source, item.id, copyName])}`;
        const abort = new AbortController();
        controller.current = abort;
        setBusy(true);
        setError(undefined);
        try {
            let requestId = copyRequests.get(requestKey);
            try {
                const saved = sessionStorage.getItem(requestKey);
                if (!requestId && saved && /^[a-f0-9]{32}$/.test(saved)) requestId = saved;
            } catch {
                // The in-memory request ID also supports retry when browser storage is unavailable.
            }
            requestId ??= crypto.randomUUID().replace(/-/g, '');
            copyRequests.set(requestKey, requestId);
            try {
                sessionStorage.setItem(requestKey, requestId);
            } catch {
                // The in-memory request ID is enough for this page session.
            }
            while (!abort.signal.aborted) {
                const result = await labFilesService.copy(item.id, copyName, requestId, item.source);
                abort.signal.throwIfAborted();
                if (result.status === 'ready') {
                    copyRequests.delete(requestKey);
                    try {
                        sessionStorage.removeItem(requestKey);
                    } catch {
                        // Browser storage can be disabled.
                    }
                    onCopied(result.item);
                    return;
                }
                await new Promise(resolve => setTimeout(resolve, 1000));
            }
            abort.signal.throwIfAborted();
        } catch (failure) {
            setError(abort.signal.aborted
                ? 'Copy paused. Choose Retry copy to continue.'
                : (failure instanceof Error ? failure.message : 'Could not copy this file. Try again.'));
        } finally {
            controller.current = undefined;
            setBusy(false);
        }
    }

    return (
        <Dialog open fullWidth maxWidth="sm" onClose={busy ? undefined : onClose} aria-labelledby={titleId}>
            <form onSubmit={submit}>
                <DialogTitle id={titleId}>Create an editable copy of {item.name}</DialogTitle>
                <DialogContent>
                    <Stack spacing={2} sx={{mt: 0.5}}>
                        <Typography>
                            The copy will be available to all connected sites. Your site will manage the copy, and it will be checked out to you.
                        </Typography>
                        <TextField label="Name" value={name} onChange={event => setName(event.target.value)}
                            autoFocus required disabled={busy} inputProps={{maxLength: 100}} />
                        {busy && <Stack spacing={1}>
                            <Typography role="status" variant="body2">Copying the current version</Typography>
                            <LinearProgress aria-label="Copying lab file" />
                        </Stack>}
                        {error && <Alert severity="error">{error}</Alert>}
                    </Stack>
                </DialogContent>
                <DialogActions>
                    {busy ? <Button onClick={() => controller.current?.abort()}>Pause copy</Button>
                        : <Button onClick={onClose}>Close</Button>}
                    <Button type="submit" variant="contained" disabled={busy || !name.trim()}>
                        {busy ? 'Copying…' : (error ? 'Retry copy' : 'Create editable copy')}
                    </Button>
                </DialogActions>
            </form>
        </Dialog>
    );
};
