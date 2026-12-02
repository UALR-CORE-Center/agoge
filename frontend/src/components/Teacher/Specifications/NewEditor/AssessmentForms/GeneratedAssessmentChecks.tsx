import {LoadingButton} from "@mui/lab";
import {
    Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle,
    FormControlLabel, MenuItem, Paper, Stack, TextField, Typography,
} from "@mui/material";
import {useEffect, useId, useState} from "react";
import {
    assessmentChecksService, AssessmentTestResult, AssessmentTestWorkout,
} from "../../../../../services/Specification/assessmentChecks.service";
import type {AssessmentHttpCheck} from "../../../../../services/Specification/specificationEdit.model";

const allowedPorts = [80, 3000, 5000, 8000, 8080];
const errorMessage = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;
const restrictedPathSegments = new Set(["admin", "computemetadata", "debug", "env", "internal", "metadata", "metrics", "shutdown"]);
const validPath = (path: string) => path.length <= 240
    && /^\/(?:[A-Za-z0-9][A-Za-z0-9._-]*(?:\/[A-Za-z0-9][A-Za-z0-9._-]*)*\/?)?$/.test(path)
    && !path.split("/").some(part => restrictedPathSegments.has(part.toLowerCase()));
const validStatus = (status: number) => Number.isInteger(status) && status >= 200 && status <= 599;

export interface AssessmentCheckServer {
    name: string;
    image: string;
    os?: string | null;
    saved?: boolean;
}

export function isValidHttpCheck(check: AssessmentHttpCheck, serverNames: string[]) {
    return serverNames.includes(check.server) && Boolean(check.title.trim() && check.instructions.trim())
        && check.title.length <= 100 && check.instructions.length <= 1200
        && allowedPorts.includes(check.port) && validPath(check.path) && validStatus(check.expected_status);
}

function CheckFields({check, onChange, disabled}: {
    check: AssessmentHttpCheck;
    onChange: (check: AssessmentHttpCheck) => void;
    disabled: boolean;
}) {
    return (
        <Stack spacing={1.5}>
            <TextField label="Check title" size="small" value={check.title} disabled={disabled}
                inputProps={{maxLength: 100}} onChange={event => onChange({...check, title: event.target.value})} />
            <TextField label="Student instructions" size="small" multiline minRows={2} value={check.instructions} disabled={disabled}
                inputProps={{maxLength: 1200}} onChange={event => onChange({...check, instructions: event.target.value})} />
            <Stack direction={{xs: "column", sm: "row"}} spacing={1.5}>
                <TextField select label="HTTP port" size="small" value={check.port} disabled={disabled} sx={{minWidth: 105}}
                    onChange={event => onChange({...check, port: Number(event.target.value)})}>
                    {allowedPorts.map(port => <MenuItem key={port} value={port}>{port}</MenuItem>)}
                </TextField>
                <TextField label="HTTP path" size="small" value={check.path} disabled={disabled} fullWidth error={!validPath(check.path)}
                    helperText={!validPath(check.path) ? "Enter a supported local app path such as /health." : undefined}
                    inputProps={{maxLength: 240}} onChange={event => onChange({...check, path: event.target.value})} />
                <TextField label="Expected HTTP status" size="small" type="number" value={check.expected_status || ""}
                    disabled={disabled} sx={{minWidth: 165}} inputProps={{min: 200, max: 599, step: 1}}
                    error={!validStatus(check.expected_status)} helperText={!validStatus(check.expected_status) ? "Enter a status from 200 to 599." : undefined}
                    onChange={event => onChange({...check, expected_status: Number(event.target.value)})} />
            </Stack>
        </Stack>
    );
}

const resultLabel = {passed: "Passed", failed: "Failed", unavailable: "Unavailable"} as const;

function AssessmentCheckTestDialog({editId, check, onClose, onResult}: {
    editId: string;
    check: AssessmentHttpCheck;
    onClose: () => void;
    onResult: (result: AssessmentTestResult) => void;
}) {
    const title = useId();
    const [workouts, setWorkouts] = useState<AssessmentTestWorkout[]>([]);
    const [workoutId, setWorkoutId] = useState("");
    const [loading, setLoading] = useState(true);
    const [running, setRunning] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [result, setResult] = useState<AssessmentTestResult | null>(null);

    useEffect(() => {
        let active = true;
        assessmentChecksService.listTestWorkouts(editId).then(available => {
            if (!active) return;
            const eligible = available.filter(workout => workout.servers.includes(check.server));
            setWorkouts(eligible);
            if (eligible.length === 1) setWorkoutId(eligible[0].id);
        }).catch(err => {
            if (active) setError(errorMessage(err, "Could not load approved test workouts."));
        }).finally(() => { if (active) setLoading(false); });
        return () => { active = false; };
    }, [editId, check.server]);

    const run = async () => {
        if (running || !workouts.some(workout => workout.id === workoutId)) return;
        setRunning(true);
        setResult(null);
        setError(null);
        try {
            const tested = await assessmentChecksService.test(editId, workoutId, check);
            setResult(tested);
            onResult(tested);
        } catch (err) {
            setError(errorMessage(err, "The assessment check could not be tested."));
        } finally {
            setRunning(false);
        }
    };

    return (
        <Dialog open fullWidth maxWidth="sm" aria-labelledby={title} onClose={running ? undefined : onClose}>
            <DialogTitle id={title}>Test HTTP response check</DialogTitle>
            <DialogContent>
                <Stack spacing={1.5} sx={{pt: 1}}>
                    <Typography variant="body2">Test {check.server} in a running workout marked for testing.</Typography>
                    {workouts.length > 0 && (
                        <TextField select label="Approved test workout" value={workoutId} disabled={running}
                            onChange={event => { setWorkoutId(event.target.value); setResult(null); }}>
                            {workouts.map(workout => (
                                <MenuItem key={workout.id} value={workout.id}>
                                    {workouts.some(other => other.id !== workout.id && other.name === workout.name)
                                        ? `${workout.name} · ${workout.id}` : workout.name}
                                </MenuItem>
                            ))}
                        </TextField>
                    )}
                    {loading && <Typography role="status" variant="body2">Loading approved test workouts…</Typography>}
                    {!loading && !error && workouts.length === 0 && (
                        <Alert severity="info">
                            No approved running test workouts include {check.server}. Use <strong>Build as assessment test</strong> on the saved Solo lab, then build its Workout before returning here.
                        </Alert>
                    )}
                    {error && <Alert severity="error">{error}</Alert>}
                    {result && (
                        <Alert severity={result.status === "passed" ? "success" : result.status === "failed" ? "warning" : "info"}>
                            <strong>{resultLabel[result.status]}</strong>
                            <Typography variant="body2">
                                {result.observation?.status_code != null
                                    ? `Observed HTTP ${result.observation.status_code}. Expected HTTP ${check.expected_status}.`
                                    : result.message}
                            </Typography>
                        </Alert>
                    )}
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose} disabled={running}>Done</Button>
                <LoadingButton variant="contained" onClick={() => void run()} loading={running} disabled={!workoutId || loading}>
                    Run test
                </LoadingButton>
            </DialogActions>
        </Dialog>
    );
}

export default function GeneratedAssessmentChecks({editId, servers, checks, onChange, disabled}: {
    editId: string;
    servers: AssessmentCheckServer[];
    checks: AssessmentHttpCheck[];
    onChange: (checks: AssessmentHttpCheck[]) => void;
    disabled: boolean;
}) {
    const headingId = useId();
    const [serverName, setServerName] = useState("");
    const [objective, setObjective] = useState("");
    const [confirmed, setConfirmed] = useState(false);
    const [generating, setGenerating] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [proposal, setProposal] = useState<AssessmentHttpCheck | null>(null);
    const [testing, setTesting] = useState<{check: AssessmentHttpCheck; revision: string} | null>(null);
    const [results, setResults] = useState<Record<string, {revision: string; result: AssessmentTestResult}>>({});
    const eligible = servers.filter(server => server.name && server.image);
    const target = eligible.find(server => server.name === serverName);
    const names = eligible.map(server => server.name);
    const canGenerate = !disabled && !generating && !!target && !!objective.trim() && confirmed && !proposal;
    const serverSaved = (check: AssessmentHttpCheck) => eligible.find(server => server.name === check.server)?.saved !== false;
    const revision = (check: AssessmentHttpCheck) => JSON.stringify([check, eligible.find(server => server.name === check.server)?.image]);
    const openTest = (check: AssessmentHttpCheck) => setTesting({check, revision: revision(check)});

    const generate = async () => {
        if (!canGenerate || !target) return;
        setGenerating(true);
        setError(null);
        try {
            setProposal(await assessmentChecksService.generate(editId, {server: target.name, image: target.image, objective: objective.trim()}));
        } catch (err) {
            setError(errorMessage(err, "Could not generate the assessment check draft."));
        } finally {
            setGenerating(false);
        }
    };

    const checkStatus = (check: AssessmentHttpCheck) => {
        const test = results[check.id];
        const result = test && test.revision === revision(check) ? test.result : null;
        return result && isValidHttpCheck(check, names) ? `Test ${resultLabel[result.status].toLowerCase()}` : "Untested changes";
    };

    return (
        <Stack component="section" aria-labelledby={headingId} spacing={1.5} sx={{pt: 2}}>
            <Typography id={headingId} variant="h6" component="h3">HTTP response checks</Typography>
            <Typography variant="body2" color="text.secondary">
                Generate a draft that checks the HTTP status from one lab server. Review the fields before adding it to the specification.
            </Typography>
            {eligible.length === 0 && <Alert severity="info">Select a checked-in Linux image for a learner server to generate a check.</Alert>}
            <TextField select label="Target server" size="small" value={target?.name ?? ""}
                disabled={disabled || generating || !eligible.length || !!proposal}
                onChange={event => { setServerName(event.target.value); setConfirmed(false); }}
                helperText={target ? [target.image, target.os].filter(Boolean).join(" · ") : undefined}>
                {eligible.map(server => <MenuItem key={server.name} value={server.name}>{server.name}</MenuItem>)}
            </TextField>
            <TextField label="Learning objective" size="small" multiline minRows={2} value={objective}
                disabled={disabled || generating || !!proposal} inputProps={{maxLength: 1200}}
                onChange={event => { setObjective(event.target.value); setConfirmed(false); }} />
            <FormControlLabel control={<Checkbox checked={confirmed} disabled={disabled || generating || !!proposal}
                onChange={event => setConfirmed(event.target.checked)} />}
                label="Send this objective and the selected image and OS context to the configured AI provider using this project's API credits." />
            <Box><LoadingButton variant="outlined" onClick={() => void generate()} loading={generating} disabled={!canGenerate}>Generate draft</LoadingButton></Box>
            {error && <Alert severity="error">{error}</Alert>}
            {proposal && (
                <Paper variant="outlined" sx={{p: 2}}>
                    <Stack spacing={1.5}>
                        <Typography variant="subtitle1" component="h4">Review generated draft</Typography>
                        <Typography variant="body2" color="text.secondary">Target server · {proposal.server}</Typography>
                        <CheckFields check={proposal} onChange={setProposal} disabled={disabled} />
                        {!serverSaved(proposal) && <Typography variant="body2" color="text.secondary">Save the target server configuration before testing.</Typography>}
                        <Stack direction="row" gap={1} flexWrap="wrap" alignItems="center">
                            <Chip label={checkStatus(proposal)} size="small" variant="outlined" />
                            <Button size="small" onClick={() => openTest(proposal)} disabled={disabled || !serverSaved(proposal) || !isValidHttpCheck(proposal, names)}>Test check</Button>
                            <Button size="small" onClick={() => { setProposal(null); setConfirmed(false); }} disabled={disabled}>Discard draft</Button>
                            <Button size="small" variant="contained" disabled={disabled || !isValidHttpCheck(proposal, names)} onClick={() => {
                                onChange([...checks, proposal]);
                                setProposal(null);
                                setObjective("");
                                setConfirmed(false);
                            }}>Add reviewed check</Button>
                        </Stack>
                    </Stack>
                </Paper>
            )}
            {checks.map((check, index) => (
                <Paper key={check.id} variant="outlined" sx={{p: 2}}>
                    <Stack spacing={1.5}>
                        <Typography color="text.secondary" variant="body2">Target server · {check.server}</Typography>
                        <CheckFields check={check} disabled={disabled}
                            onChange={updated => onChange(checks.map((item, position) => position === index ? updated : item))} />
                        {!names.includes(check.server) && <Alert severity="warning">This check needs its target server in the specification.</Alert>}
                        {!serverSaved(check) && <Typography variant="body2" color="text.secondary">Save the target server configuration before testing.</Typography>}
                        <Stack direction="row" alignItems="center" gap={1} flexWrap="wrap">
                            <Chip label={checkStatus(check)} size="small" variant="outlined" />
                            <Button size="small" onClick={() => openTest(check)} disabled={disabled || !serverSaved(check) || !isValidHttpCheck(check, names)}>Test check</Button>
                            <Button color="error" size="small" disabled={disabled} onClick={() => onChange(checks.filter((_, position) => position !== index))}>
                                Remove check
                            </Button>
                        </Stack>
                    </Stack>
                </Paper>
            ))}
            {testing && (
                <AssessmentCheckTestDialog editId={editId} check={testing.check} onClose={() => setTesting(null)}
                    onResult={result => setResults(previous => ({...previous, [testing.check.id]: {revision: testing.revision, result}}))} />
            )}
        </Stack>
    );
}
