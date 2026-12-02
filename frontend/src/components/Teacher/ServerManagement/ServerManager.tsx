import {ComputerOutlined, LockOpenOutlined, SaveOutlined} from "@mui/icons-material";
import PublicIcon from "@mui/icons-material/Public";
import {Backdrop, Skeleton, Stack, Typography} from "@mui/material";
import React, {useEffect} from "react";
import {useAuthContext} from "../../../context/AuthContext";
import {useDrawer} from "../../Common/InfoDrawer/InfoDrawerContext";
import ImageListTable from "./ImageListTable";

const ServerManager: React.FC = () => {
    const {firebaseUser } = useAuthContext();
    const { setShowButton, drawerData } = useDrawer();

    useEffect(() => {
        setShowButton(true);
        drawerData.header = "Working with server images";
        drawerData.items = [
            {title: "Check out", text: "Create a working server from the image. The status shows when it is ready to connect.", icon: <LockOpenOutlined />},
            {title: "Connect", text: "Install software and update files on the working server. Start it first if it is stopped.", icon: <ComputerOutlined />},
            {title: "Check in", text: "Save your changes as the reusable image for future lab builds. Agoge removes the working server after imaging.", icon: <SaveOutlined />},
            {title: "Shared across sites", text: "Use Copy and check out to make an image for this site. Select the new image name in labs that should use your changes.", icon: <PublicIcon />},
        ];
        return () => {
            setShowButton(false);
        };
    }, [setShowButton, drawerData]);

    return (
        <Stack spacing={2} sx={{width: '100%', minWidth: 0}}>
            <Stack spacing={0.5} sx={{px: {xs: 1, sm: 2}}}>
                <Typography component="h1" variant="h5">Server images</Typography>
                <Typography variant="body2" color="text.secondary">
                    Check out an image to update software or files on a working server. Check it in to publish the updated image for lab builds.
                </Typography>
            </Stack>
            {firebaseUser.user ? <ImageListTable /> : (
                <Backdrop sx={{zIndex: (theme) => theme.zIndex.drawer + 1}} open>
                    <Skeleton variant="rectangular" width="100%" height={50} />
                </Backdrop>
            )}
        </Stack>
    );
};

export default ServerManager;
