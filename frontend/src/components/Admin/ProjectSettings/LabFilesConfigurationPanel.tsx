import {Alert, Box, Button, Divider, Link, Paper, Stack, Typography} from "@mui/material";
import {useEffect, useState} from "react";
import {Link as RouterLink} from "react-router-dom";
import {URL_HELP} from "../../../router/urls";
import {labFilesConfigurationService} from "../../../services/Admin/lab-files-configuration.service";
import type {LabFilesConfiguration} from "../../../services/Admin/lab-files-configuration.service";

const statusLabels = {
    ready: "Ready",
    needs_setup: "Needs setup",
    unavailable: "Unavailable",
    not_checked: "Not checked",
} as const;

const checkLabels = {
    catalog: "Firestore catalog",
    bucket: "Cloud Storage bucket",
    upload_origin: "Browser upload origin",
    download_signing: "Download signing",
} as const;

export const LabFilesConfigurationPanel = () => {
    const [revision, setRevision] = useState(0);
    const [result, setResult] = useState<{configuration: LabFilesConfiguration} | {error: true} | null>(null);

    useEffect(() => {
        let active = true;
        setResult(null);
        void labFilesConfigurationService.getStatus().then(
            configuration => { if (active) setResult({configuration}); },
            () => { if (active) setResult({error: true}); },
        );
        return () => { active = false; };
    }, [revision]);

    const configuration = result && "configuration" in result ? result.configuration : null;
    return (
        <Paper component="section" id="shared-lab-files" aria-labelledby="shared-lab-files-heading" variant="outlined"
            sx={{px: {xs: 2, sm: 3}, py: 2, scrollMarginTop: 96}}>
            <Stack spacing={1.5}>
                <Stack direction="row" alignItems="center" justifyContent="space-between" gap={2}>
                    <Typography variant="h6" component="h2" id="shared-lab-files-heading">Shared Lab files</Typography>
                    <Button onClick={() => setRevision(value => value + 1)} disabled={!result}>Check connection</Button>
                </Stack>
                <Divider />
                {!result && <Typography role="status" variant="body2">Checking the shared Lab files connection…</Typography>}
                {result && "error" in result && <Alert severity="error">Shared Lab files status could not be loaded.</Alert>}
                {configuration && (
                    <>
                        <Alert severity={configuration.status === "ready" ? "success" : "warning"}>
                            {statusLabels[configuration.status]}
                        </Alert>
                        <Box component="dl" sx={{m: 0, display: "grid", gridTemplateColumns: {xs: "1fr", sm: "repeat(3, 1fr)"}, gap: 1.5}}>
                            {[
                                {label: "Shared project", value: configuration.shared_project},
                                {label: "Bucket", value: configuration.bucket},
                                {label: "Database", value: configuration.database},
                            ].map(({label, value}) => (
                                <Box key={label}>
                                    <Typography component="dt" variant="body2" color="text.secondary">{label}</Typography>
                                    <Typography component="dd" variant="body2" sx={{m: 0, overflowWrap: "anywhere"}}>{value}</Typography>
                                </Box>
                            ))}
                        </Box>
                        <Stack component="ul" spacing={0.75} sx={{m: 0, pl: 2.5}}>
                            {configuration.checks.map(check => (
                                <Typography component="li" variant="body2" key={check.id}>
                                    <strong>{checkLabels[check.id]} · {statusLabels[check.status]}</strong>
                                    {" — "}{check.message}
                                </Typography>
                            ))}
                        </Stack>
                        {configuration.status === "needs_setup" && (
                            <Typography variant="body2">
                                With a Google Cloud account that can set up the shared resources, run <code>python setup.py</code>.
                                Select <strong>{configuration.project}</strong> and choose <strong>Server Images &amp; Build Specs</strong>
                                {" → "}<strong>Configure Lab Files Bucket</strong>. Then check the connection again.
                            </Typography>
                        )}
                    </>
                )}
                <Link component={RouterLink} variant="body2" to={`${URL_HELP}/operations/shared-project-setup#lab-files-storage`}>
                    Lab files setup guide
                </Link>
            </Stack>
        </Paper>
    );
};
