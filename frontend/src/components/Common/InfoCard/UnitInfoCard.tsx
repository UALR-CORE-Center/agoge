import {CopyAll, OpenInNew} from "@mui/icons-material";
import {Alert, Box, Button, Divider, IconButton, Link, Paper, Tooltip, Typography} from "@mui/material";
import Chip from "@mui/material/Chip";
import React, {useState} from "react";
import {useClipboard} from "../../../hooks/useClipboard";
import {URL_STUDENT_JOIN} from "../../../router/urls";
import {absoluteUrl} from "../../../utilities/appContext";
import {wireGuardHubEndpoint} from "../../../services/WireGuard/wireguard.utils";
import {WireGuardLabStatus} from "../../Teacher/WireGuard/WireGuardLabStatus";
import {WireGuardLabSettingsDialog} from "../../Teacher/WireGuard/WireGuardLabSettingsDialog";

interface UnitInfoCardProps {
    data: any;
    isLoading?: boolean;
    buildId?: string;
    onRemoteLabSettingsSaved?: () => void | Promise<void>;
}

export const UnitInfoCard: React.FC<UnitInfoCardProps> = (props) => {
    const {copy} = useClipboard();
    const [editingRemoteLab, setEditingRemoteLab] = useState(false);
    const [settingsSaved, setSettingsSaved] = useState(false);
    const {summary, workspace_settings, join_code, roster, wireguard_endpoint, wireguard_lease} = props.data;
    const hubPort = wireguard_lease?.hub_port;
    const peerEndpoint = hubPort ? wireGuardHubEndpoint(hubPort)
        : wireguard_endpoint ? `${wireguard_endpoint.hostname.replace(/\.$/, "")}:${wireguard_endpoint.port}` : "";
    const copyEndpointLabel = hubPort ? "Copy shared hub endpoint" : "Copy gateway DNS and port";
    const totalCapacity = workspace_settings ? workspace_settings.count : 0;
    const joinUrl = absoluteUrl(URL_STUDENT_JOIN);
    const unitId = props.buildId || props.data.id;
    return (
        <>
            <Paper
                elevation={1}
                component="section"
                aria-labelledby="unit-info-h2"
                sx={{
                    padding: { xs: 1.5, sm: 2 },
                    marginBottom: '16px',
                    width: '100%',
                    minWidth: 0,
                }}
            >
                <Typography id="unit-info-h2" variant="h4" component="h2" gutterBottom sx={{ overflowWrap: "anywhere" }}>
                    {summary.name}
                </Typography>

                <Divider sx={{my: 2}} />

                {summary?.teacher_instructions_url !== null && (
                    <Button
                        component="a"
                        variant="contained"
                        color="primary"
                        target={"_blank"}
                        href={absoluteUrl(`/documents/${summary.teacher_instructions_url}`)}
                        sx={{ marginBottom: 1 }}
                        endIcon={<OpenInNew />}
                    >
                        Instructions
                    </Button>
                )}

                <Typography variant="body1" component="p" gutterBottom sx={{ overflowWrap: "anywhere" }}>
                    {summary.description}
                </Typography>

                {summary.author && (
                    <Typography variant="body1" component="p" sx={{my: 1, fontWeight: 800}}>
                        Author: <Chip label={summary.author} sx={{borderRadius: 1}} size={"small"} />
                    </Typography>
                )}

                {totalCapacity ? (
                    <Typography
                        variant="body1"
                        component="p"
                        sx={{ display: 'flex', alignItems: 'center', fontWeight: 800 }}
                    >
                        Capacity:{' '}
                        <Chip
                            label={`${roster ? roster : 0}/${totalCapacity}`}
                            sx={{ borderRadius: '4px', mx: 1 }}
                            size="small"
                        />
                    </Typography>
                ) : null}

                {join_code && (
                    <Box component="section" aria-labelledby="join-code-h3" sx={{ mt: 2 }}>
                        <Divider sx={{ my: 2 }} />
                        <Typography
                            id="join-code-h3"
                            component="h3"
                            variant="subtitle1"
                            gutterBottom
                            sx={{
                                position: 'absolute',
                                width: 1,
                                height: 1,
                                p: 0,
                                m: -1,
                                overflow: 'hidden',
                                clip: 'rect(0 0 0 0)',
                                whiteSpace: 'nowrap',
                                border: 0,
                            }}
                        >
                            How students join
                        </Typography>

                        <Typography component="p" gutterBottom>
                            Students can join the assignment by visiting{' '}
                            <Link
                                href={joinUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                                sx={{ mx: 0.5, overflowWrap: 'anywhere' }}
                            >
                                {joinUrl}
                            </Link>{' '}
                            and entering the code below:
                        </Typography>

                        <Box sx={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 1 }}>
                            <Typography component="p" sx={{ fontWeight: 800, m: 0 }}>
                                Join Code:
                            </Typography>

                            <Paper
                                variant="outlined"
                                sx={{ display: 'flex', alignItems: 'center', px: 1 }}
                                aria-label="Join code container"
                            >
                                <Typography
                                    variant="h6"
                                    component="span"
                                    sx={{ flexGrow: 1, fontFamily: 'monospace' }}
                                >
                                    {join_code}
                                </Typography>

                                <Tooltip title="Copy Join Code" leaveDelay={200} arrow describeChild>
                <span>
                  <IconButton
                      aria-label="Copy join code"
                      onClick={() => copy(join_code)}
                  >
                    <CopyAll />
                  </IconButton>
                </span>
                                </Tooltip>
                            </Paper>
                        </Box>
                    </Box>
                )}

                {wireguard_endpoint && (
                    <Box component="section" aria-labelledby="wireguard-endpoint-h3" sx={{ mt: 2 }}>
                        <Divider sx={{ my: 2 }} />
                        <Typography
                            id="wireguard-endpoint-h3"
                            component="h3"
                            variant="subtitle1"
                            sx={{ fontWeight: 800 }}
                            gutterBottom
                        >
                            Remote lab connection
                        </Typography>

                        <Box sx={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 1, mb: 1 }}>
                            <Typography component="p" sx={{ fontWeight: 800, m: 0 }}>
                                Connection ID:
                            </Typography>
                            <Paper
                                variant="outlined"
                                sx={{ display: 'flex', alignItems: 'center', px: 1, minWidth: 0, maxWidth: '100%' }}
                                aria-label="Remote lab connection ID container"
                            >
                                <Typography component="span" sx={{ fontFamily: 'monospace', overflowWrap: 'anywhere', minWidth: 0 }}>
                                    {wireguard_endpoint.connection_id || "Pending"}
                                </Typography>
                                <Tooltip title="Copy remote lab connection ID" leaveDelay={200} arrow describeChild>
                                    <span>
                                        <IconButton
                                            aria-label="Copy remote lab connection ID"
                                            disabled={!wireguard_endpoint.connection_id}
                                            onClick={() => copy(wireguard_endpoint.connection_id)}
                                        >
                                            <CopyAll />
                                        </IconButton>
                                    </span>
                                </Tooltip>
                            </Paper>
                            <Chip
                                label={`Endpoint ${wireguard_endpoint.status}`}
                                size="small"
                            />
                        </Box>

                        <Typography variant="body2" sx={{mb: 1}}>
                            Gateway number: {wireguard_endpoint.id}
                        </Typography>

                        <Box sx={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 1 }}>
                            <Typography component="p" sx={{ fontWeight: 800, m: 0 }}>
                                {hubPort ? "Shared hub endpoint" : "Gateway DNS:"}
                            </Typography>
                            <Typography component="span" sx={{ fontFamily: 'monospace', overflowWrap: 'anywhere', minWidth: 0 }}>
                                {peerEndpoint}
                            </Typography>
                            <Tooltip title={copyEndpointLabel} leaveDelay={200} arrow describeChild>
                                <span>
                                    <IconButton
                                        aria-label={copyEndpointLabel}
                                        onClick={() => copy(peerEndpoint)}
                                    >
                                        <CopyAll />
                                    </IconButton>
                                </span>
                            </Tooltip>
                        </Box>
                        <WireGuardLabStatus endpoint={wireguard_endpoint} lease={wireguard_lease}
                            unitState={props.data.state} unitId={unitId} />
                        {settingsSaved && <Alert severity="success" sx={{my: 1}}>
                            Remote lab settings saved. They will be applied before the gateway next starts.
                        </Alert>}
                        {wireguard_lease && unitId && <>
                            <Button variant="outlined" sx={{mt: 2}} onClick={() => {
                                setSettingsSaved(false); setEditingRemoteLab(true);
                            }}>Edit remote lab settings</Button>
                            <WireGuardLabSettingsDialog open={editingRemoteLab} unitId={unitId}
                                onClose={() => setEditingRemoteLab(false)} onSaved={async () => {
                                    await props.onRemoteLabSettingsSaved?.();
                                    setSettingsSaved(true);
                                }} />
                        </>}
                    </Box>
                )}
            </Paper>
        </>
    )
}
