import {SettingsInputAntenna} from "@mui/icons-material";
import {Button, Stack, Typography} from "@mui/material";
import {useEffect, useState} from "react";
import {Link} from "react-router-dom";
import {URL_TEACHER_CONNECTED_LABS} from "../../../router/urls";
import {digitalTwinService, DigitalTwinSession} from "../../../services/DigitalTwin/digital-twin.service";
import HeadsetJoinInstructions from "../ConnectedLabs/HeadsetJoinInstructions";

export default function UnitDigitalTwin({unitId, unitName}: {unitId: string; unitName?: string}) {
    const [session, setSession] = useState<DigitalTwinSession>();
    const [loadFailed, setLoadFailed] = useState(false);
    useEffect(() => {
        let current = true;
        digitalTwinService.list().then(({sessions, enabled}) => {
            if (current && enabled) {
                setSession(sessions.find(twin => twin.unit_id === unitId && twin.status === "active"));
            }
        }).catch(() => {
            if (current) setLoadFailed(true);
        });
        return () => { current = false; };
    }, [unitId]);
    return (
        <Stack spacing={1} alignItems="flex-start">
            {session?.unit_id === unitId && Date.parse(session.expires_at) > Date.now() && (
                <HeadsetJoinInstructions connectionId={session.connection_id} />
            )}
            {loadFailed && (
                <Typography variant="body2" role="status">
                    Couldn’t load headset instructions. Open Manage digital twin to check this lab’s session.
                </Typography>
            )}
            <Button component={Link} variant="outlined" startIcon={<SettingsInputAntenna />}
                to={{pathname: URL_TEACHER_CONNECTED_LABS, search: new URLSearchParams({unit: unitId}).toString()}}
                state={{unitName}}>Manage digital twin</Button>
        </Stack>
    );
}
