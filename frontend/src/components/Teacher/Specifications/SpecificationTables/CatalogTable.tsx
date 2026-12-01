import {Add, Build, DeleteOutline, EditOutlined, MoreHoriz} from '@mui/icons-material';
import {
    Alert, Button, Container, Dialog, DialogActions, DialogContent, DialogTitle,
    Link, List, ListItem, ListItemButton, ListItemText, Menu, MenuItem, Paper, Skeleton, Stack,
    Table, TableBody, TableCell, TableContainer, TableHead, TablePagination, TableRow,
    TextField, Tooltip, Typography,
} from '@mui/material';
import {useModal} from 'mui-modal-provider';
import React, {useCallback, useEffect, useMemo, useState} from 'react';
import {Link as RouterLink, useNavigate} from 'react-router-dom';

import {useAuthContext} from '../../../../context/AuthContext';
import {useBuildAvailability} from '../../../../context/BuildAvailabilityContext';
import {URL_TEACHER_CONNECTED_LABS, URL_TEACHER_SPECIFICATION_EDIT, URL_TEACHER_UNIT} from '../../../../router/urls';
import {quotaHoldMessage} from '../../../../services/BuildIncidents/build-incidents.model';
import {LAB_TYPES, LabType} from '../../../../services/Specification/labType';
import {Specification} from '../../../../services/Specification/specification.model';
import {specificationService} from '../../../../services/Specification/specification.service';
import {specificationEditService} from '../../../../services/Specification/specificationEdit.service';
import {unitService} from '../../../../services/Unit/unit.service';
import {wireguardService} from '../../../../services/WireGuard/wireguard.service';
import {isWireGuardLab} from '../../../../services/WireGuard/wireguard.utils';
import {SpecificationStates} from '../../../../types/AgogeStates';
import ConfirmationDialog from '../../../Common/Dialogs/ConfirmationDialog/Confirmation';
import HttpError from '../../../Common/Errors/HttpError';
import {SpecificationEditor} from '../NewEditor/Editor';
import BuildWaitDialog from './BuildWaitDialog';
import CatalogDetailsDialog from './CatalogDetailsDialog';
import FileUploadDialog from './FileUploadDialog';
import {InstructionsDialog} from './InstructionsDialog';
import {WorkoutModal, WorkoutBuildForm} from './WorkoutModal';

const managedWireGuardLab = {
    id: 'managed-wireguard',
    managed_wireguard: true,
    networks: undefined,
    summary: {
        name: 'WireGuard Remote Lab',
        description: 'Connect student workstations to a registered remote lab through a shared WireGuard gateway.',
    },
    servers: [{wireguard_gateway: true}],
};

type BuildTarget = Specification | typeof managedWireGuardLab;
type UploadRequest = {
    target?: {id: string; name: string};
    initialFile?: File;
    validateOnly?: boolean;
};

type SpecificationDialog = {
    spec?: Specification;
    title?: string;
    editId?: string;
    openingEditor?: boolean;
    busy?: boolean;
    error?: string | null;
};

const labName = (spec: BuildTarget) => spec.summary?.name || 'Untitled specification';
const digitalTwinOnly = (spec: BuildTarget) =>
    'build_type' in spec && (spec.build_type === 'digital_twin' || spec.lab_type === 'digital_twin');
const labKind = (spec: BuildTarget) => (
    ('lab_type' in spec && LAB_TYPES.find(type => type.id === spec.lab_type)?.label)
    || (digitalTwinOnly(spec) ? 'Digital Twin Only'
        : isWireGuardLab(spec) ? 'Cloud-connected lab'
        : 'unit_type' in spec && spec.unit_type === 'community' ? 'Community lab' : 'Solo lab')
);
const errorText = (error: unknown, fallback: string) => error instanceof Error && error.message ? error.message : fallback;

export default function CatalogTable() {
    const {showModal} = useModal();
    const {agogeUser} = useAuthContext();
    const navigate = useNavigate();
    const quotaHold = useBuildAvailability()?.hold;

    const [specs, setSpecs] = useState<Specification[]>([]);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [search, setSearch] = useState('');
    const [page, setPage] = useState(0);
    const [pageSize, setPageSize] = useState(10);

    const [pickBuild, setPickBuild] = useState(false);
    const [buildSearch, setBuildSearch] = useState('');
    const [buildTarget, setBuildTarget] = useState<BuildTarget | null>(null);
    const [building, setBuilding] = useState(false);
    const [buildError, setBuildError] = useState<string | null>(null);
    const [upload, setUpload] = useState<UploadRequest | null>(null);
    const [createOpen, setCreateOpen] = useState(false);
    const [createLabType, setCreateLabType] = useState<LabType | ''>('');
    const [details, setDetails] = useState<SpecificationDialog | null>(null);
    const [editMenu, setEditMenu] = useState<{anchor: HTMLElement; spec: Specification} | null>(null);
    const [deleteTarget, setDeleteTarget] = useState<Specification | null>(null);
    const [busy, setBusy] = useState(false);

    const fetchSpecs = useCallback(async () => {
        setLoading(true);
        setLoadError(null);
        try {
            const list = (await specificationService.list()).filter(spec =>
                !spec.build_type || spec.build_type === 'unit' || digitalTwinOnly(spec)
            );
            setSpecs(list);
            return list;
        } catch (err) {
            if (err instanceof HttpError && err.status === 404) {
                setSpecs([]);
            } else {
                setLoadError(errorText(err, 'Could not load the lab catalog.'));
            }
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => { void fetchSpecs(); }, [fetchSpecs]);

    const buildPaused = (target: BuildTarget) => Boolean(quotaHold && !digitalTwinOnly(target) && (
        'managed_wireguard' in target || ('managed_cloud_connection' in target && target.managed_cloud_connection)
        || target.networks === undefined || target.networks?.length
    ));

    function openBuild(target: BuildTarget) {
        if (buildPaused(target)) return;
        setPickBuild(false);
        if (digitalTwinOnly(target)) {
            navigate(URL_TEACHER_CONNECTED_LABS, {state: {digitalTwinName: labName(target)}});
            return;
        }
        setBuildError(null);
        setBuildTarget(target);
    }

    async function submitBuild(formData: WorkoutBuildForm) {
        if (!buildTarget || buildPaused(buildTarget) || building) return;
        setBuildError(null);
        setBuilding(true);
        try {
            const response = 'managed_wireguard' in buildTarget
                ? await wireguardService.createLab({
                    remote_peer_id: formData.remote_peer_id!,
                    build_count: formData.build_count,
                    expires: formData.expires,
                    student_image: formData.student_image,
                    ...(formData.remote_network_cidr ? {remote_network_cidr: formData.remote_network_cidr} : {}),
                })
                : await unitService.create(formData);
            if (!response?.build_id) throw new Error('The build did not return a lab ID.');
            navigate(`${URL_TEACHER_UNIT}/${response.build_id}`);
        } catch (err) {
            setBuildError(errorText(err, 'Could not create the lab.'));
            setBuilding(false);
        }
    }

    async function catalogAction(action: () => Promise<unknown>, fallback: string) {
        setError(null);
        setEditMenu(null);
        setBusy(true);
        try {
            await action();
        } catch (err) {
            setError(errorText(err, fallback));
        } finally {
            setBusy(false);
        }
    }

    async function openEditor(action: SpecificationStates, spec?: Specification, type?: LabType) {
        setCreateOpen(false);
        setEditMenu(null);
        const label = LAB_TYPES.find(option => option.id === type)?.label;
        const title = action === SpecificationStates.CREATE ? `Create specification: ${label}`
            : action === SpecificationStates.COPY ? `Copy ${labName(spec!)}` : `Edit ${labName(spec!)}`;
        setDetails({spec, title, openingEditor: true});
        try {
            const result = action === SpecificationStates.CREATE
                ? await specificationEditService.create(action, undefined, type)
                : await specificationEditService.create(action, spec?.id);
            if (!result?.build_id) throw new Error('Could not open the specification editor.');
            setDetails({spec, title, editId: result.build_id});
        } catch (err) {
            setDetails({spec, title: spec ? undefined : title, error: errorText(err, 'Could not open the specification editor.')});
        }
    }

    async function downloadSpec(spec: Specification) {
        setDetails(previous => previous && {...previous, busy: true, error: null});
        try {
            await specificationService.downloadSpecification(spec.id);
            setDetails(previous => previous && {...previous, busy: false});
        } catch (err) {
            setDetails(previous => previous && {...previous, busy: false, error: errorText(err, 'Could not download the specification.')});
        }
    }

    function closeEditor() {
        setDetails(previous => previous?.spec ? {spec: previous.spec} : null);
        void fetchSpecs();
    }

    async function viewPublishedSpec({id}: {id: string}) {
        const published = (await fetchSpecs())?.find(spec => spec.id === id);
        setDetails(published ? {spec: published} : null);
    }

    const validateSpec = (spec: Specification) => catalogAction(async () => {
        const file = await specificationService.getSpecificationFile(spec.id);
        setUpload({initialFile: file, validateOnly: true});
    }, 'Could not load the specification for validation.');

    function confirmDelete(spec: Specification) {
        setDeleteTarget(null);
        return catalogAction(async () => {
            await specificationService.del(spec.id);
            setSpecs(previous => previous.filter(item => item.id !== spec.id));
        }, 'Could not delete the specification.');
    }

    const sortedSpecs = useMemo(() => [...specs].sort((a, b) => labName(a).localeCompare(labName(b))), [specs]);
    const query = search.trim().toLocaleLowerCase();
    const filtered = useMemo(() => sortedSpecs.filter(spec =>
        [labName(spec), spec.summary?.description, labKind(spec), ...(spec.summary?.tags ?? []).map(tag => tag.name)]
            .some(value => value?.toLocaleLowerCase().includes(query))
    ), [sortedSpecs, query]);
    const buildChoices = useMemo(() => {
        const query = buildSearch.trim().toLocaleLowerCase();
        return [managedWireGuardLab, ...sortedSpecs].filter(target => labName(target).toLocaleLowerCase().includes(query));
    }, [sortedSpecs, buildSearch]);
    const currentPage = Math.min(page, Math.max(0, Math.ceil(filtered.length / pageSize) - 1));
    const menuSpec = editMenu?.spec;
    const canEdit = (spec: Specification) => spec.can_edit ?? (spec.can_replace !== false);
    const selectedLabType = LAB_TYPES.find(type => type.id === createLabType);

    return (
        <Container maxWidth="lg" sx={{px: {xs: 1, sm: 3}, py: 2}}>
            <Stack spacing={2}>
                <Stack direction={{xs: 'column', sm: 'row'}} justifyContent="space-between" gap={1}>
                    <Typography variant="h4" component="h1">Lab catalog</Typography>
                    <Stack direction="row" flexWrap="wrap" useFlexGap spacing={1}>
                        <Button variant="contained" startIcon={<Build />} disabled={loading || building}
                                onClick={() => { setBuildSearch(''); setPickBuild(true); }}>Build lab</Button>
                        <Button variant="outlined" startIcon={<Add />} aria-haspopup="dialog"
                                disabled={busy} onClick={() => { setCreateLabType(''); setCreateOpen(true); }}>
                            Create specification
                        </Button>
                    </Stack>
                </Stack>

                <TextField
                    size="small" label="Search lab specifications" value={search}
                    fullWidth sx={{maxWidth: 420}}
                    onChange={event => { setSearch(event.target.value); setPage(0); }}
                />
                {loadError && <Alert severity="error" action={
                    <Button color="inherit" size="small" onClick={() => void fetchSpecs()}>Retry</Button>
                }>{loadError}</Alert>}
                {error && <Alert severity="error" onClose={() => setError(null)}>{error}</Alert>}

                <Paper variant="outlined">
                    <TableContainer>
                        <Table aria-label="Lab specifications">
                            <TableHead>
                                <TableRow>
                                    <TableCell>Lab specification</TableCell>
                                    <TableCell>Actions</TableCell>
                                </TableRow>
                            </TableHead>
                            <TableBody>
                                {loading ? Array.from({length: 3}, (_, index) => (
                                    <TableRow key={index}>
                                        <TableCell><Skeleton /></TableCell>
                                        <TableCell><Skeleton /></TableCell>
                                    </TableRow>
                                )) : filtered.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map(spec => {
                                    const name = labName(spec);
                                    const paused = buildPaused(spec);
                                    return (
                                        <TableRow key={spec.id} hover>
                                            <TableCell component="th" scope="row" sx={{width: '50%', overflowWrap: 'anywhere'}}>
                                                <Link component="button" type="button" textAlign="left" fontWeight={600}
                                                      onClick={() => setDetails({spec})}>
                                                    {name}
                                                </Link>
                                                <Typography variant="body2" color="text.secondary">{labKind(spec)}</Typography>
                                            </TableCell>
                                            <TableCell>
                                                <Stack direction="row" alignItems="center" flexWrap="wrap" useFlexGap spacing={0.75}>
                                                    <Tooltip title={paused ? quotaHoldMessage : ''}>
                                                        <span>
                                                            <Button size="small" variant="contained" disabled={paused || building}
                                                                    aria-label={`Build ${name}`} onClick={() => openBuild(spec)}>
                                                                Build
                                                            </Button>
                                                        </span>
                                                    </Tooltip>
                                                    <Button size="small" disabled={busy}
                                                            startIcon={canEdit(spec) ? <EditOutlined /> : <MoreHoriz />}
                                                            aria-haspopup="menu" aria-expanded={editMenu?.spec.id === spec.id}
                                                            aria-label={`${canEdit(spec) ? 'Edit' : 'Actions for'} ${name}`}
                                                            onClick={event => setEditMenu({anchor: event.currentTarget, spec})}>
                                                        {canEdit(spec) ? 'Edit' : 'More'}
                                                    </Button>
                                                    {agogeUser.user?.permissions.admin && (
                                                        <Button size="small" color="error" startIcon={<DeleteOutline />}
                                                                aria-label={`Delete ${name}`} disabled={busy}
                                                                onClick={() => { setError(null); setDeleteTarget(spec); }}>
                                                            Delete
                                                        </Button>
                                                    )}
                                                </Stack>
                                            </TableCell>
                                        </TableRow>
                                    );
                                })}
                                {!loading && !loadError && filtered.length === 0 && (
                                    <TableRow>
                                        <TableCell colSpan={2}>
                                            {query ? 'No specifications match your search.' : 'Create or upload a specification to add it to this catalog.'}
                                        </TableCell>
                                    </TableRow>
                                )}
                            </TableBody>
                        </Table>
                    </TableContainer>
                    {filtered.length > 0 && (
                        <TablePagination component="div" count={filtered.length} page={currentPage} rowsPerPage={pageSize}
                                         rowsPerPageOptions={[10, 25, 50]} onPageChange={(_, value) => setPage(value)}
                                         onRowsPerPageChange={event => { setPageSize(Number(event.target.value)); setPage(0); }}
                                         labelRowsPerPage="Labs per page" />
                    )}
                </Paper>
                <Link component={RouterLink} to={URL_TEACHER_SPECIFICATION_EDIT} sx={{alignSelf: 'flex-start'}}>Editor drafts</Link>
            </Stack>

            <Dialog open={createOpen} onClose={() => setCreateOpen(false)} aria-labelledby="create-specification-title"
                    fullWidth maxWidth="sm">
                <DialogTitle id="create-specification-title">Create specification</DialogTitle>
                <DialogContent>
                    <TextField select required fullWidth margin="dense" id="create-specification-lab-type"
                               label="Lab type" value={createLabType}
                               onChange={event => setCreateLabType(event.target.value as LabType | '')}
                               slotProps={{select: {native: true}, inputLabel: {shrink: true}}}
                               helperText={selectedLabType?.description ?? 'Choose whether the lab uses cloud workstations, a remote connection, or a digital twin.'}>
                        <option value="" disabled>Choose a lab type</option>
                        {LAB_TYPES.map(type => <option key={type.id} value={type.id}>{type.label}</option>)}
                    </TextField>
                </DialogContent>
                <DialogActions sx={{flexWrap: 'wrap'}}>
                    <Button onClick={() => { setCreateOpen(false); setError(null); setUpload({}); }} sx={{mr: 'auto'}}>
                        Upload from file
                    </Button>
                    <Button onClick={() => setCreateOpen(false)}>Cancel</Button>
                    <Button variant="contained" disabled={!selectedLabType}
                            onClick={() => selectedLabType && void openEditor(SpecificationStates.CREATE, undefined, selectedLabType.id)}>
                        Continue
                    </Button>
                </DialogActions>
            </Dialog>

            <Menu open={Boolean(editMenu)} anchorEl={editMenu?.anchor} onClose={() => setEditMenu(null)}>
                {menuSpec?.can_replace === true && (
                    <MenuItem onClick={() => {
                        setEditMenu(null);
                        setUpload({target: {id: menuSpec.id, name: labName(menuSpec)}});
                    }}>Replace from file</MenuItem>
                )}
                {menuSpec && canEdit(menuSpec) && (
                    <MenuItem onClick={() => void openEditor(SpecificationStates.EDIT, menuSpec)}>Edit in browser</MenuItem>
                )}
                {menuSpec && <MenuItem onClick={() => void validateSpec(menuSpec)}>Validate specification</MenuItem>}
                {menuSpec && <MenuItem onClick={() => void openEditor(SpecificationStates.COPY, menuSpec)}>Create a copy</MenuItem>}
                {(menuSpec?.summary?.student_instructions_url || menuSpec?.summary?.teacher_instructions_url) && (
                    <MenuItem onClick={() => {
                        setEditMenu(null);
                        showModal(InstructionsDialog, {row: menuSpec});
                    }}>View instructions</MenuItem>
                )}
            </Menu>

            <Dialog open={pickBuild} onClose={() => setPickBuild(false)} aria-labelledby="pick-lab-title" fullWidth>
                <DialogTitle id="pick-lab-title">Build lab</DialogTitle>
                <DialogContent>
                    <TextField label="Find a lab to build" size="small" fullWidth margin="dense" autoFocus
                               value={buildSearch} onChange={event => setBuildSearch(event.target.value)} />
                    {pickBuild && (
                        <List disablePadding>
                            {buildChoices.map(target => (
                                <ListItem disableGutters disablePadding key={'managed_wireguard' in target ? 'built-in-wireguard' : target.id}>
                                    <Tooltip title={buildPaused(target) ? quotaHoldMessage : ''}>
                                        <span style={{width: '100%'}}>
                                            <ListItemButton disabled={buildPaused(target)} onClick={() => openBuild(target)}>
                                                <ListItemText primary={labName(target)}
                                                    secondary={target.summary?.description || labKind(target)}
                                                    slotProps={{secondary: {sx: {
                                                        display: '-webkit-box', WebkitBoxOrient: 'vertical',
                                                        WebkitLineClamp: 2, overflow: 'hidden',
                                                    }}}} />
                                            </ListItemButton>
                                        </span>
                                    </Tooltip>
                                </ListItem>
                            ))}
                        </List>
                    )}
                    {buildChoices.length === 0 && <Typography color="text.secondary">No labs match your search.</Typography>}
                </DialogContent>
                <DialogActions><Button onClick={() => setPickBuild(false)}>Cancel</Button></DialogActions>
            </Dialog>

            {details && (
                <CatalogDetailsDialog
                    specification={details.spec}
                    labTypeLabel={details.spec && labKind(details.spec)}
                    title={details.title}
                    openingEditor={details.openingEditor}
                    busy={details.busy}
                    error={details.error}
                    onClose={() => setDetails(null)}
                    onDownload={details.spec ? () => void downloadSpec(details.spec!) : undefined}
                    onEdit={details.spec && canEdit(details.spec) ? () => void openEditor(SpecificationStates.EDIT, details.spec) : undefined}
                    editor={details.editId ? (
                        <SpecificationEditor key={details.editId} editId={details.editId} onClose={closeEditor}
                                             onSaved={viewPublishedSpec} />
                    ) : undefined}
                />
            )}
            {upload && (
                <FileUploadDialog open {...upload} onClose={() => setUpload(null)}
                                  onSaved={async () => { await fetchSpecs(); }} />
            )}
            {deleteTarget && (
                <ConfirmationDialog open action="delete" expectedText={labName(deleteTarget)}
                                    message={`Remove ${labName(deleteTarget)} from the catalog?`}
                                    onClose={() => { if (!busy) setDeleteTarget(null); }}
                                    handleConfirm={() => void confirmDelete(deleteTarget)} loading={busy} />
            )}
            <BuildWaitDialog open={building} onClose={() => undefined} />
            {buildTarget && (
                <WorkoutModal key={buildTarget.id} open={!building} user={agogeUser.user}
                              onClose={() => setBuildTarget(null)} onSubmit={submitBuild} selectedRow={buildTarget}
                              buildPaused={buildPaused(buildTarget)} submitError={buildError} />
            )}
        </Container>
    );
}
