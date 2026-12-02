import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import {Button, Paper, Stack, Typography} from '@mui/material';
import {URL_STUDENT_WORKOUT} from '../../router/urls';
import type {
    WorkoutFull,
    WorkoutServer,
    WorkoutTopologyConnection,
    WorkoutTopologyNode,
} from '../../services/Workout/workout.model';
import {WorkoutStates} from '../../types/AgogeStates';
import {absoluteUrl} from '../../utilities/appContext';
import {WorkoutConnectButton} from '../Buttons/ConnectButton/WorkoutConnectButton';
import {studentConnections} from '../Teacher/Specifications/NewEditor/ServerForm/nestedServer';
import {StudentLabMap} from './LabMap/StudentLabMap';

const protocolNames = {
    ssh: 'SSH terminal',
    rdp: 'RDP desktop',
    vnc: 'VNC desktop',
};

function visibleServers(workoutFull: WorkoutFull): WorkoutServer[] {
    return (workoutFull.servers ?? workoutFull.workout.servers ?? []).filter(server =>
        server.name && !server.hidden && !server.community_proxy && !server.dns_hostname
        && !/(^|-)display-guacamole($|-)/i.test(server.name),
    );
}

function legacyTopology(servers: WorkoutServer[], workout: WorkoutFull['workout']) {
    // During a rolling deploy, the previous API can supply the device list before it supplies topology.
    const nodes = servers.filter(server => !server.community_server).map((server): WorkoutTopologyNode => {
        const descriptors = (workout.proxy_connections ?? [])
            .filter(entry => entry.server === server.name && typeof entry.idx === 'number'
                && Number.isSafeInteger(entry.idx) && entry.idx >= 0)
            .sort((a, b) => Number(a.idx) - Number(b.idx));
        const interactions = (server.human_interaction ?? []).filter(interaction => interaction.display);
        const connections = interactions.flatMap(({protocol, nested_guest}, position): WorkoutTopologyConnection[] => {
            const entry = descriptors[position];
            if (!entry || (protocol !== 'ssh' && protocol !== 'rdp' && protocol !== 'vnc')) return [];
            return [{protocol, index: Number(entry.idx), label: nested_guest}];
        });
        return {
            id: server.name,
            label: server.name.startsWith(workout.id + '-') ? server.name.slice(workout.id.length + 1) : server.name,
            kind: 'server',
            group: 'cloud',
            scope: 'workout',
            addresses: (server.nics ?? []).flatMap(nic => nic.internal_ip ? [nic.internal_ip] : []),
            server_name: server.name,
            connections,
        };
    });
    return {nodes, edges: []};
}

export default function WorkoutLabMap({workoutFull}: {workoutFull: WorkoutFull}) {
    const {workout} = workoutFull;
    const servers = visibleServers(workoutFull);
    const topology = workoutFull.topology ?? legacyTopology(servers, workout);
    const webApps = (workout.web_applications ?? []).filter(app => typeof app.url === 'string' && app.url);

    const getDeviceSummary = (node: WorkoutTopologyNode) => {
        const connections = node.connections ?? [];
        if (connections.length > 1) return 'Multiple connections';
        const [connection] = connections;
        return connection && protocolNames[connection.protocol];
    };

    const renderConnectionAction = (node: WorkoutTopologyNode) => {
        const server = servers.find(item => item.name === node.server_name);
        if (!server || node.scope !== 'workout') return null;
        const connections = node.connections ?? [];
        const directConnections = studentConnections(server.human_interaction, !!server.nics?.[0]?.ip_aliases?.length);
        if (!connections.length && !directConnections.length) return null;

        const running = String(workout.state) === String(WorkoutStates.RUNNING)
            && (!node.state || node.state === 'running');

        return (
            <Stack key={node.id} spacing={1}>
                {connections.map(({protocol, index, label}) => {
                    const action = protocol === 'ssh' ? 'Open terminal' : 'Open desktop';
                    const text = label ? `${action} · ${label}` : action;
                    return running ? (
                        <Button
                            key={index}
                            variant="contained"
                            href={absoluteUrl(`${URL_STUDENT_WORKOUT}/${workout.id}/guacamole/${index}`)}
                            target="_blank"
                            rel="noopener noreferrer"
                            endIcon={<OpenInNewIcon />}
                        >
                            {text}
                        </Button>
                    ) : (
                        <Button key={index} variant="contained" disabled>{text}</Button>
                    );
                })}
                {directConnections.length > 0 && (
                    <WorkoutConnectButton
                        item={{...server, name: node.label, state: running ? WorkoutStates.RUNNING : WorkoutStates.NOT_BUILT}}
                        buttonLabel="Connection details"
                        buttonVariant={connections.length ? "outlined" : "contained"}
                    />
                )}
            </Stack>
        );
    };

    return (
        <Stack spacing={2}>
            {topology.nodes.length > 0 && (
                <StudentLabMap
                    topology={topology}
                    getDeviceSummary={getDeviceSummary}
                    renderConnectionAction={renderConnectionAction}
                />
            )}
            {webApps.length > 0 && (
                <Paper component="section" aria-labelledby="web-apps-h2" sx={{p: 2}}>
                    <Typography id="web-apps-h2" variant="h6" component="h2" gutterBottom>
                        Web Applications
                    </Typography>
                    <Stack direction="row" flexWrap="wrap" gap={1}>
                        {webApps.map((app, index) => (
                            <Button
                                key={`${app.name}-${index}`}
                                variant="outlined"
                                target="_blank"
                                rel="noopener noreferrer"
                                href={String(app.url)}
                                endIcon={<OpenInNewIcon />}
                            >
                                {app.name || 'Web App'}
                            </Button>
                        ))}
                    </Stack>
                </Paper>
            )}
        </Stack>
    );
}
