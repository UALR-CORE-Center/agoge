// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import HttpError from '../../../Common/Errors/HttpError';
import {labFilesService, type LabFile} from '../../../../services/LabFiles/lab-files.service';
import {LabFileUploadExpired} from '../../../../services/LabFiles/lab-files-upload';
import LabFiles from './LabFiles';

vi.mock('../../../../services/LabFiles/lab-files.service', () => ({
    labFilesService: {
        list: vi.fn(), create: vi.fn(), checkout: vi.fn(), cancelCheckout: vi.fn(),
        versions: vi.fn(), download: vi.fn(), restore: vi.fn(), copy: vi.fn(), uploadVersion: vi.fn(), verifyPendingUpload: vi.fn(),
    },
}));

const version = {
    id: 'v1', number: 1, filename: 'flight-controller.img', size: 1024, crc32c: 'G5c+5Q==', change_note: '',
    created_at: '2026-12-01T16:00:00Z',
};
const checkout = {by: 'Alex', expires_at: '2027-01-01T16:00:00Z', mine: true};
const piImage: LabFile = {
    id: 'pi-image', name: 'Flight controller', description: 'Space lab', kind: 'raspberry_pi_image',
    board_model: 'Raspberry Pi 5', architecture: 'arm64', source: 'site', can_edit: true, owner_project: 'agoge-test',
    checkout: null, current_version: version,
};

describe('Lab files', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        sessionStorage.clear();
        vi.mocked(labFilesService.download).mockResolvedValue({url: 'https://example.com/lab-file'});
        vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    });

    afterEach(() => {
        cleanup();
        vi.restoreAllMocks();
    });

    it('links administrators to project settings when the shared library cannot load', async () => {
        vi.mocked(labFilesService.list).mockRejectedValue(new Error('Shared Lab files need setup.'));
        render(<MemoryRouter basename="/test-dev" initialEntries={['/test-dev/teacher/servers/manage']}>
            <LabFiles active userId="administrator" adminSettingsPath="/admin/manage/project" />
        </MemoryRouter>);

        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('Shared Lab files need setup.');
        expect(within(alert).getByRole('link', {name: 'Open project settings'}))
            .toHaveAttribute('href', '/test-dev/admin/manage/project');
    });

    it('lets a second instructor download the published version during a checkout', async () => {
        vi.mocked(labFilesService.list).mockResolvedValue([{...piImage, checkout: {...checkout, mine: false}}]);
        render(<LabFiles active userId="instructor" />);

        expect(await screen.findByText('Checked out by Alex')).toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Check in Flight controller'})).not.toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Check out Flight controller'})).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', {name: 'Download Flight controller'}));

        await waitFor(() => expect(labFilesService.download).toHaveBeenCalledWith(piImage.id, version.id, 'site'));
    });

    it('verifies a pending upload after reopening the page without selecting or transferring the file', async () => {
        const pending = {id: 'upload-1', filename: 'updated.img'};
        vi.mocked(labFilesService.list).mockResolvedValue([{...piImage, checkout, pending_upload: pending}]);
        vi.mocked(labFilesService.verifyPendingUpload)
            .mockRejectedValueOnce(new HttpError(409, 'Incomplete', 'lab_file_upload_incomplete'))
            .mockResolvedValueOnce({...piImage, current_version: {...version, number: 2, filename: pending.filename}});
        render(<LabFiles active userId="instructor" />);

        const verify = await screen.findByRole('button', {name: 'Verify and publish updated.img'});
        fireEvent.click(verify);
        expect(await screen.findByRole('alert')).toHaveTextContent('no completed file');
        expect(screen.getByText('Version 1')).toBeInTheDocument();
        fireEvent.click(verify);

        expect(await screen.findByText('updated.img was verified and published.')).toBeInTheDocument();
        expect(screen.getByText('Version 2')).toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Verify and publish updated.img'})).not.toBeInTheDocument();
        expect(labFilesService.verifyPendingUpload).toHaveBeenCalledWith(piImage.id, pending.id);
        expect(labFilesService.uploadVersion).not.toHaveBeenCalled();
    });

    it('retains the initial checkout when a Raspberry Pi upload needs a retry', async () => {
        const newFile = {...piImage, current_version: null, checkout};
        vi.mocked(labFilesService.list).mockResolvedValue([]);
        vi.mocked(labFilesService.create).mockResolvedValue(newFile);
        vi.mocked(labFilesService.uploadVersion).mockRejectedValueOnce(new Error('Connection lost')).mockResolvedValueOnce(piImage);
        render(<LabFiles active userId="instructor" />);
        await screen.findByText(/No lab files yet/);
        fireEvent.click(screen.getByRole('button', {name: 'Upload file'}));

        const dialog = screen.getByRole('dialog');
        fireEvent.change(within(dialog).getByRole('textbox', {name: 'Name'}), {target: {value: 'Flight controller'}});
        fireEvent.change(within(dialog).getByRole('textbox', {name: 'Board model'}), {target: {value: 'Raspberry Pi 5'}});
        fireEvent.change(within(dialog).getByRole('textbox', {name: 'Architecture'}), {target: {value: 'arm64'}});
        const file = new File(['image'], version.filename);
        fireEvent.change(within(dialog).getByLabelText(/^File\s*\*?$/), {target: {files: [file]}});
        const form = within(dialog).getByRole('button', {name: 'Upload and publish'}).closest('form')!;
        fireEvent.submit(form);

        const error = await within(dialog).findByRole('alert');
        expect(error).toHaveTextContent('Connection lost');
        expect(within(dialog).getByRole('button', {name: 'Retry upload'})).toBeEnabled();
        fireEvent.submit(form);

        expect(await screen.findByText('Flight controller was published for all connected sites.')).toBeInTheDocument();
        expect(labFilesService.create).toHaveBeenCalledTimes(1);
        expect(labFilesService.create).toHaveBeenCalledWith({
            name: 'Flight controller', description: '', kind: 'raspberry_pi_image',
            board_model: 'Raspberry Pi 5', architecture: 'arm64',
        });
        expect(labFilesService.uploadVersion).toHaveBeenCalledTimes(2);
        expect(labFilesService.uploadVersion).toHaveBeenLastCalledWith(newFile.id, file, '', expect.any(Object));
    });

    it('distinguishes sent and confirmed bytes and keeps recovery progress when paused', async () => {
        vi.mocked(labFilesService.list).mockResolvedValue([{...piImage, checkout}]);
        const file = new File([new Uint8Array(2048)], version.filename);
        vi.mocked(labFilesService.uploadVersion).mockImplementationOnce((_id, _file, _note, options) => {
            options?.onProgress?.({phase: 'preparing', loaded: 256, total: file.size});
            return new Promise((_, reject) => {
                options?.signal?.addEventListener('abort', () => reject(options.signal?.reason), {once: true});
            });
        }).mockResolvedValueOnce(piImage);
        render(<LabFiles active userId="instructor" />);

        fireEvent.click(await screen.findByRole('button', {name: 'Check in Flight controller'}));
        const dialog = within(screen.getByRole('dialog'));
        fireEvent.change(dialog.getByLabelText(/^File\s*\*?$/), {target: {files: [file]}});
        fireEvent.change(dialog.getByRole('textbox', {name: /Change note/}), {target: {value: 'New version'}});
        fireEvent.submit(dialog.getByRole('button', {name: 'Check in'}).closest('form')!);
        expect(await dialog.findByText('256 B of 2 KiB checked · 12.5%')).toBeInTheDocument();

        const progress = vi.mocked(labFilesService.uploadVersion).mock.calls[0][3]?.onProgress;
        act(() => progress?.({phase: 'uploading', loaded: 512, total: file.size, sent: 768, bytesPerSecond: 1024}));
        expect(dialog.getByText('512 B of 2 KiB confirmed by Cloud Storage · 25%')).toBeInTheDocument();
        expect(dialog.getByText('768 B sent · 1 KiB/s')).toBeInTheDocument();
        expect(dialog.getByRole('progressbar', {name: 'Cloud Storage confirmed progress'}))
            .toHaveAttribute('aria-valuenow', '25');
        const largeFileSize = 2868 * 1024 * 1024;
        act(() => progress?.({phase: 'checking', loaded: largeFileSize - 5 * 1024 * 1024, total: largeFileSize}));
        expect(dialog.getByText('2.8 GiB of 2.8 GiB confirmed by Cloud Storage · 99.8% · 5 MiB awaiting confirmation'))
            .toBeInTheDocument();
        act(() => progress?.({phase: 'offline', loaded: 512, total: file.size}));
        expect(dialog.getByRole('status')).toHaveTextContent('Waiting for a connection');
        act(() => progress?.({phase: 'retrying', loaded: 512, total: file.size, retryAt: Date.now() + 30_000,
            message: 'Cloud Storage is busy.'}));
        expect(dialog.getByText(/Next attempt in \d+ s/)).toBeInTheDocument();
        expect(dialog.getByText('Cloud Storage is busy.')).toBeInTheDocument();

        fireEvent.click(dialog.getByRole('button', {name: 'Pause upload'}));
        expect(await dialog.findByRole('alert')).toHaveTextContent('Upload paused.');
        expect(dialog.getByText('512 B of 2 KiB confirmed by Cloud Storage · 25%')).toBeInTheDocument();
        expect(dialog.queryByText(/Next attempt in/)).not.toBeInTheDocument();
        expect(dialog.getByLabelText(/^File\s*\*?$/)).toBeDisabled();
        fireEvent.click(dialog.getByRole('button', {name: 'Resume upload'}));

        expect(await screen.findByText('Flight controller was published for all connected sites.')).toBeInTheDocument();
        expect(labFilesService.uploadVersion).toHaveBeenLastCalledWith(piImage.id, file, 'New version', expect.any(Object));
    });

    it('offers a new upload when the Cloud Storage session expires', async () => {
        vi.mocked(labFilesService.list).mockResolvedValue([{...piImage, checkout}]);
        vi.mocked(labFilesService.uploadVersion).mockRejectedValueOnce(new LabFileUploadExpired());
        render(<LabFiles active userId="instructor" />);

        fireEvent.click(await screen.findByRole('button', {name: 'Check in Flight controller'}));
        const dialog = within(screen.getByRole('dialog'));
        fireEvent.change(dialog.getByLabelText(/^File\s*\*?$/), {target: {files: [new File(['image'], version.filename)]}});
        fireEvent.change(dialog.getByRole('textbox', {name: /Change note/}), {target: {value: 'New version'}});
        fireEvent.submit(dialog.getByRole('button', {name: 'Check in'}).closest('form')!);

        expect(await dialog.findByRole('alert')).toHaveTextContent(/upload session expired/i);
        expect(dialog.getByRole('button', {name: 'Start new upload'})).toBeEnabled();
    });

    it('offers to retry verification after Cloud Storage confirms the complete file', async () => {
        vi.mocked(labFilesService.list).mockResolvedValue([{...piImage, checkout}]);
        vi.mocked(labFilesService.uploadVersion).mockImplementationOnce(async (_id, file, _note, options) => {
            options?.onProgress?.({phase: 'verifying', loaded: file.size, total: file.size});
            throw new HttpError(503, 'Agoge could not confirm publication.', 'lab_file_verify_retry');
        });
        render(<LabFiles active userId="instructor" />);

        fireEvent.click(await screen.findByRole('button', {name: 'Check in Flight controller'}));
        const dialog = within(screen.getByRole('dialog'));
        fireEvent.change(dialog.getByLabelText(/^File\s*\*?$/), {target: {files: [new File(['image'], version.filename)]}});
        fireEvent.change(dialog.getByRole('textbox', {name: /Change note/}), {target: {value: 'New version'}});
        fireEvent.submit(dialog.getByRole('button', {name: 'Check in'}).closest('form')!);

        expect(await dialog.findByRole('alert')).toHaveTextContent('Agoge could not confirm publication.');
        expect(dialog.getByText('5 B of 5 B confirmed by Cloud Storage · 100%')).toBeInTheDocument();
        expect(dialog.getByRole('button', {name: 'Retry verification'})).toBeEnabled();
    });

    it.each(['site', 'shared'] as const)('uses one copy request after an interrupted response for the %s source', async source => {
        const shared: LabFile = {...piImage, source, can_edit: false, owner_project: source === 'site' ? 'agoge-other' : null};
        const copy: LabFile = {...piImage, id: 'site-copy', name: 'Flight controller (site copy)', checkout};
        vi.mocked(labFilesService.list).mockResolvedValue([shared]);
        vi.mocked(labFilesService.copy).mockRejectedValueOnce(new Error('Connection lost'))
            .mockResolvedValueOnce({status: 'ready', item: copy});
        const firstPage = render(<LabFiles active userId="instructor" />);

        const copyButton = await screen.findByRole('button', {name: 'Create editable copy'});
        fireEvent.click(copyButton);
        let dialog = screen.getByRole('dialog');
        fireEvent.click(within(dialog).getByRole('button', {name: 'Create editable copy'}));
        expect(await within(dialog).findByRole('alert')).toHaveTextContent('Connection lost');
        firstPage.unmount();
        render(<LabFiles active userId="instructor" />);
        fireEvent.click(await screen.findByRole('button', {name: 'Create editable copy'}));
        dialog = screen.getByRole('dialog');
        fireEvent.click(within(dialog).getByRole('button', {name: 'Create editable copy'}));

        expect(await screen.findByText('Flight controller (site copy) was copied to the shared catalog. Your site manages the copy.')).toBeInTheDocument();
        expect(screen.getByRole('button', {name: `Check in ${copy.name}`})).toBeEnabled();
        expect(labFilesService.copy).toHaveBeenCalledTimes(2);
        expect(labFilesService.copy).toHaveBeenCalledWith(shared.id, copy.name, expect.any(String), source);
        expect(vi.mocked(labFilesService.copy).mock.calls[0]).toEqual(vi.mocked(labFilesService.copy).mock.calls[1]);
    });

    it('lets instructors download another site\'s versions while reserving edits for the managing site', async () => {
        const current = {...version, id: 'v2', number: 2};
        const otherSiteFile: LabFile = {...piImage, can_edit: false, owner_project: 'agoge-other', current_version: current};
        vi.mocked(labFilesService.list).mockResolvedValue([otherSiteFile]);
        vi.mocked(labFilesService.versions).mockResolvedValue([version, current]);
        render(<LabFiles active userId="instructor" />);

        expect(await screen.findByText('Managed by agoge-other')).toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Check out Flight controller'})).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', {name: 'Version history for Flight controller'}));
        const dialog = screen.getByRole('dialog');
        fireEvent.click(await within(dialog).findByRole('button', {name: 'Download version 1'}));
        expect(within(dialog).queryByRole('button', {name: 'Make version 1 current'})).not.toBeInTheDocument();
        await waitFor(() => expect(labFilesService.download).toHaveBeenCalledWith(piImage.id, version.id, 'site'));
    });

    it('can make an older published version current', async () => {
        const laterVersion = {...version, id: 'v2', number: 2, change_note: 'Updated software'};
        vi.mocked(labFilesService.list).mockResolvedValue([{...piImage, current_version: laterVersion}]);
        vi.mocked(labFilesService.versions).mockResolvedValue([version, laterVersion]);
        vi.mocked(labFilesService.restore).mockResolvedValue(piImage);
        render(<LabFiles active userId="instructor" />);

        fireEvent.click(await screen.findByRole('button', {name: 'Version history for Flight controller'}));
        const dialog = screen.getByRole('dialog');
        fireEvent.click(await within(dialog).findByRole('button', {name: 'Make version 1 current'}));
        fireEvent.click(within(dialog).getByRole('button', {name: 'Restore version 1'}));

        expect(await screen.findByText('Version 1 of Flight controller is now current for all connected sites.')).toBeInTheDocument();
        expect(labFilesService.restore).toHaveBeenCalledWith(piImage.id, version.id);
    });
});
