import {
    Alert, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle,
    Divider, LinearProgress, Stack, Typography,
} from '@mui/material';
import {useEffect, useId, useState} from 'react';
import {labFilesService, type LabFile, type LabFileVersion} from '../../../../services/LabFiles/lab-files.service';
import {downloadLabFile, formatLabFileDate, formatLabFileSize} from './labFileDisplay';

interface Props {
    item: LabFile;
    onRestored: (item: LabFile) => void;
    onClose: () => void;
}

export const LabFileHistoryDialog = ({item, onRestored, onClose}: Props) => {
    const titleId = useId();
    const [versions, setVersions] = useState<LabFileVersion[]>([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string>();
    const [selected, setSelected] = useState<LabFileVersion>();
    const [pending, setPending] = useState(false);

    useEffect(() => {
        let active = true;
        labFilesService.versions(item.id, item.source)
            .then(result => {
                if (active) setVersions([...result].sort((first, second) => second.number - first.number));
            })
            .catch(failure => {
                if (active) setError(failure instanceof Error ? failure.message : 'Could not load version history.');
            })
            .finally(() => {
                if (active) setLoading(false);
            });
        return () => {active = false;};
    }, [item.id, item.source]);

    async function download(version: LabFileVersion) {
        setPending(true);
        setError(undefined);
        try {
            await downloadLabFile(item, version);
        } catch (failure) {
            setError(failure instanceof Error ? failure.message : 'Could not download this version.');
        } finally {
            setPending(false);
        }
    }

    async function restore() {
        if (!selected || pending) return;
        setPending(true);
        setError(undefined);
        try {
            onRestored(await labFilesService.restore(item.id, selected.id));
        } catch (failure) {
            setError(failure instanceof Error ? failure.message : 'Could not restore this version.');
        } finally {
            setPending(false);
        }
    }

    return (
        <Dialog open fullWidth maxWidth="sm" onClose={pending ? undefined : onClose} aria-labelledby={titleId}>
            <DialogTitle id={titleId}>Version history for {item.name}</DialogTitle>
            <DialogContent>
                <Stack spacing={1.5}>
                    {loading && <LinearProgress aria-label="Loading versions" />}
                    {error && <Alert severity="error">{error}</Alert>}
                    {!loading && !versions.length && !error && <Typography>No published versions yet.</Typography>}
                    {item.can_edit && !!item.checkout && versions.length > 1 && (
                        <Typography variant="body2" color="text.secondary">
                            Release the checkout before making another version current.
                        </Typography>
                    )}
                    {versions.length > 0 && <Stack divider={<Divider flexItem />} component="ul" sx={{p: 0, m: 0, listStyle: 'none'}}>
                        {versions.map(version => {
                            const current = item.current_version?.id === version.id;
                            return (
                                <Box component="li" key={version.id} sx={{py: 1.5}}>
                                    <Stack direction="row" spacing={1} alignItems="center">
                                        <Typography component="h3" fontWeight={600}>Version {version.number}</Typography>
                                        {current && <Chip label="Current" size="small" color="success" variant="outlined" />}
                                    </Stack>
                                    <Typography variant="body2" color="text.secondary" sx={{overflowWrap: 'anywhere'}}>
                                        {version.filename} · {formatLabFileSize(version.size)} · {formatLabFileDate(version.created_at)}
                                    </Typography>
                                    {version.change_note && <Typography variant="body2" sx={{my: 0.5, overflowWrap: 'anywhere'}}>
                                        {version.change_note}
                                    </Typography>}
                                    <Stack direction="row" spacing={1} sx={{mt: 0.5}}>
                                        <Button size="small" disabled={pending} onClick={() => void download(version)}
                                            aria-label={`Download version ${version.number}`}>Download</Button>
                                        {item.can_edit && !current && <Button size="small" disabled={pending || !!item.checkout}
                                            onClick={() => setSelected(version)} aria-label={`Make version ${version.number} current`}>
                                            Make current
                                        </Button>}
                                    </Stack>
                                </Box>
                            );
                        })}
                    </Stack>}
                    {selected && <Alert severity="info">
                        Version {selected.number} will become the current download for all connected sites. All published versions will remain in the history.
                    </Alert>}
                </Stack>
            </DialogContent>
            <DialogActions>
                {selected ? <>
                    <Button disabled={pending} onClick={() => setSelected(undefined)}>Cancel</Button>
                    <Button variant="contained" disabled={pending} onClick={() => void restore()}>
                        {pending ? 'Restoring…' : `Restore version ${selected.number}`}
                    </Button>
                </> : <Button disabled={pending} onClick={onClose}>Close</Button>}
            </DialogActions>
        </Dialog>
    );
};
