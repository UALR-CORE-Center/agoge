// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import React, {type ComponentProps} from 'react';
import {MemoryRouter} from 'react-router-dom';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {URL_TEACHER_SPECIFICATION_EDIT, URL_TEACHER_UNIT} from '../../../../router/urls';
import {SpecificationStates} from '../../../../types/AgogeStates';
import CatalogTable from './CatalogTable';

const mocks = vi.hoisted(() => ({
    admin: true,
    showModal: vi.fn(),
    list: vi.fn(),
    downloadSpecification: vi.fn(),
    downloadSpecificationTemplate: vi.fn(),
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
        downloadSpecificationTemplate: mocks.downloadSpecificationTemplate,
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
vi.mock('./CatalogDetailsDialog', () => ({default: () => null}));
vi.mock('./BuildWaitDialog', () => ({default: () => null}));
vi.mock('./FileUploadDialog', () => ({
    default: (props: unknown) => {
        mocks.upload(props);
        return <div role="dialog">Upload lab specification</div>;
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
        expect(mocks.showModal).toHaveBeenCalledWith(expect.anything(), {specification: second});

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

    it('downloads both templates and exact row specs and lets an instructor validate a restricted row', async () => {
        mocks.admin = false;
        const file = new File(['{}'], 'lab.json', {type: 'application/json'});
        mocks.getSpecificationFile.mockResolvedValue(file);
        mount();
        const row = await catalogRow(1);

        fireEvent.click(screen.getByRole('button', {name: 'Download template'}));
        await waitFor(() => expect(mocks.downloadSpecificationTemplate).toHaveBeenCalledOnce());
        await waitFor(() => expect(screen.queryByRole('button', {name: 'Download template'})?.hasAttribute('disabled')).toBe(false));

        fireEvent.click(within(row).getByRole('button', {name: 'Download Network lab'}));
        expect(mocks.downloadSpecification).toHaveBeenCalledWith(second.id);
        await waitFor(() => expect(within(row).getByRole('button', {name: 'Actions for Network lab'}).hasAttribute('disabled')).toBe(false));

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

    it('creates a visual edit for the chosen row and confirms admin deletion by name', async () => {
        mount();
        const row = await catalogRow();
        fireEvent.click(within(row).getByRole('button', {name: 'Edit Network lab'}));
        fireEvent.click(screen.getByRole('menuitem', {name: 'Edit in browser'}));
        expect(mocks.editor).toHaveBeenCalledWith(SpecificationStates.EDIT, first.id);
        await waitFor(() => expect(mocks.navigate).toHaveBeenCalledWith(`${URL_TEACHER_SPECIFICATION_EDIT}/edit-id`));
        fireEvent.click(within(row).getByRole('button', {name: 'Delete Network lab'}));
        fireEvent.change(screen.getByRole('textbox', {name: 'Confirmation'}), {target: {value: 'Network lab'}});
        fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: 'Delete'}));
        expect(mocks.del).toHaveBeenCalledWith(first.id);
        await waitFor(() => expect(screen.getAllByRole('button', {name: 'Build Network lab'})).toHaveLength(1));
    });
});
