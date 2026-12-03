import {Close, EditOutlined} from "@mui/icons-material";
import {Alert, Button, Dialog, DialogContent, DialogTitle, IconButton, List, Paper, Stack, useTheme} from "@mui/material";
import DialogActions from "@mui/material/DialogActions";
import React from "react";
import {useNavigate} from "react-router-dom";
import {URL_TEACHER_SERVERS_EDITOR} from "../../../../router/urls";
import {AgogeImage} from "../../../../services/Server/image.model";
import ChipListView from "../../../Common/ChipListView";
import ReviewItemValueOrSkeleton from "../../Specifications/NewEditor/Review/ReviewItemValueOrSkeleton";
import {describeImageWorkflow, ImageWorkflowStatus} from "../ImageWorkflowStatus";
import type {ImageWorkflowAction} from "../ImageWorkflowStatus";
import NestedGuestDetails from "../Forms/NestedImage/NestedGuestDetails";
import {
    ImageListItem,
    NestedListItem,
    ItemValue,
    SectionLabel,
    ItemKeyWrapper
} from "./DialogFieldStyles";

interface ImageDetails {
    open: boolean;
    image: AgogeImage | null;
    onClose: () => void;
    loading: boolean;
    pendingAction?: ImageWorkflowAction;
    onEdit?: (image: AgogeImage) => void;
}

export const ImageDetailsDialog: React.FC<ImageDetails> = (props) => {
    const theme = useTheme();
    const navigate = useNavigate();
    const image = props.image;
    const loading = props.loading;
    const operatingSystem = image?.base_family ? image.base_family : image?.os;

    const handleOnClose = () => {
        if (props.onClose) {
            props.onClose();
        }
    }

    const onNavigateToEdit = () => {
        if (image) {
            if (props.onEdit) {
                props.onEdit(image);
                return;
            }
            const href = `${URL_TEACHER_SERVERS_EDITOR}/${image.name}`
            navigate(href);
        }
    }

    return (
        <>
            {
                image && (
                    <Dialog
                        open={props.open}
                        onClose={handleOnClose}
                        maxWidth={"md"}
                        fullWidth
                    >
                        <DialogTitle justifyContent={"center"}>
                            <Stack direction={'row'} alignItems={'center'} justifyContent={'space-between'} gap={1}>
                                <span style={{minWidth: 0, overflowWrap: 'anywhere'}}>{`${image.name} details`}</span>
                                <IconButton
                                    onClick={handleOnClose}
                                    aria-label={"close image details"}
                                    color={"error"}
                                    title={"Close image details"}

                                >
                                    <Close />
                                </IconButton>
                            </Stack>
                        </DialogTitle>
                        <DialogContent sx={{px: {xs: 1, sm: 3}}}>
                            {image.is_shared && <Alert severity="warning" sx={{mb: 2}}>
                                This image is shared across sites. Create a copy to customize its settings for this site.
                            </Alert>}
                            <Stack sx={{padding: {xs: 1, sm: 2}}} component={Paper} elevation={1}>
                                <ImageWorkflowStatus image={image} pendingAction={props.pendingAction} />
                                <Stack sx={{paddingY: theme.spacing(1)}} direction={'row'} alignItems={'center'}
                                       justifyContent={'space-between'} flexWrap={'wrap'} gap={1}>
                                    <SectionLabel variant={'h6'}>Details</SectionLabel>
                                    <Button
                                        onClick={() => onNavigateToEdit()}
                                        size={'small'}
                                        color={"info"}
                                        disabled={loading || describeImageWorkflow(image, props.pendingAction).busy}
                                        endIcon={<EditOutlined/>}
                                    >
                                        {image.is_shared ? 'Copy and edit settings' : 'Edit settings'}
                                    </Button>
                                </Stack>

                                <List  sx={{padding: 0}} component={Paper} variant={'outlined'}>
                                    <ImageListItem disableAlternatingColors sx={{alignItems: 'flex-start'}} divider>
                                        <ItemValue>
                                            <NestedListItem>
                                                <ItemKeyWrapper>Used by</ItemKeyWrapper>
                                                <ReviewItemValueOrSkeleton
                                                    value={image.is_shared ? 'Shared across sites' : 'This site only'}
                                                    loading={loading}
                                                />
                                            </NestedListItem>
                                            <NestedListItem>
                                                <ItemKeyWrapper>Description</ItemKeyWrapper>
                                                <ReviewItemValueOrSkeleton
                                                    value={image.description}
                                                    loading={loading}
                                                />
                                            </NestedListItem>

                                            <NestedListItem>
                                                <ItemKeyWrapper>Operating System (OS)</ItemKeyWrapper>
                                                <ReviewItemValueOrSkeleton
                                                    value={operatingSystem}
                                                    loading={loading}
                                                />
                                            </NestedListItem>

                                            <NestedListItem>
                                                <ItemKeyWrapper>Image</ItemKeyWrapper>
                                                <ReviewItemValueOrSkeleton
                                                    value={image.image}
                                                    loading={loading}
                                                />
                                            </NestedListItem>

                                            <NestedListItem>
                                                <ItemKeyWrapper>Machine Type</ItemKeyWrapper>
                                                <ReviewItemValueOrSkeleton
                                                    value={image.machine_type}
                                                    loading={loading}
                                                />
                                            </NestedListItem>

                                            <NestedListItem>
                                                <ItemKeyWrapper>Human Interaction</ItemKeyWrapper>
                                                {/* TODO: Convert this to a list of connections */}
                                                <ReviewItemValueOrSkeleton
                                                    value={JSON.stringify(image.human_interaction)}
                                                    loading={loading}
                                                />
                                            </NestedListItem>

                                            <NestedListItem>
                                                <ItemKeyWrapper>
                                                    Labels
                                                </ItemKeyWrapper>
                                                <ReviewItemValueOrSkeleton
                                                    value={<ChipListView values={image.labels || []} />}
                                                    loading={loading}
                                                />
                                            </NestedListItem>
                                        </ItemValue>
                                    </ImageListItem>
                                </List>
                                {image.nested && <NestedGuestDetails spec={image.nested} build={image.nested_build} />}
                            </Stack>
                        </DialogContent>
                        <DialogActions>
                            <Button onClick={handleOnClose}>Close</Button>
                        </DialogActions>
                    </Dialog>
                )
            }
        </>
    );
}
