import {
    Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, LinearProgress,
    MenuItem, Stack, TextField, Typography,
} from '@mui/material';
import {type FormEvent, useEffect, useId, useRef, useState} from 'react';
import HttpError from '../../../Common/Errors/HttpError';
import {
    labFilesService, type LabFileCreate, type LabFile, type LabFileKind, type LabFileUploadProgress,
} from '../../../../services/LabFiles/lab-files.service';
import {LabFileUploadExpired} from '../../../../services/LabFiles/lab-files-upload';
import {formatLabFileSize} from './labFileDisplay';

export const labFileKindLabels: Record<LabFileKind, string> = {
    raspberry_pi_image: 'Raspberry Pi image',
    configuration: 'Configuration file',
    other: 'Other file',
};

const uploadLabels: Record<LabFileUploadProgress['phase'], string> = {
    preparing: 'Preparing file',
    starting: 'Starting upload',
    uploading: 'Uploading file',
    checking: 'Checking saved upload progress',
    retrying: 'Waiting to retry',
    offline: 'Waiting for a connection',
    verifying: 'Verifying and publishing',
};

const retryLabels = {
    retry: 'Retry upload',
    resume: 'Resume upload',
    verify: 'Retry verification',
    restart: 'Start new upload',
};

const percentFormat = new Intl.NumberFormat(undefined, {style: 'percent', maximumFractionDigits: 1});

interface UploadFailure {
    message: string;
    action?: keyof typeof retryLabels;
    paused?: boolean;
}

function RetryCountdown({retryAt}: {retryAt: number}) {
    const [now, setNow] = useState(Date.now);
    const seconds = Math.max(0, Math.ceil((retryAt - now) / 1000));

    useEffect(() => {
        const interval = window.setInterval(() => setNow(Date.now()), 1000);
        return () => window.clearInterval(interval);
    }, []);

    return <Typography variant="body2" color="text.secondary">
        {seconds > 0 ? `Next attempt in ${seconds} s` : 'Retrying shortly…'}
    </Typography>;
}

function UploadProgressFeedback({progress, busy}: {progress: LabFileUploadProgress; busy: boolean}) {
    const preparing = progress.phase === 'preparing';
    const transferring = progress.phase !== 'starting' && !preparing;
    const rate = progress.bytesPerSecond ?? 0;
    const percentage = progress.total > 0 ? Math.min(100, 100 * progress.loaded / progress.total) : 0;
    const remaining = progress.total - progress.loaded;
    const sent = busy && progress.phase === 'uploading' ? progress.sent : undefined;
    const sentPercentage = sent !== undefined && progress.total > 0
        ? Math.min(100, Math.max(percentage, 100 * sent / progress.total)) : undefined;
    const showConfirmedProgress = preparing || (transferring && (progress.phase !== 'verifying' || !busy));

    return <Stack spacing={0.75}>
        <Typography role="status" variant="body2" fontWeight={600}>
            {busy ? uploadLabels[progress.phase] : `Last step · ${uploadLabels[progress.phase]}`}
        </Typography>
        {busy && progress.message && <Typography variant="body2">{progress.message}</Typography>}
        {showConfirmedProgress ? (
            <LinearProgress variant={sentPercentage !== undefined ? 'buffer' : 'determinate'}
                value={percentage} valueBuffer={sentPercentage}
                aria-label={preparing ? 'File preparation progress' : 'Cloud Storage confirmed progress'} />
        ) : busy && <LinearProgress aria-label={uploadLabels[progress.phase]} />}
        {(preparing || transferring) && <Typography variant="body2">
            {formatLabFileSize(progress.loaded)} of {formatLabFileSize(progress.total)} {preparing ? 'checked' : 'confirmed by Cloud Storage'}
            {' · '}{percentFormat.format((remaining > 0 ? Math.min(99.9, percentage) : percentage) / 100)}
            {transferring && percentage >= 99 && remaining > 0 && ` · ${formatLabFileSize(remaining)} awaiting confirmation`}
        </Typography>}
        {sent !== undefined && <Typography variant="body2" color="text.secondary">
            {formatLabFileSize(sent)} sent{rate > 0 && ` · ${formatLabFileSize(rate)}/s`}
        </Typography>}
        {busy && progress.retryAt !== undefined && <RetryCountdown key={progress.retryAt} retryAt={progress.retryAt} />}
    </Stack>;
}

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
    const [error, setError] = useState<UploadFailure>();
    const [progress, setProgress] = useState<LabFileUploadProgress>();
    const [busy, setBusy] = useState(false);
    const controller = useRef<AbortController>();
    const currentProgress = useRef<LabFileUploadProgress>();
    const lockSelection = busy || error?.action === 'resume' || error?.action === 'verify';

    useEffect(() => () => controller.current?.abort(), []);

    function updateProgress(next?: LabFileUploadProgress) {
        currentProgress.current = next;
        setProgress(next);
    }

    function resetFeedback() {
        updateProgress();
        setError(undefined);
    }

    async function submit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        if (!file || controller.current) return;
        if (file.size === 0) {
            setError({message: 'Choose a file with content.'});
            return;
        }
        if (!draft && !name.trim()) {
            setError({message: 'Enter a file name.'});
            return;
        }
        if (!draft && kind === 'raspberry_pi_image' && (!board.trim() || !architecture.trim())) {
            setError({message: 'Enter the board model and architecture.'});
            return;
        }
        if (draft?.current_version && !changeNote.trim()) {
            setError({message: 'Enter a brief change note.'});
            return;
        }

        const abort = new AbortController();
        controller.current = abort;
        setBusy(true);
        if (!currentProgress.current || error?.action === 'restart' || error?.action === 'retry') {
            updateProgress({phase: 'starting', loaded: 0, total: file.size});
        }
        setError(undefined);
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
                onProgress: updateProgress,
            });
            onPublished(published);
        } catch (failure) {
            const phase = currentProgress.current?.phase;
            const retryVerification = failure instanceof HttpError && failure.code === 'lab_file_verify_retry';
            const action = failure instanceof LabFileUploadExpired ? 'restart'
                : retryVerification ? 'verify'
                : phase === 'starting' || phase === 'preparing' || phase === 'verifying' ? 'retry' : 'resume';
            setError(abort.signal.aborted
                ? {message: 'Upload paused. Select Resume upload to continue.', action: 'resume', paused: true}
                : {message: failure instanceof Error ? failure.message : 'Could not upload the file. Try again.', action});
        } finally {
            controller.current = undefined;
            setBusy(false);
        }
    }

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
                        <TextField type="file" label="File" InputLabelProps={{shrink: true}} required disabled={lockSelection}
                            onChange={event => {
                                setFile((event.target as HTMLInputElement).files?.[0]);
                                resetFeedback();
                            }} />
                        <TextField label="Change note" value={changeNote} onChange={event => {
                            setChangeNote(event.target.value);
                            if (event.target.value.trim() !== changeNote.trim()) resetFeedback();
                        }}
                            multiline minRows={2} required={Boolean(draft?.current_version)} disabled={lockSelection}
                            inputProps={{maxLength: 500}} />
                        {progress && <UploadProgressFeedback progress={progress} busy={busy} />}
                        {error && <Alert severity={error.paused ? 'info' : 'error'}>{error.message}</Alert>}
                    </Stack>
                </DialogContent>
                <DialogActions>
                    {busy && progress?.phase !== 'verifying'
                        ? <Button onClick={() => controller.current?.abort()}>Pause upload</Button>
                        : <Button onClick={onClose} disabled={busy}>Close</Button>}
                    <Button type="submit" variant="contained" disabled={busy || !file}>
                        {error?.action ? retryLabels[error.action] : (item ? 'Check in' : 'Upload and publish')}
                    </Button>
                </DialogActions>
            </form>
        </Dialog>
    );
};
