import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import {LoadingButton} from '@mui/lab';
import {Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, Divider, LinearProgress, Stack, TextField, Typography} from '@mui/material';
import React, {useEffect, useState} from 'react';
import {AgogeImage} from '../../../services/Server/image.model';
import {imageService} from '../../../services/Server/image.service';
import {localImageNameError, suggestLocalImageName} from '../../../utilities/sharedImage';

interface Props {
    image: AgogeImage | null;
    existingNames?: string[];
    action?: 'edit' | 'checkOut';
    onClose: () => void;
    onCopied: (image: AgogeImage) => void | Promise<void>;
    onEditShared?: (image: AgogeImage) => void;
}

export const SharedImageCopyDialog: React.FC<Props> = ({image, existingNames = [], action = 'edit', onClose, onCopied, onEditShared}) => {
    const [name, setName] = useState('');
    const [copying, setCopying] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        if (image) {
            setName(suggestLocalImageName(image.name, existingNames));
            setError('');
        }
    }, [image?.name]);

    const nameError = image ? localImageNameError(name, image.name, existingNames) : '';
    const handleCopy = async () => {
        if (!image || nameError || copying) return;
        setCopying(true);
        setError('');
        try {
            const localImage = await imageService.copy(image.name, name);
            // Never open the editor or check out a source while a copy is incomplete.
            if (!localImage.name || localImage.name !== name || localImage.is_shared !== false || localImage.image_exists !== true) {
                throw new Error('The local image is not ready. Refresh the image list before trying again.');
            }
            await onCopied(localImage);
        } catch (error) {
            setError(error instanceof Error && error.message ? error.message : 'Could not copy the image. Please try again.');
        } finally {
            setCopying(false);
        }
    };

    return (
        <Dialog open={!!image} onClose={copying ? undefined : onClose} maxWidth="sm" fullWidth aria-labelledby="copy-image-title">
            <DialogTitle id="copy-image-title" sx={{overflowWrap: 'anywhere'}}>Copy {image?.name}</DialogTitle>
            <DialogContent>
                <Stack spacing={2} sx={{pt: 1}}>
                    {image?.is_shared && <Alert severity="info">This server image is shared across sites.</Alert>}
                    <Typography>Agoge copies the last checked-in image under a new name for this site.</Typography>
                    {action === 'checkOut' ? <Typography variant="body2" color="text.secondary">
                        Agoge then starts a separate working server from the copy. Changes you make there belong to the copy.
                    </Typography> : <Typography variant="body2" color="text.secondary">
                        Labs at this site can select the new name to use the copy.
                    </Typography>}
                    <TextField
                        autoFocus
                        fullWidth
                        label="Image name for this site"
                        value={name}
                        onChange={(event) => {setName(event.target.value); setError('');}}
                        disabled={copying}
                        error={!!nameError}
                        helperText={nameError || 'Use this name when selecting the customized image for a lab.'}
                        inputProps={{maxLength: 54}}
                    />
                    {copying && <Stack spacing={1} role="status">
                        <Typography variant="body2">Copying the image for this site.</Typography>
                        <LinearProgress aria-label="Copying the server image" />
                    </Stack>}
                    {error && <Alert severity="error">{error}</Alert>}
                    {image?.can_edit_shared && onEditShared && <>
                        <Divider />
                        <Typography variant="subtitle2">Administrator option</Typography>
                        <Typography variant="body2">Editing the shared image can affect labs across every site that uses it.</Typography>
                        <Button color="warning" variant="outlined" disabled={copying} onClick={() => onEditShared(image)}>
                            {action === 'checkOut' ? 'Check out shared image' : 'Edit shared image'}
                        </Button>
                    </>}
                </Stack>
            </DialogContent>
            <DialogActions sx={{flexWrap: 'wrap', gap: 1, '& > :not(style) ~ :not(style)': {ml: 0}}}>
                <Button onClick={onClose} disabled={copying}>Cancel</Button>
                <LoadingButton onClick={handleCopy} loading={copying} disabled={!!nameError} startIcon={<ContentCopyIcon />} loadingPosition="start" variant="contained">
                    {action === 'checkOut' ? (image?.is_shared ? 'Copy for this site and check out' : 'Copy and check out') : 'Copy for this site and edit'}
                </LoadingButton>
            </DialogActions>
        </Dialog>
    );
};
