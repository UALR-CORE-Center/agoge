import DnsOutlinedIcon from '@mui/icons-material/DnsOutlined';
import {Chip, LinearProgress, Stack, Typography} from '@mui/material';
import type {AgogeImage, ImageOperation} from '../../../services/Server/image.model';
import {ImageStates, ServerStates} from '../../../types/AgogeStates';
import {isNestedBuildActive, nestedPhaseLabel} from './Forms/NestedImage/nestedImageStatus';

export type ImageWorkflowAction = 'checkOut' | 'checkIn' | 'recheck' | 'start' | 'stop' | 'cancel' | 'delete';

interface WorkflowStatus {
    label: string;
    detail?: string;
    busy: boolean;
    tone: 'default' | 'info' | 'success' | 'warning' | 'error';
    phaseProgress?: {step: number; total: number};
}

const queuedLabels: Record<ImageWorkflowAction, string> = {
    checkOut: 'Checkout requested',
    checkIn: 'Check-in requested',
    recheck: 'Rechecking the image in Google Cloud',
    start: 'Start requested',
    stop: 'Stop requested',
    cancel: 'Discard requested',
    delete: 'Deletion requested',
};

const phaseLabels: Record<Exclude<ImageOperation['phase'], 'failed'>, string> = {
    provisioning: 'Creating the working server',
    stopping: 'Stopping the working server',
    snapshotting: 'Taking a disk snapshot',
    replacing_image: 'Removing the previous image',
    imaging: 'Creating the reusable image',
    waiting_for_image: 'Waiting for Google Cloud to finish the image',
    verifying: 'Verifying the new image',
    cleaning_up: 'Removing the working server',
    deleting: 'Deleting the server image',
};

const checkInPhases: ImageOperation['phase'][] = [
    'stopping', 'snapshotting', 'replacing_image', 'imaging', 'verifying', 'cleaning_up',
];

const failureLabels: Record<ImageOperation['action'], string> = {
    check_out: 'Checkout failed',
    check_in: 'Check-in failed',
    discard: 'Discard failed',
    delete: 'Deletion failed',
};

const LONG_STAGE_MS = 10 * 60 * 1000;

const checkoutPulse = {
    animation: 'agoge-checkout-pulse 1.8s ease-in-out infinite',
    transformOrigin: 'center',
    '@keyframes agoge-checkout-pulse': {
        '0%, 100%': {opacity: 0.5, transform: 'scale(0.9)'},
        '50%': {opacity: 1, transform: 'scale(1.12)'},
    },
    '@media (prefers-reduced-motion: reduce)': {animation: 'none'},
};

export function canRestartCheckIn(image: AgogeImage): boolean {
    const operation = image.image_operation;
    return image.status === ImageStates.CHECKED_OUT && operation?.action === 'check_in'
        && ['stopping', 'snapshotting', 'replacing_image'].includes(operation.phase)
        && Date.now() - Date.parse(operation.updated_at) >= LONG_STAGE_MS;
}

export function canRetryImageCleanup(image: AgogeImage): boolean {
    const operation = image.image_operation;
    if (image.status !== ImageStates.CHECKED_IN || !operation) return false;
    if (operation.phase === 'failed') return operation.action === 'check_in' || operation.action === 'discard';
    return operation.action === 'check_in' && operation.phase === 'cleaning_up'
        && Date.now() - Date.parse(operation.updated_at) >= LONG_STAGE_MS;
}

function inProgress(label: string, detail?: string): WorkflowStatus {
    return {label, detail, busy: true, tone: 'info'};
}

export function describeImageWorkflow(image: AgogeImage, pendingAction?: ImageWorkflowAction): WorkflowStatus {
    const operation = image.image_operation;
    if (pendingAction === 'recheck') return inProgress(queuedLabels.recheck);
    if (operation && canRetryImageCleanup(image)) {
        if (pendingAction === 'cancel') return inProgress('Cleanup requested');
        return {
            label: 'Working server cleanup needs attention',
            detail: operation.message || 'The image is ready. Retry removing the working server.',
            busy: false, tone: 'warning',
        };
    }
    if (operation?.phase === 'failed' && !pendingAction) {
        return {label: failureLabels[operation.action], detail: operation.message ?? undefined, busy: false, tone: 'error'};
    }
    if (operation && operation.phase !== 'failed') {
        const phase = operation.phase === 'waiting_for_image' ? 'imaging' : operation.phase;
        const step = operation.action === 'check_in' ? checkInPhases.indexOf(phase) + 1 : 0;
        const stageHasNotUpdated = Date.now() - Date.parse(operation.updated_at) > LONG_STAGE_MS;
        const detail = operation.message || (stageHasNotUpdated ? 'This stage is taking longer than expected.' : undefined);
        const label = operation.action === 'check_out' && image.state === ServerStates.STARTING
            ? 'Starting the working server' : phaseLabels[operation.phase];
        return {
            ...inProgress(label, detail),
            ...(step > 0 ? {phaseProgress: {step, total: checkInPhases.length}} : {}),
        };
    }
    switch (image.state) {
        case ServerStates.BUILDING:
            return inProgress('Creating the working server');
        case ServerStates.STARTING:
            return inProgress('Starting the working server');
        case ServerStates.STOPPING:
            return inProgress('Stopping the working server');
        case ServerStates.RESETTING:
        case ServerStates.RELOADING:
            return inProgress('Updating the working server');
        case ServerStates.DELETING:
            return inProgress('Deleting the server');
    }
    const nested = image.nested ? image.nested_build : null;
    if (isNestedBuildActive(nested) && nested) {
        return inProgress(nested.phase === 'finalizing' ? 'Finalizing nested guests' : nestedPhaseLabel(nested.phase).label,
            nested.message ?? undefined);
    }
    if (pendingAction) return inProgress(queuedLabels[pendingAction]);
    if (nested?.phase === 'failed' || (nested?.message && nested.phase === 'ready')) {
        return {label: nested.phase === 'failed' ? 'Nested build failed' : 'Nested guests ready',
            detail: nested.message ?? undefined, busy: false, tone: nested.phase === 'failed' ? 'error' : 'warning'};
    }
    if (image.state === ServerStates.BROKEN || image.state === ServerStates.MISFIT) {
        return {label: 'Server needs attention', busy: false, tone: 'error'};
    }
    if (image.status === ImageStates.CHECKED_OUT) {
        if (image.state === ServerStates.RUNNING) {
            const hasConnection = Boolean(image.dns_record && image.human_interaction?.some(item => item.protocol));
            return hasConnection
                ? {label: 'Ready to connect', detail: 'Checked out for editing', busy: false, tone: 'success'}
                : {label: 'Working server running', detail: 'Connection details are unavailable.', busy: false, tone: 'warning'};
        }
        if (image.state === ServerStates.STOPPED || image.state === ServerStates.READY) {
            return {label: 'Working server stopped', detail: 'Checked out for editing', busy: false, tone: 'default'};
        }
        // New templates may be checked out in the record before their server starts provisioning.
        return inProgress('Preparing the working server');
    }
    return {label: 'Checked in', detail: image.image_exists === false ? 'No image published yet' : 'Available for labs',
        busy: false, tone: image.image_exists === false ? 'default' : 'success'};
}

export function ImageWorkflowStatus({image, pendingAction}: {image: AgogeImage; pendingAction?: ImageWorkflowAction}) {
    const status = describeImageWorkflow(image, pendingAction);
    const stage = status.phaseProgress;
    const stepText = stage ? `Step ${stage.step} of ${stage.total}` : undefined;
    const checkoutActive = status.busy && (
        pendingAction === 'checkOut' || image.image_operation?.action === 'check_out'
        || (!image.image_operation && (image.state === ServerStates.BUILDING
            || (image.state === ServerStates.START && image.status === ImageStates.CHECKED_OUT)))
    );
    return (
        <Stack spacing={0.55} sx={{width: '100%', py: 1, minWidth: 0}}>
            <Stack role="status" aria-live="polite" spacing={0.25} alignItems="flex-start" sx={{whiteSpace: 'normal'}}>
                <Chip size="small" label={status.label} color={status.tone} variant="outlined"
                    icon={checkoutActive ? <DnsOutlinedIcon sx={checkoutPulse} /> : undefined} sx={{
                    maxWidth: '100%', height: 'auto', '& .MuiChip-label': {whiteSpace: 'normal', lineHeight: 1.3, py: 0.45},
                }} />
                {status.detail && <Typography variant="caption" color="text.secondary" sx={{overflowWrap: 'anywhere', lineHeight: 1.35}}>
                    {status.detail}
                </Typography>}
                {stepText && <Typography variant="caption" color="text.secondary">{stepText}</Typography>}
            </Stack>
            {status.busy && <LinearProgress
                aria-label={`${status.label} for ${image.name}`}
                aria-valuetext={stepText}
                variant={stage ? 'determinate' : 'indeterminate'}
                value={stage ? ((stage.step - 1) / stage.total) * 100 : undefined}
                sx={{
                    borderRadius: 1, height: 4,
                    '@media (prefers-reduced-motion: reduce)': {
                        '& .MuiLinearProgress-bar1Indeterminate': {animation: 'none', left: 0, right: 'auto', width: '36%'},
                        '& .MuiLinearProgress-bar2Indeterminate': {animation: 'none', display: 'none'},
                    },
                }}
            />}
        </Stack>
    );
}
