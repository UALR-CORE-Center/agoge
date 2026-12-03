// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {labFilesService, type LabFile} from '../../../../services/LabFiles/lab-files.service';
import LabFiles from './LabFiles';

vi.mock('../../../../services/LabFiles/lab-files.service', () => ({
    labFilesService: {
        list: vi.fn(), create: vi.fn(), checkout: vi.fn(), cancelCheckout: vi.fn(),
        versions: vi.fn(), download: vi.fn(), restore: vi.fn(), copy: vi.fn(), uploadVersion: vi.fn(),
    },
}));

const version = {
    id: 'v1', number: 1, filename: 'flight-controller.img', size: 1024, crc32c: 'G5c+5Q==', change_note: '',
    created_at: '2026-12-01T16:00:00Z',
};
const checkout = {by: 'Alex', expires_at: '2027-01-01T16:00:00Z', mine: true};
const piImage: LabFile = {
    id: 'pi-image', name: 'Flight controller', description: 'Space lab', kind: 'raspberry_pi_image',
    board_model: 'Raspberry Pi 5', architecture: 'arm64', source: 'site', checkout: null, current_version: version,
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

    it('lets a second instructor download the published version during a checkout', async () => {
        vi.mocked(labFilesService.list).mockResolvedValue([{...piImage, checkout: {...checkout, mine: false}}]);
        render(<LabFiles active userId="instructor" />);

        expect(await screen.findByText('Checked out by Alex')).toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Check in Flight controller'})).not.toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Check out Flight controller'})).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', {name: 'Download Flight controller'}));

        await waitFor(() => expect(labFilesService.download).toHaveBeenCalledWith(piImage.id, version.id, 'site'));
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

        expect(await screen.findByText('Flight controller was published.')).toBeInTheDocument();
        expect(labFilesService.create).toHaveBeenCalledTimes(1);
        expect(labFilesService.create).toHaveBeenCalledWith({
            name: 'Flight controller', description: '', kind: 'raspberry_pi_image',
            board_model: 'Raspberry Pi 5', architecture: 'arm64',
        });
        expect(labFilesService.uploadVersion).toHaveBeenCalledTimes(2);
        expect(labFilesService.uploadVersion).toHaveBeenLastCalledWith(newFile.id, file, '', expect.any(Object));
    });

    it('uses one shared copy request after an interrupted response', async () => {
        const shared: LabFile = {...piImage, source: 'shared'};
        const copy: LabFile = {...piImage, id: 'site-copy', name: 'Flight controller (site copy)', checkout};
        vi.mocked(labFilesService.list).mockResolvedValue([shared]);
        vi.mocked(labFilesService.copy).mockRejectedValueOnce(new Error('Connection lost'))
            .mockResolvedValueOnce({status: 'ready', item: copy});
        const firstPage = render(<LabFiles active userId="instructor" />);

        const copyButton = await screen.findByRole('button', {name: 'Copy to this site'});
        fireEvent.click(copyButton);
        let dialog = screen.getByRole('dialog');
        fireEvent.click(within(dialog).getByRole('button', {name: 'Copy to this site'}));
        expect(await within(dialog).findByRole('alert')).toHaveTextContent('Connection lost');
        firstPage.unmount();
        render(<LabFiles active userId="instructor" />);
        fireEvent.click(await screen.findByRole('button', {name: 'Copy to this site'}));
        dialog = screen.getByRole('dialog');
        fireEvent.click(within(dialog).getByRole('button', {name: 'Copy to this site'}));

        expect(await screen.findByText('Flight controller (site copy) was copied to this site.')).toBeInTheDocument();
        expect(screen.getByRole('button', {name: `Check in ${copy.name}`})).toBeEnabled();
        expect(labFilesService.copy).toHaveBeenCalledTimes(2);
        expect(vi.mocked(labFilesService.copy).mock.calls[0]).toEqual(vi.mocked(labFilesService.copy).mock.calls[1]);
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

        expect(await screen.findByText('Version 1 is now current for Flight controller.')).toBeInTheDocument();
        expect(labFilesService.restore).toHaveBeenCalledWith(piImage.id, version.id);
    });
});
