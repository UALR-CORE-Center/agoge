import {
    Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, LinearProgress,
    MenuItem, Stack, TextField, Typography,
} from '@mui/material';
import {type FormEvent, useEffect, useId, useRef, useState} from 'react';
import {
    labFilesService, type LabFileCreate, type LabFile, type LabFileKind, type LabFileUploadProgress,
} from '../../../../services/LabFiles/lab-files.service';

export const labFileKindLabels: Record<LabFileKind, string> = {
    raspberry_pi_image: 'Raspberry Pi image',
    configuration: 'Configuration file',
    other: 'Other file',
};

const uploadLabels: Record<LabFileUploadProgress['phase'], string> = {
    preparing: 'Preparing file',
    uploading: 'Uploading file',
    verifying: 'Verifying and publishing',
};

interface Props {
    item?: LabFile;
    onDraft: (item: LabFile) => void;
    onPublished: (item: LabFile) => void;
    onClose: () => void;
}

export const LabFileUploadDialog = ({item, onDraft, onPublished, onClose}: Props) => {
    const titleId = useId();
    const [draft, setDraft] = useState(item);
    const [name, setName] = useState('');
    const [description, setDescription] = useState('');
    const [kind, setKind] = useState<LabFileKind>('raspberry_pi_image');
    const [board, setBoard] = useState('');
    const [architecture, setArchitecture] = useState('');
    const [file, setFile] = useState<File>();
    const [changeNote, setChangeNote] = useState('');
    const [error, setError] = useState<string>();
    const [progress, setProgress] = useState<LabFileUploadProgress>();
    const controller = useRef<AbortController>();
    const busy = progress !== undefined;

    useEffect(() => () => controller.current?.abort(), []);

    async function submit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        if (!file || controller.current) return;
        if (file.size === 0) {
            setError('Choose a file with content.');
            return;
        }
        if (!draft && !name.trim()) {
            setError('Enter a file name.');
            return;
        }
        if (!draft && kind === 'raspberry_pi_image' && (!board.trim() || !architecture.trim())) {
            setError('Enter the board model and architecture.');
            return;
        }
        if (draft?.current_version && !changeNote.trim()) {
            setError('Enter a brief change note.');
            return;
        }

        const abort = new AbortController();
        controller.current = abort;
        setError(undefined);
        setProgress({phase: 'preparing', loaded: 0, total: file.size});
        try {
            let destination = draft;
            if (!destination) {
                const request: LabFileCreate = {name: name.trim(), description: description.trim(), kind};
                if (kind === 'raspberry_pi_image') {
                    request.board_model = board.trim();
                    request.architecture = architecture.trim();
                }
                destination = await labFilesService.create(request);
                setDraft(destination);
                onDraft(destination);
            }
            abort.signal.throwIfAborted();
            const published = await labFilesService.uploadVersion(destination.id, file, changeNote.trim(), {
                signal: abort.signal,
                onProgress: setProgress,
            });
            onPublished(published);
        } catch (failure) {
            setError(abort.signal.aborted
                ? 'Upload paused. Choose Retry upload to continue.'
                : (failure instanceof Error ? failure.message : 'Could not upload the file. Try again.'));
        } finally {
            controller.current = undefined;
            setProgress(undefined);
        }
    }

    const determinate = progress?.phase === 'uploading' && progress.total > 0;
    const percentage = progress && determinate ? Math.min(100, Math.floor(100 * progress.loaded / progress.total)) : undefined;

    return (
        <Dialog open fullWidth maxWidth="sm" onClose={busy ? undefined : onClose} aria-labelledby={titleId}>
            <form onSubmit={submit}>
                <DialogTitle id={titleId}>{item ? `Check in ${item.name}` : 'Upload a lab file'}</DialogTitle>
                <DialogContent>
                    <Stack spacing={2} sx={{mt: 0.5}}>
                        <Typography variant="body2" color="text.secondary">
                            The published file will be available to all connected sites. Your site manages its versions.
                        </Typography>
                        {!draft && <>
                            <TextField label="Name" value={name} onChange={event => setName(event.target.value)}
                                required disabled={busy} inputProps={{maxLength: 100}} autoFocus />
                            <TextField select label="File type" value={kind}
                                onChange={event => setKind(event.target.value as LabFileKind)} disabled={busy}>
                                {Object.entries(labFileKindLabels).map(([value, label]) => (
                                    <MenuItem key={value} value={value}>{label}</MenuItem>
                                ))}
                            </TextField>
                            {kind === 'raspberry_pi_image' && (
                                <Stack direction={{xs: 'column', sm: 'row'}} spacing={2}>
                                    <TextField label="Board model" placeholder="Raspberry Pi 5" value={board}
                                        onChange={event => setBoard(event.target.value)} required disabled={busy} fullWidth
                                        inputProps={{maxLength: 80}} />
                                    <TextField label="Architecture" placeholder="arm64" value={architecture}
                                        onChange={event => setArchitecture(event.target.value)} required disabled={busy}
                                        fullWidth inputProps={{maxLength: 80}} />
                                </Stack>
                            )}
                            <TextField label="Description" value={description} onChange={event => setDescription(event.target.value)}
                                multiline minRows={2} disabled={busy} inputProps={{maxLength: 1000}} />
                        </>}
                        <TextField type="file" label="File" InputLabelProps={{shrink: true}} required disabled={busy}
                            onChange={event => setFile((event.target as HTMLInputElement).files?.[0])} />
                        <TextField label="Change note" value={changeNote} onChange={event => setChangeNote(event.target.value)}
                            multiline minRows={2} required={Boolean(draft?.current_version)} disabled={busy}
                            inputProps={{maxLength: 500}} />
                        {progress && <Stack spacing={1}>
                            <Typography role="status" variant="body2">
                                {uploadLabels[progress.phase]}{percentage !== undefined ? ` (${percentage}%)` : ''}
                            </Typography>
                            <LinearProgress variant={determinate ? 'determinate' : 'indeterminate'}
                                value={percentage} aria-label={uploadLabels[progress.phase]} />
                        </Stack>}
                        {error && <Alert severity="error">{error}</Alert>}
                    </Stack>
                </DialogContent>
                <DialogActions>
                    {busy && progress.phase !== 'verifying'
                        ? <Button onClick={() => controller.current?.abort()}>Pause upload</Button>
                        : <Button onClick={onClose} disabled={busy}>Close</Button>}
                    <Button type="submit" variant="contained" disabled={busy || !file}>
                        {error ? 'Retry upload' : (item ? 'Check in' : 'Upload and publish')}
                    </Button>
                </DialogActions>
            </form>
        </Dialog>
    );
};
