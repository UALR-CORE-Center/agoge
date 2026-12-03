// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import React, {type ComponentProps} from 'react';
import {MemoryRouter} from 'react-router-dom';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {URL_TEACHER_CONNECTED_LABS, URL_TEACHER_UNIT} from '../../../../router/urls';
import {SpecificationStates} from '../../../../types/AgogeStates';
import CatalogTable from './CatalogTable';

const mocks = vi.hoisted(() => ({
    admin: true,
    showModal: vi.fn(),
    list: vi.fn(),
    downloadSpecification: vi.fn(),
    getSpecificationFile: vi.fn(),
    del: vi.fn(),
    editor: vi.fn(),
    build: vi.fn(),
    wireguardBuild: vi.fn(),
    upload: vi.fn(),
    navigate: vi.fn(),
}));

vi.mock('mui-modal-provider', () => ({useModal: () => ({showModal: mocks.showModal})}));
vi.mock('react-router-dom', async importOriginal => ({
    ...await importOriginal<typeof import('react-router-dom')>(),
    useNavigate: () => mocks.navigate,
}));
vi.mock('../../../../context/AuthContext', () => ({
    useAuthContext: () => ({agogeUser: {user: {permissions: {admin: mocks.admin}}}}),
}));
vi.mock('../../../../services/Specification/specification.service', () => ({
    specificationService: {
        list: mocks.list,
        downloadSpecification: mocks.downloadSpecification,
        getSpecificationFile: mocks.getSpecificationFile,
        del: mocks.del,
    },
}));
vi.mock('../../../../services/Specification/specificationEdit.service', () => ({
    specificationEditService: {create: mocks.editor},
}));
vi.mock('../../../../services/Unit/unit.service', () => ({unitService: {create: mocks.build}}));
vi.mock('../../../../services/WireGuard/wireguard.service', () => ({
    wireguardService: {createLab: mocks.wireguardBuild},
}));
vi.mock('../NewEditor/Editor', () => ({
    SpecificationEditor: ({editId, onClose, onSaved}: {
        editId: string;
        onClose: () => void;
        onSaved: (published: {id: string}) => Promise<void>;
    }) => (
        <>
            <div>Editor {editId}</div>
            <button onClick={onClose}>Cancel edit</button>
            <button onClick={() => void onSaved({id: first.id})}>Save edit</button>
        </>
    ),
}));
vi.mock('./BuildWaitDialog', () => ({default: () => null}));
vi.mock('./FileUploadDialog', () => ({
    default: (props: ComponentProps<typeof import('./FileUploadDialog')['default']>) => {
        mocks.upload(props);
        return (
            <div role="dialog" aria-label="Upload lab specification">
                <button onClick={props.onClose}>Cancel upload</button>
            </div>
        );
    },
}));
vi.mock('./WorkoutModal', () => ({
    WorkoutModal: ({open, onSubmit, onClose, selectedRow}: ComponentProps<typeof import('./WorkoutModal')['WorkoutModal']>) => open ? (
        <div role="dialog" aria-label={selectedRow.summary.name}>
            <button onClick={onClose}>Cancel setup</button>
            <button onClick={() => onSubmit({
                build_file: selectedRow.id,
                expires: new Date(),
                build_count: 3,
                remote_peer_id: 'equipment-1',
                student_image: 'student-image',
            })}>Submit build</button>
        </div>
    ) : null,
}));

const second = {
    id: 'network-lab#built',
    build_type: 'unit',
    can_replace: false,
    summary: {name: 'Network lab', description: 'Second spec'},
};
const first = {
    id: 'another-network-lab#draft',
    build_type: 'unit',
    can_replace: true,
    summary: {name: 'Network lab', description: 'First spec'},
};

const catalogRow = async (index = 0) => (await screen.findAllByRole('button', {name: 'Build Network lab'}))[index].closest('tr')!;
const mount = () => render(<MemoryRouter><CatalogTable /></MemoryRouter>);

beforeEach(() => {
    vi.resetAllMocks();
    mocks.admin = true;
    mocks.list.mockResolvedValue([first, second]);
    mocks.editor.mockResolvedValue({build_id: 'edit-id'});
    mocks.build.mockResolvedValue({build_id: 'unit-id'});
    mocks.wireguardBuild.mockResolvedValue({build_id: 'wg-unit-id'});
});
afterEach(cleanup);

describe('Lab catalog', () => {
    it('builds the exact row without a checkbox and keeps the build ID for duplicate names', async () => {
        mount();
        const row = await catalogRow(1);
        expect(screen.queryByRole('checkbox')).toBeNull();
        expect(screen.queryByText('Discriminator')).toBeNull();
        expect(screen.queryByText('Description')).toBeNull();

        fireEvent.click(within(row).getByRole('button', {name: 'Network lab'}));
        const details = await screen.findByRole('dialog', {name: 'Network lab details'});
        expect(within(details).getByText('Second spec')).toBeTruthy();
        fireEvent.click(within(details).getByRole('button', {name: 'Close catalog details'}));
        await waitFor(() => expect(screen.queryByRole('dialog', {name: 'Network lab details'})).toBeNull());

        fireEvent.click(within(row).getByRole('button', {name: 'Build Network lab'}));
        fireEvent.click(within(screen.getByRole('dialog', {name: 'Network lab'})).getByText('Submit build'));
        expect(mocks.build).toHaveBeenCalledOnce();
        expect(mocks.build).toHaveBeenCalledWith(expect.objectContaining({build_file: second.id}));
        await waitFor(() => expect(mocks.navigate).toHaveBeenCalledWith(`${URL_TEACHER_UNIT}/unit-id`));
    });

    it('offers the built-in WireGuard lab through Build lab and sends it to the managed route', async () => {
        mount();
        await catalogRow();
        expect(screen.queryByRole('button', {name: 'Build WireGuard Lab'})).toBeNull();
        fireEvent.click(screen.getByRole('button', {name: 'Build lab'}));
        const picker = screen.getByRole('dialog', {name: 'Build lab'});
        fireEvent.click(within(picker).getByText('WireGuard Remote Lab'));
        const settings = await screen.findByRole('dialog', {name: 'WireGuard Remote Lab'});
        fireEvent.click(within(settings).getByText('Submit build'));
        expect(mocks.wireguardBuild).toHaveBeenCalledWith(expect.objectContaining({
            remote_peer_id: 'equipment-1',
            student_image: 'student-image',
            build_count: 3,
        }));
        expect(mocks.build).not.toHaveBeenCalled();
    });

    it('downloads the exact saved spec from details and lets an instructor validate a restricted row', async () => {
        mocks.admin = false;
        const file = new File(['{}'], 'lab.json', {type: 'application/json'});
        mocks.getSpecificationFile.mockResolvedValue(file);
        mount();
        const row = await catalogRow(1);

        expect(screen.queryByRole('button', {name: 'Download template'})).toBeNull();
        expect(within(row).queryByRole('button', {name: 'Download Network lab'})).toBeNull();
        fireEvent.click(within(row).getByRole('button', {name: 'Network lab'}));
        const details = await screen.findByRole('dialog', {name: 'Network lab details'});
        expect(within(details).queryByRole('button', {name: 'Edit'})).toBeNull();
        fireEvent.click(within(details).getByRole('button', {name: 'Download specification'}));
        expect(mocks.downloadSpecification).toHaveBeenCalledWith(second.id);
        fireEvent.click(await within(details).findByRole('button', {name: 'Close catalog details'}));

        expect(within(row).queryByRole('button', {name: 'Delete Network lab'})).toBeNull();
        fireEvent.click(within(row).getByRole('button', {name: 'Actions for Network lab'}));
        expect(screen.queryByRole('menuitem', {name: 'Replace from file'})).toBeNull();
        fireEvent.click(screen.getByRole('menuitem', {name: 'Validate specification'}));
        expect(mocks.getSpecificationFile).toHaveBeenCalledWith(second.id);
        await waitFor(() => expect(mocks.upload).toHaveBeenCalledWith(expect.objectContaining({
            initialFile: file,
            validateOnly: true,
        })));
    });

    it('switches from details to the same editor and retains Edit after cancelling a draft', async () => {
        mocks.list.mockResolvedValue([{...first, can_edit: true, can_replace: false}]);
        mount();
        const row = await catalogRow();
        fireEvent.click(within(row).getByRole('button', {name: 'Network lab'}));
        const details = await screen.findByRole('dialog', {name: 'Network lab details'});
        fireEvent.click(within(details).getByRole('button', {name: 'Edit'}));
        expect(mocks.editor).toHaveBeenCalledWith(SpecificationStates.EDIT, first.id);
        expect(await within(details).findByText('Editor edit-id')).toBeTruthy();
        expect(screen.getByRole('dialog', {name: 'Edit Network lab'})).toBe(details);
        expect(within(details).queryByRole('button', {name: 'Close catalog details'})).toBeNull();
        fireEvent.click(within(details).getByRole('button', {name: 'Cancel edit'}));

        expect(await within(details).findByText('First spec')).toBeTruthy();
        fireEvent.click(within(details).getByRole('button', {name: 'Close catalog details'}));
        expect(await screen.findByRole('button', {name: 'Edit Network lab'})).toBeTruthy();
    });

    it('reopens the saved details with the current title, description and actions', async () => {
        mocks.list.mockResolvedValueOnce([first]).mockResolvedValueOnce([{
            ...first, summary: {name: 'Renamed lab', description: 'Updated description'},
        }]);
        mount();
        const row = await catalogRow();
        fireEvent.click(within(row).getByRole('button', {name: 'Network lab'}));
        const details = await screen.findByRole('dialog', {name: 'Network lab details'});
        fireEvent.click(within(details).getByRole('button', {name: 'Edit'}));
        fireEvent.click(await within(details).findByRole('button', {name: 'Save edit'}));

        const saved = await screen.findByRole('dialog', {name: 'Renamed lab details'});
        expect(saved).toBe(details);
        expect(within(saved).getByText('Updated description')).toBeTruthy();
        expect(within(saved).getByRole('button', {name: 'Edit'})).toBeTruthy();
    });

    it.each([
        ['digital_twin', 'Digital Twin Only'],
        ['connected_cloud_digital_twin', 'Cloud-connected lab with digital twin'],
    ])('opens the embedded editor for the selected %s creation type', async (type, label) => {
        mount();
        await catalogRow();
        fireEvent.click(screen.getByRole('button', {name: 'Create specification'}));
        const chooser = screen.getByRole('dialog', {name: 'Create specification'});
        const typeField = within(chooser).getByRole('combobox', {name: /lab type/i});
        const next = within(chooser).getByRole('button', {name: 'Continue'});
        expect(within(typeField).getByRole('option', {name: 'Cloud-connected lab'})).toBeTruthy();
        expect(within(typeField).getByRole('option', {name: label})).toBeTruthy();
        expect(next).toHaveProperty('disabled', true);
        fireEvent.change(typeField, {target: {value: type}});
        expect(mocks.editor).not.toHaveBeenCalled();
        fireEvent.click(next);
        expect(mocks.editor).toHaveBeenCalledWith(SpecificationStates.CREATE, undefined, type);
        const editor = await screen.findByRole('dialog', {name: `Create specification: ${label}`});
        expect(await within(editor).findByText('Editor edit-id')).toBeTruthy();
    });

    it('opens file upload from the create dialog without creating a draft', async () => {
        mount();
        await catalogRow();
        fireEvent.click(screen.getByRole('button', {name: 'Create specification'}));
        const chooser = screen.getByRole('dialog', {name: 'Create specification'});
        fireEvent.click(within(chooser).getByRole('button', {name: 'Upload from file'}));
        expect(await screen.findByRole('dialog', {name: 'Upload lab specification'})).toBeTruthy();
        expect(mocks.editor).not.toHaveBeenCalled();
    });

    it('cancels replace from file without changing the row actions and confirms deletion by name', async () => {
        mount();
        const row = await catalogRow();
        fireEvent.click(within(row).getByRole('button', {name: 'Edit Network lab'}));
        fireEvent.click(screen.getByRole('menuitem', {name: 'Replace from file'}));
        const upload = await screen.findByRole('dialog', {name: 'Upload lab specification'});
        expect(mocks.upload).toHaveBeenCalledWith(expect.objectContaining({
            target: {id: first.id, name: first.summary.name},
        }));
        fireEvent.click(within(upload).getByRole('button', {name: 'Cancel upload'}));
        expect(await within(row).findByRole('button', {name: 'Edit Network lab'})).toBeTruthy();
        expect(mocks.editor).not.toHaveBeenCalled();

        fireEvent.click(within(row).getByRole('button', {name: 'Delete Network lab'}));
        fireEvent.change(screen.getByRole('textbox', {name: 'Confirmation'}), {target: {value: 'Network lab'}});
        fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: 'Delete'}));
        expect(mocks.del).toHaveBeenCalledWith(first.id);
        await waitFor(() => expect(screen.getAllByRole('button', {name: 'Build Network lab'})).toHaveLength(1));
    });

    it('launches digital-twin-only setup without creating a cloud Unit', async () => {
        mocks.list.mockResolvedValue([{
            ...first, build_type: 'digital_twin', lab_type: 'digital_twin', summary: {name: 'Factory twin'},
        }]);
        mount();
        fireEvent.click(await screen.findByRole('button', {name: 'Build Factory twin'}));
        expect(mocks.navigate).toHaveBeenCalledWith(URL_TEACHER_CONNECTED_LABS, {state: {digitalTwinName: 'Factory twin'}});
        expect(mocks.build).not.toHaveBeenCalled();
        expect(mocks.wireguardBuild).not.toHaveBeenCalled();
    });
});
