import {
    Alert, Box, Button, Stack, Table, TableBody, TableCell, TableContainer,
    TableHead, TableRow, TextField, Typography,
} from "@mui/material";
import {useEffect, useState} from "react";
import {aiUsageService} from "../../../services/Admin/ai-usage.service";
import type {AiUsageCounts, AiUsageReport} from "../../../services/Admin/ai-usage.service";

const featureLabels = new Map([
    ["assessment_generation", "Assessment generation"],
    ["rubric_generation", "Rubric generation"],
    ["competency_chat", "Competency chat"],
]);

const count = new Intl.NumberFormat();
const formatCount = (value: number) => count.format(value);
const formatTokens = (counts: AiUsageCounts, key: "input_tokens" | "output_tokens" | "total_tokens") =>
    counts.requests > counts.requests_without_token_usage ? formatCount(counts[key]) : "—";

export const AiUsagePanel = () => {
    const [days, setDays] = useState(30);
    const [revision, setRevision] = useState(0);
    const [result, setResult] = useState<{report: AiUsageReport} | {error: true} | null>(null);

    useEffect(() => {
        let active = true;
        setResult(null);
        void aiUsageService.getReport(days).then(
            report => { if (active) setResult({report}); },
            () => { if (active) setResult({error: true}); },
        );
        return () => { active = false; };
    }, [days, revision]);

    const report = result && "report" in result ? result.report : null;
    const totals = report?.totals;

    return (
        <Stack component="section" spacing={1.5} aria-labelledby="ai-usage-heading" sx={{mt: 2, pt: 2, borderTop: 1, borderColor: "divider"}}>
            <Stack direction={{xs: "column", sm: "row"}} spacing={1} justifyContent="space-between" alignItems={{sm: "center"}}>
                <Typography component="h3" variant="subtitle1" id="ai-usage-heading">AI usage</Typography>
                <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                    <TextField
                        select
                        size="small"
                        label="Report period"
                        value={days}
                        slotProps={{select: {native: true}}}
                        onChange={event => setDays(Number(event.target.value))}
                    >
                        {[7, 30, 90].map(period => <option key={period} value={period}>Last {period} days</option>)}
                    </TextField>
                    <Button type="button" onClick={() => setRevision(value => value + 1)} disabled={!result}>
                        Refresh usage
                    </Button>
                </Stack>
            </Stack>
            {!result && <Typography role="status" variant="body2">Loading AI usage…</Typography>}
            {result && "error" in result && <Alert severity="error">AI usage could not be loaded.</Alert>}
            {report && totals && (
                <>
                    <Typography variant="body2" color="text.secondary">
                        {report.date_from} to {report.date_to} (UTC)
                    </Typography>
                    {totals.requests === 0 ? (
                        <Typography variant="body2">No AI requests recorded in this period.</Typography>
                    ) : (
                        <>
                            <Box component="dl" sx={{display: "grid", gridTemplateColumns: {xs: "1fr 1fr", sm: "repeat(4, 1fr)"}, gap: 2, m: 0}}>
                                {[
                                    {label: "Requests", value: formatCount(totals.requests)},
                                    {label: "Input tokens", value: formatTokens(totals, "input_tokens")},
                                    {label: "Output tokens", value: formatTokens(totals, "output_tokens")},
                                    {label: "Total tokens", value: formatTokens(totals, "total_tokens")},
                                ].map(({label, value}) => (
                                    <Box key={label}>
                                        <Typography component="dt" variant="body2" color="text.secondary">{label}</Typography>
                                        <Typography component="dd" variant="h6" sx={{m: 0}}>{value}</Typography>
                                    </Box>
                                ))}
                            </Box>
                            <Typography variant="body2" color="text.secondary">
                                {formatCount(totals.succeeded)} succeeded · {formatCount(totals.refused)} refused · {formatCount(totals.failed)} failed
                            </Typography>
                            {totals.requests_without_token_usage > 0 && (
                                <Typography variant="body2" color="text.secondary">
                                    Token counts were unavailable for {formatCount(totals.requests_without_token_usage)} {totals.requests_without_token_usage === 1 ? "request" : "requests"}.
                                </Typography>
                            )}
                            <TableContainer>
                                <Table size="small" aria-label="AI usage by feature and model">
                                    <TableHead>
                                        <TableRow>
                                            <TableCell>Feature</TableCell>
                                            <TableCell>Model</TableCell>
                                            <TableCell align="right">Requests</TableCell>
                                            <TableCell align="right">Input tokens</TableCell>
                                            <TableCell align="right">Output tokens</TableCell>
                                            <TableCell align="right">Total tokens</TableCell>
                                        </TableRow>
                                    </TableHead>
                                    <TableBody>
                                        {report.breakdown.map(row => (
                                            <TableRow key={`${row.feature}/${row.model}`}>
                                                <TableCell component="th" scope="row">{featureLabels.get(row.feature) ?? row.feature.replaceAll("_", " ")}</TableCell>
                                                <TableCell>{row.model}</TableCell>
                                                <TableCell align="right">{formatCount(row.requests)}</TableCell>
                                                <TableCell align="right">{formatTokens(row, "input_tokens")}</TableCell>
                                                <TableCell align="right">{formatTokens(row, "output_tokens")}</TableCell>
                                                <TableCell align="right">{formatTokens(row, "total_tokens")}</TableCell>
                                            </TableRow>
                                        ))}
                                    </TableBody>
                                </Table>
                            </TableContainer>
                        </>
                    )}
                </>
            )}
        </Stack>
    );
};
