import {ContentCopy} from "@mui/icons-material";
import {Box, Button, IconButton, Link, Stack, Typography} from "@mui/material";
import {useClipboard} from "../../../hooks/useClipboard";
import {URL_DIGITAL_TWIN_JOIN} from "../../../router/urls";
import {absoluteUrl} from "../../../utilities/appContext";

export default function HeadsetJoinInstructions({connectionId, fixedTopic}: {connectionId: string; fixedTopic?: boolean}) {
    const {copy} = useClipboard();
    const joinUrl = absoluteUrl(URL_DIGITAL_TWIN_JOIN);
    return (
        <Stack spacing={0.5} alignItems="flex-start">
            <Typography component="h3" variant="subtitle1" fontWeight={700}>Join from a VR headset</Typography>
            <Typography variant="body2">
                Open <Link href={joinUrl} sx={{overflowWrap: "anywhere"}}>{joinUrl}</Link> in the headset browser,
                enter the five-digit Lab Connection ID, and select <strong>Join</strong>.
                {fixedTopic && " This is the physical lab’s MQTT topic ID."} Anyone with the code can join without signing in.
            </Typography>
            <Box sx={{display: "flex", alignItems: "center", columnGap: 1}}>
                <Typography variant="body2">Lab Connection ID</Typography>
                <Typography component="code" sx={{fontSize: "1.1rem"}}>{connectionId}</Typography>
                <IconButton size="small" aria-label="Copy Lab Connection ID" onClick={() => copy(connectionId)}>
                    <ContentCopy fontSize="small" />
                </IconButton>
            </Box>
            <Button size="small" onClick={() => copy(
                `Open ${joinUrl} in your VR headset browser, enter ${connectionId}, and select Join. No sign-in is required.`
            )}>Copy headset instructions</Button>
        </Stack>
    );
}
