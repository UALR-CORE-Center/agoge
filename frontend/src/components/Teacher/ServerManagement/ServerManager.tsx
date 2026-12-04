import {ComputerOutlined, FolderOutlined, LockOpenOutlined, SaveOutlined} from "@mui/icons-material";
import PublicIcon from "@mui/icons-material/Public";
import {Backdrop, Box, Skeleton, Stack, Tab, Tabs, Typography} from "@mui/material";
import React, {useEffect, useId, useState} from "react";
import {useAuthContext} from "../../../context/AuthContext";
import {URL_ADMIN_MANAGE_PROJECT} from "../../../router/urls";
import {useDrawer} from "../../Common/InfoDrawer/InfoDrawerContext";
import ImageListTable from "./ImageListTable";
import LabFiles from "./LabFiles/LabFiles";

type ServerResource = 'images' | 'files';

const ServerManager: React.FC = () => {
    const {firebaseUser, agogeUser} = useAuthContext();
    const { setShowButton, drawerData } = useDrawer();
    const [resource, setResource] = useState<ServerResource>('images');
    const [showFiles, setShowFiles] = useState(false);
    const tabId = useId();

    useEffect(() => {
        setShowButton(true);
        drawerData.header = resource === 'images' ? "Working with server images" : "Working with lab files";
        drawerData.items = resource === 'images' ? [
            {title: "Check out", text: "Create a working server from the image. The status shows when it is ready to connect.", icon: <LockOpenOutlined />},
            {title: "Connect", text: "Install software and update files on the working server. Start it first if it is stopped.", icon: <ComputerOutlined />},
            {title: "Check in", text: "Save your changes as the reusable image for future lab builds. Agoge removes the working server after imaging.", icon: <SaveOutlined />},
            {title: "Shared across sites", text: "Use Copy and check out to make an image for this site. Select the new image name in labs that should use your changes.", icon: <PublicIcon />},
        ] : [
            {title: "Download", text: "Get the published version of a Raspberry Pi image or another lab file.", icon: <FolderOutlined />},
            {title: "Check out", text: "Reserve a file managed by your site for editing and download the published version.", icon: <LockOpenOutlined />},
            {title: "Check in", text: "Upload a replacement to publish a new version for all connected sites. Earlier versions remain in the file history.", icon: <SaveOutlined />},
            {title: "Create an editable copy", text: "Make an independent copy that your site manages in the shared catalog.", icon: <PublicIcon />},
        ];
        return () => {
            setShowButton(false);
        };
    }, [setShowButton, drawerData, resource]);

    return (
        <Stack spacing={2} sx={{width: '100%', minWidth: 0}}>
            <Stack spacing={0.5} sx={{px: {xs: 1, sm: 2}}}>
                <Typography component="h1" variant="h5">{resource === 'images' ? 'Server images' : 'Lab files'}</Typography>
                <Typography variant="body2" color="text.secondary">
                    {resource === 'images'
                        ? 'Check out an image to update software or files on a working server. Check it in to publish the updated image for lab builds.'
                        : 'Publish Raspberry Pi images, configuration files, and other lab downloads for all connected Agoge sites.'}
                </Typography>
            </Stack>
            {firebaseUser.user ? <>
                <Tabs
                    aria-label="Server resources"
                    value={resource}
                    onChange={(_, selected: ServerResource) => {
                        setResource(selected);
                        if (selected === 'files') setShowFiles(true);
                    }}
                    sx={{borderBottom: 1, borderColor: 'divider'}}
                >
                    <Tab value="images" label="Server images" id={`${tabId}-images-tab`} aria-controls={`${tabId}-images-panel`} />
                    <Tab value="files" label="Lab files" id={`${tabId}-files-tab`} aria-controls={`${tabId}-files-panel`} />
                </Tabs>
                <Box role="tabpanel" id={`${tabId}-images-panel`} aria-labelledby={`${tabId}-images-tab`} hidden={resource !== 'images'}>
                    <ImageListTable />
                </Box>
                <Box role="tabpanel" id={`${tabId}-files-panel`} aria-labelledby={`${tabId}-files-tab`} hidden={resource !== 'files'}>
                    {showFiles && <LabFiles
                        key={firebaseUser.user.uid} active={resource === 'files'} userId={firebaseUser.user.uid}
                        adminSettingsPath={agogeUser.user?.permissions.admin ? URL_ADMIN_MANAGE_PROJECT : undefined}
                    />}
                </Box>
            </> : (
                <Backdrop sx={{zIndex: (theme) => theme.zIndex.drawer + 1}} open>
                    <Skeleton variant="rectangular" width="100%" height={50} />
                </Backdrop>
            )}
        </Stack>
    );
};

export default ServerManager;
