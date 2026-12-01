import {CloudUpload, Download} from "@mui/icons-material";
import {LoadingButton} from "@mui/lab";
import {
    Alert, AlertTitle, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, Link, Paper, Stack, Typography,
} from "@mui/material";
import {useEffect, useRef, useState} from "react";

import {
    downloadSpecificationFile, specificationFile,
} from "../../../../services/Specification/specification-file";
import {
    SpecificationValidationIssue, SpecificationValidationReport,
} from "../../../../services/Specification/specification.model";
import {specificationService} from "../../../../services/Specification/specification.service";

interface Props {
    open: boolean;
    onClose?: () => void;
    onSaved?: () => void | Promise<void>;
    target?: {id: string; name: string};
    initialFile?: File;
    validateOnly?: boolean;
}

function IssueList({issues}: {issues: SpecificationValidationIssue[]}) {
    return (
        <Box component="ul" sx={{m: 0, pl: 3, overflowWrap: "anywhere"}}>
            {issues.map(({path, message}, index) => (
                <li key={index}>{path && <><code>{path}</code>{" · "}</>}<span>{message}</span></li>
            ))}
        </Box>
    );
}

export default function FileUploadDialog({open, onClose, onSaved, target, initialFile, validateOnly = false}: Props) {
    const fileInput = useRef<HTMLInputElement>(null);
    const reviewedRevision = useRef<string | null>(null);
    const [file, setFile] = useState<File | null>(null);
    const [cleanedFile, setCleanedFile] = useState<File | null>(null);
    const [removed, setRemoved] = useState<SpecificationValidationIssue[]>([]);
    const [report, setReport] = useState<SpecificationValidationReport | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [pending, setPending] = useState<"download" | "validate" | "clean" | "save" | null>(null);

    const targetId = target?.id;
    useEffect(() => {
        reviewedRevision.current = null;
        setFile(open ? initialFile ?? null : null);
        setCleanedFile(null);
        setRemoved([]);
        setReport(null);
        setError(null);
        if (fileInput.current) fileInput.current.value = "";
    }, [open, initialFile, targetId]);

    const currentFile = cleanedFile ?? file;
    const isValid = Boolean(
        report?.valid && !report.errors.length && !report.missing_resources.length
        && (!targetId || report.replace_revision)
    );
    const missing = report?.missing_resources ?? [];

    const selectFile = (selected: File) => {
        setFile(null);
        setCleanedFile(null);
        setRemoved([]);
        setReport(null);
        setError(null);
        if (!/\.json$/i.test(selected.name)) {
            setError("Choose a .json lab specification.");
        } else if (selected.size > 5 * 1024 * 1024) {
            setError("The lab specification must be 5 MB or smaller.");
        } else {
            setFile(selected);
        }
    };

    const download = async () => {
        if (pending) return;
        setPending("download");
        setError(null);
        try {
            if (!targetId) {
                await specificationService.downloadSpecificationTemplate();
                return;
            }
            const revision = await specificationService.downloadSpecification(targetId);
            if (revision) {
                if (reviewedRevision.current && reviewedRevision.current !== revision) {
                    setFile(null);
                    setCleanedFile(null);
                    setRemoved([]);
                    setReport(null);
                }
                reviewedRevision.current = revision;
            }
        } catch (err) {
            setError(err instanceof Error ? err.message : "Could not download the specification.");
        } finally {
            setPending(null);
        }
    };

    const validate = async (removeMissing = false) => {
        if (!currentFile || pending) return;
        setPending(removeMissing ? "clean" : "validate");
        setError(null);
        try {
            const validation = await specificationService.validateUpload(currentFile, targetId, removeMissing);
            if (reviewedRevision.current && validation.replace_revision !== reviewedRevision.current) {
                setReport(null);
                setError("The catalog specification changed. Download the current version, then choose your updated file again.");
                return;
            }
            if (validation.replace_revision) reviewedRevision.current = validation.replace_revision;
            const removedResources = validation.removed_resources;
            if (validation.normalized_spec && removedResources?.length) {
                setCleanedFile(specificationFile(validation.normalized_spec, currentFile.name));
                setRemoved(previous => [...previous, ...removedResources]);
            }
            setReport(validation);
        } catch (err) {
            setReport(null);
            setError(err instanceof Error ? err.message : "Could not validate the specification.");
        } finally {
            setPending(null);
        }
    };

    const save = async () => {
        if (!currentFile || !isValid || pending || validateOnly) return;
        setPending("save");
        setError(null);
        try {
            await specificationService.upload(currentFile, targetId, report?.replace_revision);
        } catch (err) {
            setReport(null);
            setError(err instanceof Error ? err.message : "Could not save the specification.");
            return;
        } finally {
            setPending(null);
        }
        onClose?.();
        await onSaved?.();
    };

    const title = validateOnly ? "Validate lab specification"
        : target ? "Edit lab specification from file" : "Upload lab specification";

    return (
        <Dialog open={open} onClose={pending ? undefined : onClose} fullWidth maxWidth="sm" aria-labelledby="spec-file-dialog-title">
            <DialogTitle id="spec-file-dialog-title">{title}</DialogTitle>
            <DialogContent dividers>
                <Stack spacing={2}>
                    {!validateOnly && (
                        <Stack alignItems="flex-start" spacing={0.5}>
                            {target && (
                                <Typography>
                                    Download <strong>{target.name}</strong>, edit its JSON, and upload the updated file.
                                </Typography>
                            )}
                            <Link component="button" type="button" onClick={() => void download()} disabled={Boolean(pending)}
                                  aria-busy={pending === "download"} sx={{display: "inline-flex", gap: 0.5, alignItems: "center"}}>
                                <Download fontSize="small" />
                                {target ? "Download specification" : "Download JSON template"}
                            </Link>
                        </Stack>
                    )}
                    <Paper
                        variant="outlined"
                        sx={{borderStyle: "dashed", p: 2}}
                        onDragOver={event => event.preventDefault()}
                        onDrop={event => {
                            event.preventDefault();
                            if (!pending && event.dataTransfer.files[0]) selectFile(event.dataTransfer.files[0]);
                        }}
                    >
                        <Stack direction={{xs: "column", sm: "row"}} gap={2} alignItems={{sm: "center"}}>
                            <Button
                                variant="outlined"
                                startIcon={<CloudUpload />}
                                onClick={() => fileInput.current?.click()}
                                disabled={Boolean(pending)}
                                sx={{flexShrink: 0}}
                            >
                                Choose JSON file
                            </Button>
                            <Typography variant="body2" sx={{overflowWrap: "anywhere"}}>
                                {file?.name ?? "Or drop a .json file here"}
                            </Typography>
                        </Stack>
                        <input
                            hidden
                            aria-label="Lab specification file"
                            type="file"
                            accept=".json,application/json"
                            ref={fileInput}
                            disabled={Boolean(pending)}
                            onChange={event => {
                                const selected = event.currentTarget.files?.[0];
                                if (selected) selectFile(selected);
                                event.currentTarget.value = "";
                            }}
                        />
                    </Paper>
                    {error && <Alert severity="error">{error}</Alert>}
                    {missing.length > 0 && (
                        <Alert severity="warning">
                            <AlertTitle>Missing resources</AlertTitle>
                            <IssueList issues={missing} />
                        </Alert>
                    )}
                    {removed.length > 0 && (
                        <Alert severity="warning">
                            <AlertTitle>References removed in preview</AlertTitle>
                            <IssueList issues={removed} />
                        </Alert>
                    )}
                    {report && report.errors.length > 0 && (
                        <Alert severity="error">
                            <AlertTitle>Fix these issues and select the updated file</AlertTitle>
                            <IssueList issues={report.errors} />
                        </Alert>
                    )}
                    {report && !isValid && !report.errors.length && !missing.length && (
                        <Alert severity="warning">Validation failed. Review the file and try again.</Alert>
                    )}
                    {isValid && <Alert severity="success">Validation passed.</Alert>}
                    <Stack direction="row" gap={1} flexWrap="wrap">
                        {missing.length > 0 && (
                            <LoadingButton
                                variant="outlined"
                                onClick={() => void validate(true)}
                                loading={pending === "clean"}
                                disabled={Boolean(pending)}
                            >
                                Preview removing missing references
                            </LoadingButton>
                        )}
                        {cleanedFile && (
                            <Button
                                startIcon={<Download />}
                                onClick={() => downloadSpecificationFile(
                                    new File([cleanedFile], cleanedFile.name.replace(/\.json$/i, "-cleaned.json"), {
                                        type: cleanedFile.type,
                                    })
                                )}
                                disabled={Boolean(pending)}
                            >
                                Download cleaned JSON
                            </Button>
                        )}
                    </Stack>
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose} disabled={Boolean(pending)}>{validateOnly ? "Close" : "Cancel"}</Button>
                <LoadingButton
                    variant={isValid && !validateOnly ? "outlined" : "contained"}
                    onClick={() => void validate()}
                    disabled={!currentFile || Boolean(pending)}
                    loading={pending === "validate"}
                >
                    {report ? "Validate again" : "Validate"}
                </LoadingButton>
                {!validateOnly && (
                    <LoadingButton
                        variant="contained"
                        onClick={() => void save()}
                        disabled={!isValid || Boolean(pending)}
                        loading={pending === "save"}
                    >
                        {target ? "Save replacement" : "Save specification"}
                    </LoadingButton>
                )}
            </DialogActions>
        </Dialog>
    );
}
