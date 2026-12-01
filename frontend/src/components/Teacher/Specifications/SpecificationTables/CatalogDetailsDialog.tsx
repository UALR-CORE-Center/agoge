import {Close, Download, EditOutlined} from "@mui/icons-material";
import {
    Alert, Button, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle, IconButton,
    List, Paper, Stack, useMediaQuery, useTheme,
} from "@mui/material";
import {ReactNode, useId, useState} from "react";
import {Specification} from "../../../../services/Specification/specification.model";
import {SpecificationEdit} from "../../../../services/Specification/specificationEdit.model";
import ChipListView from "../../../Common/ChipListView";
import NetworkReview from "../NewEditor/Review/NetworkReview";
import {
    ReviewHeaderKey, ReviewHeaderValue, ReviewItemKey, ReviewItemKeyWrapper, ReviewListHeader, ReviewListItem,
} from "../NewEditor/Review/ReviewCommonStyles";
import ReviewItemValueOrSkeleton from "../NewEditor/Review/ReviewItemValueOrSkeleton";
import ServerReview from "../NewEditor/Review/ServerReview";

interface Props {
    specification?: Specification;
    labTypeLabel?: string;
    title?: string;
    editor?: ReactNode;
    openingEditor?: boolean;
    busy?: boolean;
    error?: string | null;
    onClose?: () => void;
    onDownload?: () => void;
    onEdit?: () => void;
}

export default function CatalogDetailsDialog({
    specification, labTypeLabel, title, editor, openingEditor = false, busy = false, error, onClose, onDownload, onEdit,
}: Props) {
    const [open, setOpen] = useState(true);
    const titleId = useId();
    const theme = useTheme();
    const fullScreen = useMediaQuery(theme.breakpoints.down("sm"));
    const canClose = !openingEditor && !editor && !busy;
    const close = () => {
        setOpen(false);
        onClose?.();
    };
    const tags = specification?.summary?.tags;
    const displayTags = tags?.length ? tags : [{id: "-1", name: "No Tags"}];

    return (
        <Dialog
            open={open}
            onClose={canClose ? close : undefined}
            aria-labelledby={titleId}
            maxWidth={editor ? "lg" : "md"}
            fullWidth
            fullScreen={fullScreen}
        >
            <DialogTitle id={titleId}>
                <Stack direction="row" alignItems="center" justifyContent="space-between" gap={1}>
                    <span style={{minWidth: 0, overflowWrap: "anywhere"}}>
                        {title || `${specification?.summary?.name ?? "Lab"} details`}
                    </span>
                    {canClose && (
                        <IconButton onClick={close} aria-label="Close catalog details" title="Close catalog details">
                            <Close />
                        </IconButton>
                    )}
                </Stack>
            </DialogTitle>
            <DialogContent dividers sx={{px: {xs: 1, sm: 3}}}>
                {error && <Alert severity="error" sx={{mb: 2}}>{error}</Alert>}
                {openingEditor ? (
                    <Stack py={3} alignItems="center"><CircularProgress aria-label="Opening specification editor" /></Stack>
                ) : editor ? editor : specification && (
                    <Stack sx={{py: 1}} gap={2}>
                        <List sx={{padding: 0}} component={Paper} variant="outlined">
                            <ReviewListHeader>
                                <ReviewHeaderKey>Summary</ReviewHeaderKey>
                                <ReviewHeaderValue>Values</ReviewHeaderValue>
                            </ReviewListHeader>
                            {labTypeLabel && (
                                <ReviewListItem divider>
                                    <ReviewItemKeyWrapper>
                                        <ReviewItemKey size="small" label="Lab type" />
                                    </ReviewItemKeyWrapper>
                                    <ReviewItemValueOrSkeleton value={labTypeLabel} loading={false} />
                                </ReviewListItem>
                            )}
                            {specification.student_image && (
                                <ReviewListItem divider>
                                    <ReviewItemKeyWrapper>
                                        <ReviewItemKey size="small" label="Student image" />
                                    </ReviewItemKeyWrapper>
                                    <ReviewItemValueOrSkeleton value={specification.student_image} loading={false} />
                                </ReviewListItem>
                            )}
                            <ReviewListItem divider>
                                <ReviewItemKeyWrapper>
                                    <ReviewItemKey size="small" label="Description" />
                                </ReviewItemKeyWrapper>
                                <ReviewItemValueOrSkeleton value={specification.summary?.description} loading={false} />
                            </ReviewListItem>
                            <ReviewListItem divider>
                                <ReviewItemKeyWrapper>
                                    <ReviewItemKey size="small" label="Tags" />
                                </ReviewItemKeyWrapper>
                                <ReviewItemValueOrSkeleton
                                    value={<ChipListView renderLabel={tag => tag.name} values={displayTags} />}
                                    loading={false}
                                />
                            </ReviewListItem>
                        </List>
                        {Boolean(specification.networks?.length) && (
                            <NetworkReview elevation={1} loading={false} includeHeader={false}
                                           specification={specification as unknown as SpecificationEdit}
                                           onNavigateToStep={() => {}} />
                        )}
                        {Boolean(specification.servers?.length) && (
                            <ServerReview elevation={1} loading={false} includeHeader={false}
                                          specification={specification as unknown as SpecificationEdit}
                                          onNavigateToStep={() => {}} />
                        )}
                    </Stack>
                )}
            </DialogContent>
            {!editor && !openingEditor && (onDownload || onEdit) && (
                <DialogActions>
                    {onDownload && (
                        <Button startIcon={<Download />} disabled={busy} onClick={onDownload}>Download specification</Button>
                    )}
                    {onEdit && (
                        <Button variant="contained" startIcon={<EditOutlined />} disabled={busy} onClick={onEdit}>Edit</Button>
                    )}
                </DialogActions>
            )}
        </Dialog>
    );
}
