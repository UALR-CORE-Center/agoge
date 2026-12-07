import ComputerIcon from '@mui/icons-material/Computer';
import PublicIcon from '@mui/icons-material/Public';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import {
    Alert, Button, Chip, Dialog, DialogActions, DialogContent, DialogContentText, DialogTitle, Link,
    Menu, MenuItem, Paper, Stack, Typography,
} from '@mui/material';
import type {GridColDef} from '@mui/x-data-grid';
import {useModal} from 'mui-modal-provider';
import {useCallback, useEffect, useId, useMemo, useRef, useState} from 'react';
import {useNavigate} from 'react-router-dom';

import {useAuthContext} from '../../../context/AuthContext';
import {usePolling} from '../../../hooks/usePolling';
import {URL_TEACHER_SERVERS_CREATE, URL_TEACHER_SERVERS_EDITOR} from '../../../router/urls';
import type {AgogeImage} from '../../../services/Server/image.model';
import {imageService} from '../../../services/Server/image.service';
import type {NestedBuildStatus} from '../../../services/Server/nested.model';
import {nestedService} from '../../../services/Server/nested.service';
import {ImageStates, ServerStates} from '../../../types/AgogeStates';
import {PubSub} from '../../../types/PubSub';
import {ServerConnectButton} from '../../Buttons/ConnectButton/ServerConnectButton';
import StyledDataGrid from '../../Common/DataGrid/StyledDataGrid';
import ConfirmationDialog from '../../Common/Dialogs/ConfirmationDialog/Confirmation';
import SnapshotDialog from '../../Common/Dialogs/SnapshotDialog/SnapshotDialog';
import SimpleSnackbar from '../../Common/SnackBar/SnackBar';
import {
    isNestedBuildActive,
    isNestedCheckInBlocked,
    prunePolledBuilds,
    withPolledBuildStatus,
} from './Forms/NestedImage/nestedImageStatus';
import {ImageDetailsDialog} from './ImageDetailsDialog/ImageDetailsDialog';
import {canRestartCheckIn, canRetryImageCleanup, describeImageWorkflow, ImageWorkflowStatus} from './ImageWorkflowStatus';
import type {ImageWorkflowAction} from './ImageWorkflowStatus';
import {SharedImageCopyDialog} from './SharedImageCopyDialog';
import {SharedImageWarningDialog} from './SharedImageWarningDialog';

type PendingRequest = {action: ImageWorkflowAction; before: AgogeImage; startedAt: number; accepted: boolean};
type ImageConfirmation = {name: string; action: 'checkIn' | 'cancel' | 'delete'};
type CopyRequest = {image: AgogeImage; action: 'edit' | 'checkOut'};

const ACTIONS = {
    checkOut: PubSub.Actions.CHECK_OUT,
    checkIn: PubSub.Actions.CHECK_IN,
    recheck: PubSub.Actions.RECHECK_CHECK_IN,
    start: PubSub.Actions.START,
    stop: PubSub.Actions.STOP,
    cancel: PubSub.Actions.CANCEL,
};
const STATUS_WAIT_MS = 120_000;

const isCheckedOut = (image: AgogeImage) => image.status === ImageStates.CHECKED_OUT
    || (image.status == null && [ServerStates.RUNNING, ServerStates.STOPPED].includes(image.state));
const isStopped = (image: AgogeImage) => [ServerStates.STOPPED, ServerStates.READY].includes(image.state);
const canCopySavedImage = (image: AgogeImage) => (image.image_exists === true || image.is_shared === true)
    && (!image.nested || image.nested_build?.phase === 'finalized');

// Guest installation can require an instructor to connect to a running nested host.
const isHostBusy = (image: AgogeImage, pendingAction?: ImageWorkflowAction) =>
    describeImageWorkflow({...image, nested_build: null}, pendingAction).busy
    || (image.nested_build?.phase === 'finalizing' && isNestedBuildActive(image.nested_build));

function hasNewStatus(image: AgogeImage | undefined, before: AgogeImage) {
    if (!image) return true;
    return image.state !== before.state || image.status !== before.status
        || image.state_timestamp !== before.state_timestamp
        || image.image_operation?.updated_at !== before.image_operation?.updated_at
        || (image.nested_build?.phase === 'finalizing' && before.nested_build?.phase !== 'finalizing');
}

const ImageListTable = () => {
    const navigate = useNavigate();
    const {agogeUser} = useAuthContext();
    const {showModal} = useModal();
    const [initialLoading, setInitialLoading] = useState(true);
    const [listError, setListError] = useState(false);
    const [images, setImages] = useState<AgogeImage[]>([]);
    const [detailName, setDetailName] = useState<string | null>(null);
    const [confirmation, setConfirmation] = useState<ImageConfirmation | null>(null);
    const [copyRequest, setCopyRequest] = useState<CopyRequest | null>(null);
    const [sharedCheckIn, setSharedCheckIn] = useState<{name: string; action: 'checkIn' | 'recheck'} | null>(null);
    const [menu, setMenu] = useState<{anchor: HTMLElement; name: string} | null>(null);
    const menuId = useId();
    const [pendingRequests, setPendingRequests] = useState<Record<string, PendingRequest>>({});
    const inFlight = useRef(new Map<string, PendingRequest>());
    const listVersion = useRef(0);
    const [polledBuilds, setPolledBuilds] = useState<Record<string, NestedBuildStatus>>({});

    const refreshImages = useCallback(async () => {
        const version = ++listVersion.current;
        let listed: AgogeImage[];
        try {
            listed = (await imageService.list()).map(image => ({...image, id: image.name}));
        } catch (error) {
            if (!(typeof error === 'object' && error && 'status' in error && error.status === 404)) {
                // A failed poll can occur while a VM is still busy. Keep the last known rows visible.
                if (version === listVersion.current) setListError(true);
                return;
            }
            listed = [];
        } finally {
            if (version === listVersion.current) setInitialLoading(false);
        }
        if (version !== listVersion.current) return;
        setImages(listed);
        setListError(false);
        for (const [name, request] of inFlight.current) {
            if (!request.accepted) continue;
            if (hasNewStatus(listed.find(image => image.name === name), request.before)) {
                inFlight.current.delete(name);
            } else if (Date.now() - request.startedAt > STATUS_WAIT_MS) {
                inFlight.current.delete(name);
                showModal(SimpleSnackbar, {severity: 'warning', message: `No status update yet for ${name}.`});
            }
        }
        setPendingRequests(Object.fromEntries(inFlight.current));
    }, [showModal]);
    usePolling(refreshImages);

    const rows = useMemo(
        () => images.map(image => withPolledBuildStatus(image, polledBuilds)),
        [images, polledBuilds],
    );
    const activeNestedNames = useMemo(
        () => rows.filter(image => image.nested && isNestedBuildActive(image.nested_build)).map(image => image.name),
        [rows],
    );
    const pollNestedBuilds = useCallback(async () => {
        const results = await Promise.allSettled(activeNestedNames.map(name => nestedService.get_build_status(name)));
        setPolledBuilds(previous => {
            const next = {...previous};
            results.forEach((result, index) => {
                if (result.status === 'fulfilled') next[activeNestedNames[index]] = result.value;
            });
            return next;
        });
    }, [activeNestedNames]);
    usePolling(pollNestedBuilds, {enabled: activeNestedNames.length > 0});
    useEffect(() => {
        setPolledBuilds(previous => prunePolledBuilds(images, previous));
    }, [images]);

    const findImage = (name?: string | null) => rows.find(image => image.name === name);
    const detailImage = findImage(detailName) ?? null;
    const menuImage = findImage(menu?.name);
    const confirmImage = findImage(confirmation?.name);
    const sharedImage = findImage(sharedCheckIn?.name);
    const menuOpen = !!menuImage && !isHostBusy(menuImage, pendingRequests[menuImage.name]?.action);
    useEffect(() => {
        if (!menuOpen) setMenu(null);
    }, [menuOpen]);

    const canManage = (image: AgogeImage) => !image.is_shared
        || (image.can_edit_shared && (isCheckedOut(image) || canRetryImageCleanup(image)));
    const canDelete = (image: AgogeImage) => !image.is_shared && !!agogeUser.user?.permissions?.admin;

    const canRun = (image: AgogeImage, action: ImageWorkflowAction) => {
        if (inFlight.current.has(image.name) || !canManage(image)) return false;
        if (action === 'recheck') return image.can_recheck_image === true;
        if (isHostBusy(image)) return action === 'checkIn' && canRestartCheckIn(image);
        if (canRetryImageCleanup(image)) return action === 'cancel';
        if (action === 'delete') return canDelete(image) && !isNestedCheckInBlocked(image);
        if (action === 'checkOut') return !image.is_shared && !isCheckedOut(image);
        if (!isCheckedOut(image)) return false;
        if (action === 'checkIn') {
            return (image.state === ServerStates.RUNNING || isStopped(image)) && !isNestedCheckInBlocked(image);
        }
        if (action === 'start') return isStopped(image);
        if (action === 'stop') return image.state === ServerStates.RUNNING && !isNestedCheckInBlocked(image);
        return true;
    };

    const runAction = async (image: AgogeImage, action: ImageWorkflowAction, sharedEditConfirmed = false) => {
        if (!canRun(image, action)) return;
        if (image.is_shared && (action === 'checkIn' || action === 'recheck') && !sharedEditConfirmed) {
            setSharedCheckIn({name: image.name, action});
            return;
        }
        const request = {action, before: image, startedAt: Date.now(), accepted: false};
        inFlight.current.set(image.name, request);
        setPendingRequests(Object.fromEntries(inFlight.current));
        try {
            if (action === 'delete') await imageService.delete_image(image.name);
            else await imageService.post_action([image], String(ACTIONS[action]), sharedEditConfirmed);
            request.accepted = true;
        } catch (error) {
            inFlight.current.delete(image.name);
            setPendingRequests(Object.fromEntries(inFlight.current));
            showModal(SimpleSnackbar, {
                severity: 'error',
                message: error instanceof Error ? error.message : 'Could not update the image. Please try again.',
            });
        } finally {
            await refreshImages();
        }
    };

    const editSettings = (image: AgogeImage) => {
        setDetailName(null);
        if (image.is_shared) setCopyRequest({image, action: 'edit'});
        else navigate(`${URL_TEACHER_SERVERS_EDITOR}/${image.name}`);
    };
    const receiveCopy = async (image: AgogeImage) => {
        const action = copyRequest?.action;
        setCopyRequest(null);
        const copy = {...image, id: image.name};
        setImages(previous => [...previous.filter(row => row.name !== copy.name), copy]);
        if (action === 'checkOut') await runAction(copy, 'checkOut');
        else editSettings(copy);
    };

    const primaryActions = (image: AgogeImage) => {
        const pending = pendingRequests[image.name]?.action;
        const recheck = !pending && canRun(image, 'recheck') && (
            <Button variant="contained" size="small" onClick={() => void runAction(image, 'recheck')}>
                Recheck check-in
            </Button>
        );
        const checkIn = (
            <Button variant="outlined" size="small" disabled={!canRun(image, 'checkIn')}
                onClick={() => image.is_shared ? setSharedCheckIn({name: image.name, action: 'checkIn'}) : setConfirmation({name: image.name, action: 'checkIn'})}>
                Check in
            </Button>
        );
        if (isHostBusy(image, pending)) {
            return !pending && canRun(image, 'checkIn') ? checkIn : recheck;
        }
        if (!canManage(image)) {
            return canCopySavedImage(image) && <Button variant="outlined" size="small" onClick={() => setCopyRequest({image, action: 'checkOut'})}>
                Copy and check out
            </Button>;
        }
        if (canRetryImageCleanup(image)) {
            return <Button variant="contained" size="small" onClick={() => void runAction(image, 'cancel')}>
                Retry cleanup
            </Button>;
        }
        if (!isCheckedOut(image)) {
            return <Button variant="contained" size="small" onClick={() => void runAction(image, 'checkOut')}>
                Check out
            </Button>;
        }
        const canConnect = image.state === ServerStates.RUNNING
            && image.dns_record && image.human_interaction?.some(connection => connection.protocol);
        return <>
            {recheck}
            {canConnect && <ServerConnectButton item={image} />}
            {isStopped(image) && <Button variant="contained" size="small"
                onClick={() => void runAction(image, 'start')}>Start server</Button>}
            {checkIn}
        </>;
    };

    const columns: GridColDef<AgogeImage>[] = [
        {
            field: 'name', headerName: 'Server image', flex: 1, minWidth: 190,
            renderCell: ({row}) => <Stack spacing={0.25} sx={{minWidth: 0}}>
                <Link component="button" type="button" underline="hover" onClick={() => setDetailName(row.name)}
                    sx={{textAlign: 'left', overflowWrap: 'anywhere', fontWeight: 600}}>{row.name}</Link>
                {row.description && <Typography variant="body2" color="text.secondary" sx={{overflowWrap: 'anywhere'}}>
                    {row.description}
                </Typography>}
            </Stack>,
        },
        {
            field: 'is_shared', headerName: 'Scope', minWidth: 170, width: 170, type: 'boolean',
            renderCell: ({row}) => <Chip size="small" variant="outlined" color={row.is_shared ? 'info' : 'default'}
                icon={row.is_shared ? <PublicIcon /> : undefined} label={row.is_shared ? 'Shared across sites' : 'This site only'} />,
        },
        {
            field: 'state', headerName: 'Status', minWidth: 210, flex: 1, filterable: false,
            renderCell: ({row}) => <Stack spacing={0.5} sx={{width: '100%'}}>
                <ImageWorkflowStatus image={row} pendingAction={pendingRequests[row.name]?.action} />
                {row.in_use_by && isCheckedOut(row) && <Typography variant="caption" color="text.secondary"
                    sx={{overflowWrap: 'anywhere'}}>Checked out by {row.in_use_by}</Typography>}
            </Stack>,
        },
        {
            field: 'imageActions', headerName: 'Actions', minWidth: 245, width: 290, filterable: false, sortable: false,
            renderCell: ({row}) => <Stack direction="row" spacing={1} useFlexGap alignItems="center" flexWrap="wrap">
                {primaryActions(row)}
                {!isHostBusy(row, pendingRequests[row.name]?.action) && <Button size="small" endIcon={<ExpandMoreIcon />}
                    aria-label={`More actions for ${row.name}`} aria-haspopup="menu" aria-expanded={menu?.name === row.name}
                    aria-controls={menu?.name === row.name ? menuId : undefined}
                    onClick={event => setMenu({anchor: event.currentTarget, name: row.name})}>More</Button>}
            </Stack>,
        },
    ];

    const chooseMenuAction = (action: (image: AgogeImage) => void) => {
        setMenu(null);
        if (menuImage && !isHostBusy(menuImage, pendingRequests[menuImage.name]?.action)) action(menuImage);
    };

    const finishConfirmation = () => {
        if (!confirmation || !confirmImage) return;
        setConfirmation(null);
        void runAction(confirmImage, confirmation.action);
    };

    return <>
        <Paper variant="outlined" sx={{p: {xs: 1, sm: 2}, width: '100%', minWidth: 0}}>
            {listError && <Alert severity="warning" sx={{mb: 2}}
                action={<Button color="inherit" size="small" onClick={() => void refreshImages()}>Refresh</Button>}>
                Could not refresh server images. Status may be out of date.
            </Alert>}
            <StyledDataGrid
                data={rows}
                columns={columns}
                disableCheckBoxes
                disableRowSelectionOnClick
                localeText={{noRowsLabel: 'No server images'}}
                labelProps={{disable: true}}
                aria-label="Server images"
                density="standard"
                loading={initialLoading}
                buttonsConfig={[{
                    label: 'Create image', variant: 'contained', color: 'primary', addTooltip: false,
                    icon: <ComputerIcon />, onClick: () => navigate(URL_TEACHER_SERVERS_CREATE),
                }]}
            />
        </Paper>
        <Menu anchorEl={menu?.anchor} open={menuOpen}
            slotProps={{list: {id: menuId, 'aria-label': menuImage ? `Actions for ${menuImage.name}` : undefined}}}
            onClose={() => setMenu(null)}>
            {menuImage && !menuImage.is_shared && canCopySavedImage(menuImage) && (
                <MenuItem onClick={() => chooseMenuAction(image => setCopyRequest({image, action: 'checkOut'}))}>
                    Copy and check out
                </MenuItem>
            )}
            {menuImage?.is_shared ? (
                <MenuItem onClick={() => chooseMenuAction(editSettings)}>Copy and edit settings</MenuItem>
            ) : (
                <MenuItem onClick={() => chooseMenuAction(editSettings)}>Edit settings</MenuItem>
            )}
            {menuImage && canRun(menuImage, 'stop') && (
                <MenuItem onClick={() => chooseMenuAction(image => void runAction(image, 'stop'))}>Stop server</MenuItem>
            )}
            {menuImage && !menuImage.is_shared && isCheckedOut(menuImage) && !isNestedCheckInBlocked(menuImage) && (
                <MenuItem onClick={() => chooseMenuAction(row => showModal(SnapshotDialog, {row, courseObject: 'templateServer'}))}>
                    Manage snapshots
                </MenuItem>
            )}
            {menuImage && !canRetryImageCleanup(menuImage) && canRun(menuImage, 'cancel') && (
                <MenuItem onClick={() => chooseMenuAction(image => setConfirmation({name: image.name, action: 'cancel'}))}>
                    Discard changes
                </MenuItem>
            )}
            {menuImage && canRun(menuImage, 'delete') && (
                <MenuItem sx={{color: 'error.main'}} onClick={() => chooseMenuAction(image => setConfirmation({name: image.name, action: 'delete'}))}>
                    Delete image
                </MenuItem>
            )}
        </Menu>
        <Dialog open={!!confirmImage && confirmation?.action !== 'delete'} onClose={() => setConfirmation(null)}
            maxWidth="sm" fullWidth aria-labelledby="confirm-image-action-title">
            <DialogTitle id="confirm-image-action-title" sx={{overflowWrap: 'anywhere'}}>
                {confirmation?.action === 'checkIn' ? 'Check in' : 'Discard changes to'} {confirmImage?.name}?
            </DialogTitle>
            <DialogContent>
                <DialogContentText>
                    {confirmation?.action === 'checkIn'
                        ? 'Agoge will stop the server, create an updated image for future lab builds, and remove the working server. Save your work and disconnect before continuing.'
                        : 'Agoge will remove the working server and discard its unsaved changes.'}
                </DialogContentText>
            </DialogContent>
            <DialogActions>
                <Button onClick={() => setConfirmation(null)}>Go back</Button>
                <Button variant="contained" color={confirmation?.action === 'cancel' ? 'error' : 'primary'} onClick={finishConfirmation}>
                    {confirmation?.action === 'checkIn' ? 'Check in' : 'Discard changes'}
                </Button>
            </DialogActions>
        </Dialog>
        <ConfirmationDialog open={!!confirmImage && confirmation?.action === 'delete'} action="delete"
            onClose={() => setConfirmation(null)} handleConfirm={finishConfirmation} loading={false}
            expectedText={confirmImage?.name ?? ''} message="Delete this image and its server and snapshots? Future lab builds that use the image may fail." />
        <ImageDetailsDialog open={!!detailImage} image={detailImage} onClose={() => setDetailName(null)}
            loading={initialLoading} onEdit={editSettings} pendingAction={detailImage ? pendingRequests[detailImage.name]?.action : undefined} />
        <SharedImageCopyDialog image={copyRequest?.image ?? null} action={copyRequest?.action}
            existingNames={rows.map(image => image.name)} onClose={() => setCopyRequest(null)} onCopied={receiveCopy} />
        <SharedImageWarningDialog open={!!sharedImage} imageName={sharedImage?.name ?? ''} action={sharedCheckIn?.action ?? 'checkIn'}
            onClose={() => setSharedCheckIn(null)} onConfirm={() => {
                setSharedCheckIn(null);
                if (sharedImage && sharedCheckIn) return runAction(sharedImage, sharedCheckIn.action, true);
            }} />
    </>;
};

export default ImageListTable;
