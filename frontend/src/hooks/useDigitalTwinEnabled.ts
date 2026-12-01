import {useEffect, useState} from "react";
import {useAuthContext} from "../context/AuthContext";
import {digitalTwinService} from "../services/DigitalTwin/digital-twin.service";

let cached: {uid: string; request: Promise<boolean>} | null = null;

const getEnabled = (uid: string) => {
    if (cached?.uid === uid) return cached.request;

    const request = digitalTwinService.getConfig().then(config => config.enabled === true).catch(() => {
        if (cached?.request === request) cached = null;
        return false;
    });
    cached = {uid, request};
    return request;
};

export const useDigitalTwinEnabled = (): boolean => {
    const {agogeUser: {user}} = useAuthContext();
    const uid = user?.permissions.instructor ? user.uid : null;
    const [state, setState] = useState<{uid: string; enabled: boolean} | null>(null);

    useEffect(() => {
        if (!uid) return;
        let active = true;
        getEnabled(uid).then(enabled => {
            if (active) setState({uid, enabled});
        });
        return () => { active = false; };
    }, [uid]);

    return state?.uid === uid && state.enabled;
};
