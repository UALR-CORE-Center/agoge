// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import React from 'react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {imageService} from '../../../services/Server/image.service';
import {nestedService} from '../../../services/Server/nested.service';
import {ImageStates, ServerStates} from '../../../types/AgogeStates';
import {PubSub} from '../../../types/PubSub';
import ImageListTable from './ImageListTable';

vi.mock('react-router-dom', () => ({useNavigate: () => vi.fn()}));
vi.mock('mui-modal-provider', () => ({useModal: () => ({showModal: vi.fn()})}));
vi.mock('../../../context/AuthContext', () => ({
    useAuthContext: () => ({agogeUser: {user: {permissions: {admin: true}}}}),
}));
vi.mock('../../../hooks/usePolling', () => ({
    // Run the callback once, like the first poll tick.
    usePolling: (callback: () => void, {enabled = true} = {}) => {
        const ref = React.useRef(callback);
        ref.current = callback;
        React.useEffect(() => {
            if (enabled) ref.current();
        }, [enabled]);
    },
}));
vi.mock('../../../services/Server/image.service', () => ({
    imageService: {list: vi.fn(), post_action: vi.fn(), delete_image: vi.fn(), copy: vi.fn()},
}));
vi.mock('../../../services/Server/nested.service', () => ({
    nestedService: {get_build_status: vi.fn()},
}));
// Render cells directly because jsdom has no layout for the grid's virtualization.
vi.mock('../../Common/DataGrid/StyledDataGrid', () => ({
    default: ({data, columns}: {data: any[]; columns: any[]}) => (
        <div>{data.map(row => <section aria-label={row.name} key={row.name}>
            {columns.map(column => <div key={column.field}>{column.renderCell({row})}</div>)}
        </section>)}</div>
    ),
}));
vi.mock('../../Buttons/ConnectButton/ServerConnectButton', () => ({ServerConnectButton: () => <button>Connect</button>}));
vi.mock('../../Common/Dialogs/SnapshotDialog/SnapshotDialog', () => ({default: () => null}));
vi.mock('./ImageDetailsDialog/ImageDetailsDialog', () => ({ImageDetailsDialog: () => null}));

const image = (patch: object = {}) => ({
    name: 'kali-template',
    state: ServerStates.START,
    status: ImageStates.CHECKED_IN,
    is_shared: false,
    can_edit_shared: false,
    image_exists: true,
    ...patch,
});

const runningImage = image({
    state: ServerStates.RUNNING,
    status: ImageStates.CHECKED_OUT,
    dns_record: 'working-server.example.com',
    human_interaction: [{protocol: 'ssh'}],
});

describe('Server image workflow', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        vi.mocked(imageService.post_action).mockResolvedValue(undefined as never);
    });
    afterEach(cleanup);

    it('tracks a checkout until the image list says the working server is ready', async () => {
        let acceptCheckout!: () => void;
        const checkout = new Promise<void>(resolve => {acceptCheckout = resolve;});
        vi.mocked(imageService.post_action).mockReturnValue(checkout as never);
        vi.mocked(imageService.list).mockResolvedValueOnce([image()] as never).mockResolvedValue([runningImage] as never);
        render(<ImageListTable />);

        fireEvent.click(await screen.findByRole('button', {name: 'Check out'}));
        expect(screen.getByRole('progressbar', {name: 'Checkout requested for kali-template'})).toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Connect'})).not.toBeInTheDocument();
        expect(imageService.post_action).toHaveBeenCalledWith(
            [expect.objectContaining({name: 'kali-template'})], String(PubSub.Actions.CHECK_OUT), false,
        );

        acceptCheckout();
        expect(await screen.findByRole('button', {name: 'Connect'})).toBeEnabled();
        expect(screen.getByRole('button', {name: 'Check in'})).toBeEnabled();
        expect(screen.getByText('Ready to connect')).toBeInTheDocument();
    });

    it('shows the check-in stage after the request is accepted', async () => {
        vi.mocked(imageService.list).mockResolvedValueOnce([runningImage] as never).mockResolvedValue([image({
            status: ImageStates.CHECKED_OUT,
            state: ServerStates.STOPPED,
            image_operation: {action: 'check_in', phase: 'snapshotting', updated_at: new Date().toISOString()},
        })] as never);
        render(<ImageListTable />);
        fireEvent.click(await screen.findByRole('button', {name: 'Check in'}));
        fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: 'Check in'}));

        expect(await screen.findByRole('progressbar', {name: 'Taking a disk snapshot for kali-template'})).toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Check in'})).not.toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Connect'})).not.toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Start server'})).not.toBeInTheDocument();
    });

    it.each(['stopping', 'snapshotting', 'replacing_image'])('offers Check in after %s stalls', async phase => {
        const updatedAt = new Date(Date.now() - 10 * 60_000).toISOString();
        vi.mocked(imageService.list).mockResolvedValue([image({
            state: ServerStates.STOPPING, status: ImageStates.CHECKED_OUT,
            image_operation: {action: 'check_in', phase, updated_at: updatedAt},
        })] as never);
        render(<ImageListTable />);

        const checkIn = await screen.findByRole('button', {name: 'Check in'});
        expect(screen.queryByRole('button', {name: 'Recheck check-in'})).not.toBeInTheDocument();
        expect(screen.queryByRole('button', {name: /More actions/})).not.toBeInTheDocument();
        fireEvent.click(checkIn);
        expect(imageService.post_action).not.toHaveBeenCalled();
        fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', {name: 'Check in'}));
        expect(imageService.post_action).toHaveBeenCalledWith(
            [expect.objectContaining({name: 'kali-template'})], String(PubSub.Actions.CHECK_IN), false,
        );
    });

    it.each([
        ['waiting_for_image', 0],
        ['imaging', 11],
        ['verifying', 11],
        ['failed', 0],
    ] as const)('rechecks a %s check-in and follows it through completion', async (phase, ageMinutes) => {
        const operation = {action: 'check_in', phase, updated_at: new Date(Date.now() - ageMinutes * 60_000).toISOString()};
        vi.mocked(imageService.list).mockResolvedValueOnce([image({
            state: ServerStates.STOPPED, status: ImageStates.CHECKED_OUT, image_operation: operation, can_recheck_image: true,
        })] as never).mockResolvedValue([image()] as never);
        render(<ImageListTable />);

        const recheck = await screen.findByRole('button', {name: 'Recheck check-in'});
        if (phase !== 'failed') {
            expect(screen.queryByRole('button', {name: 'Start server'})).not.toBeInTheDocument();
            expect(screen.queryByRole('button', {name: 'Check in'})).not.toBeInTheDocument();
            expect(screen.queryByRole('button', {name: /More actions/})).not.toBeInTheDocument();
        }
        fireEvent.click(recheck);
        expect(imageService.post_action).toHaveBeenCalledWith(
            [expect.objectContaining({name: 'kali-template'})], String(PubSub.Actions.RECHECK_CHECK_IN), false,
        );
        expect(await screen.findByText('Checked in')).toBeInTheDocument();
    });

    it('requires confirmation before an administrator rechecks a shared image', async () => {
        vi.mocked(imageService.list).mockResolvedValue([image({
            state: ServerStates.STOPPED, status: ImageStates.CHECKED_OUT, is_shared: true, can_edit_shared: true,
            can_recheck_image: true, image_operation: {action: 'check_in', phase: 'waiting_for_image', updated_at: new Date().toISOString()},
        })] as never);
        render(<ImageListTable />);
        fireEvent.click(await screen.findByRole('button', {name: 'Recheck check-in'}));
        const dialog = await screen.findByRole('dialog', {name: 'Recheck shared image?'});
        const confirm = within(dialog).getByRole('button', {name: 'Recheck shared image'});
        expect(confirm).toBeDisabled();
        expect(imageService.post_action).not.toHaveBeenCalled();
        fireEvent.click(within(dialog).getByRole('checkbox'));
        fireEvent.click(confirm);
        expect(imageService.post_action).toHaveBeenCalledWith(
            [expect.objectContaining({name: 'kali-template'})], String(PubSub.Actions.RECHECK_CHECK_IN), true,
        );
    });

    it('copies a shared image and checks out only the local copy', async () => {
        const shared = image({is_shared: true, can_edit_shared: true});
        const local = image({name: 'kali-template-local'});
        vi.mocked(imageService.list).mockResolvedValueOnce([shared] as never).mockResolvedValue([shared, local] as never);
        vi.mocked(imageService.copy).mockResolvedValue(local as never);
        render(<ImageListTable />);

        expect(await screen.findByText('Shared across sites')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', {name: 'Copy and check out'}));
        const copyDialog = screen.getByRole('dialog');
        expect(within(copyDialog).queryByRole('button', {name: 'Check out shared image'})).not.toBeInTheDocument();
        fireEvent.click(within(copyDialog).getByRole('button', {name: 'Copy for this site and check out'}));

        await waitFor(() => expect(imageService.post_action).toHaveBeenCalledTimes(1));
        expect(imageService.copy).toHaveBeenCalledWith('kali-template', 'kali-template-local');
        expect(imageService.post_action).toHaveBeenCalledWith(
            [expect.objectContaining({name: 'kali-template-local', is_shared: false})], String(PubSub.Actions.CHECK_OUT), false,
        );
    });

    it('copies the saved version of a checked-out local image and checks out the new name', async () => {
        const copy = image({name: 'kali-sandbox'});
        vi.mocked(imageService.list).mockResolvedValueOnce([runningImage] as never)
            .mockResolvedValue([runningImage, copy] as never);
        vi.mocked(imageService.copy).mockResolvedValue(copy as never);
        render(<ImageListTable />);

        fireEvent.click(await screen.findByRole('button', {name: 'More actions for kali-template'}));
        fireEvent.click(await screen.findByRole('menuitem', {name: 'Copy and check out'}));
        const copyDialog = await screen.findByRole('dialog', {name: 'Copy kali-template'});
        expect(within(copyDialog).getByText(/copies the last checked-in image/)).toBeInTheDocument();
        fireEvent.change(within(copyDialog).getByRole('textbox', {name: 'Image name for this site'}), {
            target: {value: 'kali-sandbox'},
        });
        fireEvent.click(within(copyDialog).getByRole('button', {name: 'Copy and check out'}));

        await waitFor(() => expect(imageService.post_action).toHaveBeenCalledTimes(1));
        expect(imageService.copy).toHaveBeenCalledWith('kali-template', 'kali-sandbox');
        expect(imageService.post_action).toHaveBeenCalledWith(
            [expect.objectContaining({name: 'kali-sandbox', is_shared: false})], String(PubSub.Actions.CHECK_OUT), false,
        );
        const sourceRow = await screen.findByRole('region', {name: 'kali-template'});
        expect(within(sourceRow).getByRole('button', {name: 'Connect'})).toBeEnabled();
    });

    it('lets instructors connect to a running nested host while guests are building', async () => {
        const nestedBuild = {phase: 'building', message: 'A guest requires manual installation.'};
        vi.mocked(nestedService.get_build_status).mockResolvedValue(nestedBuild as never);
        vi.mocked(imageService.list).mockResolvedValue([{...runningImage, nested: {}, nested_build: nestedBuild}] as never);
        render(<ImageListTable />);
        expect(await screen.findByRole('button', {name: 'Connect'})).toBeEnabled();
        expect(screen.getByRole('button', {name: 'Check in'})).toBeDisabled();
        expect(screen.getByText('Building guests')).toBeInTheDocument();
    });

    it.each(['check_in', 'discard'])('retries cleanup after a checked-in image reports a failed %s', async (action) => {
        vi.mocked(imageService.list).mockResolvedValue([image({
            image_operation: {action, phase: 'failed', updated_at: '2026-12-02T15:00:00Z'},
        })] as never);
        render(<ImageListTable />);

        expect(await screen.findByRole('button', {name: 'Retry cleanup'})).toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Check out'})).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', {name: 'Retry cleanup'}));

        await waitFor(() => expect(imageService.post_action).toHaveBeenCalledWith(
            [expect.objectContaining({name: 'kali-template'})], String(PubSub.Actions.CANCEL), false,
        ));
        expect(imageService.delete_image).not.toHaveBeenCalled();
    });

    it.each([false, true])('discards changes without deleting an image when image_exists is %s', async (imageExists) => {
        vi.mocked(imageService.list).mockResolvedValue([image({
            state: ServerStates.STOPPED,
            status: ImageStates.CHECKED_OUT,
            image_exists: imageExists,
        })] as never);
        render(<ImageListTable />);

        fireEvent.click(await screen.findByRole('button', {name: 'More actions for kali-template'}));
        const menu = await screen.findByRole('menu', {name: 'Actions for kali-template'});
        if (imageExists) expect(within(menu).getByRole('menuitem', {name: 'Copy and check out'})).toBeEnabled();
        else expect(within(menu).queryByRole('menuitem', {name: 'Copy and check out'})).not.toBeInTheDocument();
        fireEvent.click(await screen.findByRole('menuitem', {name: 'Discard changes'}));
        fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', {name: 'Discard changes'}));

        await waitFor(() => expect(imageService.post_action).toHaveBeenCalledTimes(1));
        expect(imageService.post_action).toHaveBeenCalledWith(
            [expect.objectContaining({name: 'kali-template', image_exists: imageExists})], String(PubSub.Actions.CANCEL), false,
        );
        expect(imageService.delete_image).not.toHaveBeenCalled();
    });
});
