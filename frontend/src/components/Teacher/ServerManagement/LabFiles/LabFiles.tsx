import {
    Alert, Box, Button, Chip, LinearProgress, Paper, Stack, Table, TableBody, TableCell,
    TableContainer, TableHead, TableRow, TextField, Typography,
} from '@mui/material';
import {FileUploadOutlined, RefreshOutlined} from '@mui/icons-material';
import {useEffect, useRef, useState} from 'react';
import {Link} from 'react-router-dom';
import HttpError from '../../../Common/Errors/HttpError';
import {labFilesService, type LabFile} from '../../../../services/LabFiles/lab-files.service';
import {LabFileCopyDialog} from './LabFileCopyDialog';
import {LabFileHistoryDialog} from './LabFileHistoryDialog';
import {LabFileUploadDialog, labFileKindLabels} from './LabFileUploadDialog';
import {downloadLabFile, formatLabFileDate, formatLabFileSize} from './labFileDisplay';

type FileDialog = {type: 'upload'; item?: LabFile} | {type: 'copy' | 'history'; item: LabFile};

const fileKey = (file: LabFile) => `${file.source}-${file.id}`;

const LabFiles = ({active, userId, adminSettingsPath}: {active: boolean; userId: string; adminSettingsPath?: string}) => {
    const [files, setFiles] = useState<LabFile[]>([]);
    const [filter, setFilter] = useState('');
    const [loading, setLoading] = useState(true);
    const [reload, setReload] = useState(0);
    const [loadError, setLoadError] = useState<string>();
    const [actionError, setActionError] = useState<string>();
    const [notice, setNotice] = useState<string>();
    const [working, setWorking] = useState<string>();
    const [dialog, setDialog] = useState<FileDialog>();
    const copyRequests = useRef(new Map<string, string>());

    useEffect(() => {
        if (!active) return;
        let current = true;
        setLoading(true);
        setLoadError(undefined);
        labFilesService.list()
            .then(result => {if (current) setFiles(result);})
            .catch(failure => {
                if (current) setLoadError(failure instanceof Error ? failure.message : 'Could not load lab files.');
            })
            .finally(() => {if (current) setLoading(false);});
        return () => {current = false;};
    }, [active, reload]);

    function updateFile(item: LabFile) {
        setFiles(previous => [item, ...previous.filter(file => fileKey(file) !== fileKey(item))]);
    }

    function openDialog(next: FileDialog) {
        setActionError(undefined);
        setNotice(undefined);
        setDialog(next);
    }

    async function act(item: LabFile, operation: 'checkout' | 'cancel' | 'download' | 'verify') {
        if (working || loading) return;
        setWorking(fileKey(item));
        setActionError(undefined);
        setNotice(undefined);
        try {
            if (operation === 'checkout') {
                const checkedOut = await labFilesService.checkout(item.id);
                updateFile(checkedOut);
                if (checkedOut.current_version) await downloadLabFile(checkedOut, checkedOut.current_version);
            } else if (operation === 'cancel') {
                updateFile(await labFilesService.cancelCheckout(item.id));
            } else if (operation === 'verify' && item.pending_upload) {
                updateFile(await labFilesService.verifyPendingUpload(item.id, item.pending_upload.id));
                setNotice(`${item.pending_upload.filename} was verified and published.`);
            } else if (item.current_version) {
                await downloadLabFile(item, item.current_version);
            }
        } catch (failure) {
            if (operation === 'verify' && failure instanceof HttpError && failure.code === 'lab_file_upload_incomplete') {
                setActionError('Cloud Storage has no completed file for this upload yet. Resume it in the original upload dialog if it is still open. If you closed it, choose Check in to upload the file again.');
            } else {
                setActionError(failure instanceof Error ? failure.message : 'Could not complete the file action. Try again.');
            }
        } finally {
            setWorking(undefined);
        }
    }

    function finish(item: LabFile, message: string) {
        updateFile(item);
        setNotice(message);
        setDialog(undefined);
    }

    const query = filter.trim().toLowerCase();
    const visibleFiles = files.filter(item => [
        item.name, item.description, item.board_model, item.architecture, item.current_version?.filename,
        labFileKindLabels[item.kind], item.owner_project,
    ].some(value => value?.toLowerCase().includes(query)))
        .sort((first, second) => first.name.localeCompare(second.name));
    const busy = Boolean(working) || loading;

    return (
        <Stack spacing={2} sx={{px: {xs: 1, sm: 2}, pb: 2}}>
            <Stack direction={{xs: 'column', sm: 'row'}} spacing={1} alignItems={{sm: 'center'}}>
                <TextField size="small" label="Search lab files" value={filter}
                    onChange={event => setFilter(event.target.value)} sx={{flexGrow: 1, maxWidth: {sm: 360}}} />
                <Box sx={{flexGrow: 1}} />
                <Button startIcon={<RefreshOutlined />} disabled={busy}
                    onClick={() => setReload(previous => previous + 1)}>Refresh</Button>
                <Button variant="contained" startIcon={<FileUploadOutlined />} disabled={busy || !!loadError}
                    onClick={() => openDialog({type: 'upload'})}>Upload file</Button>
            </Stack>
            {loading && <LinearProgress aria-label="Loading lab files" />}
            {loadError && (
                <Alert severity="error" action={adminSettingsPath && (
                    <Button component={Link} to={adminSettingsPath} color="inherit" size="small">
                        Open project settings
                    </Button>
                )}>
                    {loadError}
                </Alert>
            )}
            {actionError && <Alert severity="error" onClose={() => setActionError(undefined)}>{actionError}</Alert>}
            {notice && <Alert severity="success" onClose={() => setNotice(undefined)}>{notice}</Alert>}
            {!loading && !loadError && !visibleFiles.length && (
                <Typography color="text.secondary">
                    {query ? 'No lab files match your search.' : 'No lab files yet. Upload a Raspberry Pi image or configuration file to get started.'}
                </Typography>
            )}
            {visibleFiles.length > 0 && (
                <TableContainer component={Paper} variant="outlined">
                    <Table size="small" aria-label="Lab files" sx={{minWidth: 660, '& td, & th': {verticalAlign: 'top', py: 1.5}}}>
                        <TableHead>
                            <TableRow>
                                <TableCell>File</TableCell>
                                <TableCell>Published version</TableCell>
                                <TableCell>Status</TableCell>
                                <TableCell>Actions</TableCell>
                            </TableRow>
                        </TableHead>
                        <TableBody>
                            {visibleFiles.map(item => (
                                <TableRow key={fileKey(item)}>
                                    <TableCell component="th" scope="row" sx={{minWidth: 160, maxWidth: 360, overflowWrap: 'anywhere'}}>
                                        <Typography fontWeight={600}>{item.name}</Typography>
                                        <Typography variant="body2" color="text.secondary">
                                            {[labFileKindLabels[item.kind], item.board_model, item.architecture].filter(Boolean).join(' · ')}
                                        </Typography>
                                        {item.description && <Typography variant="body2" sx={{mt: 0.5}}>{item.description}</Typography>}
                                        <Chip size="small" variant="outlined" sx={{mt: 0.75}}
                                            label={item.can_edit ? 'Managed by this site' : `Managed by ${item.owner_project ?? 'a shared-project administrator'}`} />
                                    </TableCell>
                                    <TableCell sx={{minWidth: 125, maxWidth: 215, overflowWrap: 'anywhere'}}>
                                        {item.current_version ? <>
                                            <Typography variant="body2" fontWeight={600}>Version {item.current_version.number}</Typography>
                                            <Typography variant="body2" color="text.secondary">{item.current_version.filename}</Typography>
                                            <Typography variant="body2" color="text.secondary">{formatLabFileSize(item.current_version.size)}</Typography>
                                        </> : <Typography variant="body2" color="text.secondary">Awaiting first upload</Typography>}
                                    </TableCell>
                                    <TableCell sx={{minWidth: 120, maxWidth: 200, overflowWrap: 'anywhere'}}>
                                        <Typography variant="body2" fontWeight={600}>
                                            {item.checkout
                                                ? (item.checkout.mine ? 'Checked out by you' : `Checked out by ${item.checkout.by}`)
                                                : (item.current_version ? 'Ready' : 'Draft')}
                                        </Typography>
                                        {item.checkout && <Typography variant="body2" color="text.secondary">
                                            Until {formatLabFileDate(item.checkout.expires_at, true)}
                                        </Typography>}
                                        {item.pending_upload && <Typography variant="body2" color="text.secondary">
                                            Pending upload · {item.pending_upload.filename}
                                        </Typography>}
                                    </TableCell>
                                    <TableCell sx={{minWidth: 230, maxWidth: 320}}>
                                        <Stack direction="row" gap={0.5} flexWrap="wrap">
                                            {!item.can_edit && item.current_version && (
                                                <Button size="small" variant="outlined" disabled={busy}
                                                    onClick={() => openDialog({type: 'copy', item})}>Create editable copy</Button>
                                            )}
                                            {item.can_edit && !item.checkout && (
                                                <Button size="small" variant="outlined" disabled={busy}
                                                    aria-label={`Check out ${item.name}`}
                                                    onClick={() => void act(item, 'checkout')}>Check out</Button>
                                            )}
                                            {item.can_edit && item.checkout?.mine && <>
                                                {item.pending_upload && (
                                                    <Button size="small" variant="outlined" disabled={busy}
                                                        aria-label={`Verify and publish ${item.pending_upload.filename}`}
                                                        onClick={() => void act(item, 'verify')}>Verify and publish</Button>
                                                )}
                                                <Button size="small" variant="outlined" disabled={busy}
                                                    aria-label={`Check in ${item.name}`}
                                                    onClick={() => openDialog({type: 'upload', item})}>Check in</Button>
                                                <Button size="small" disabled={busy} aria-label={`Cancel checkout for ${item.name}`}
                                                    onClick={() => void act(item, 'cancel')}>Cancel checkout</Button>
                                            </>}
                                            {item.current_version && <>
                                                <Button size="small" disabled={busy} aria-label={`Download ${item.name}`}
                                                    onClick={() => void act(item, 'download')}>Download</Button>
                                                <Button size="small" disabled={busy} aria-label={`Version history for ${item.name}`}
                                                    onClick={() => openDialog({type: 'history', item})}>Version history</Button>
                                            </>}
                                        </Stack>
                                        {working === fileKey(item) && <LinearProgress sx={{mt: 0.75}}
                                            aria-label={`Working on ${item.name}`} />}
                                    </TableCell>
                                </TableRow>
                            ))}
                        </TableBody>
                    </Table>
                </TableContainer>
            )}
            {dialog?.type === 'upload' && <LabFileUploadDialog item={dialog.item} onDraft={updateFile}
                onPublished={item => finish(item, `${item.name} was published for all connected sites.`)} onClose={() => {
                    setDialog(undefined);
                    setReload(previous => previous + 1);
                }} />}
            {dialog?.type === 'copy' && <LabFileCopyDialog item={dialog.item} userId={userId} copyRequests={copyRequests.current}
                onClose={() => setDialog(undefined)}
                onCopied={item => {
                    setFilter('');
                    finish(item, `${item.name} was copied to the shared catalog. Your site manages the copy.`);
                }} />}
            {dialog?.type === 'history' && <LabFileHistoryDialog item={dialog.item} onClose={() => setDialog(undefined)}
                onRestored={item => finish(item, `Version ${item.current_version?.number} of ${item.name} is now current for all connected sites.`)} />}
        </Stack>
    );
};

export default LabFiles;
