// @vitest-environment jsdom
import {cleanup, render, screen} from '@testing-library/react';
import {MemoryRouter, Route, Routes, useHref, useLocation, useNavigationType} from 'react-router-dom';
import {afterEach, expect, it} from 'vitest';
import LegacyCatalogRedirect from './LegacyCatalogRedirect';
import {URL_TEACHER_CATALOG, URL_TEACHER_CATALOG_EDIT, URL_TEACHER_LEGACY_SPECIFICATIONS} from './urls';

afterEach(cleanup);

function CatalogDestination() {
    const url = useHref(useLocation());
    const action = useNavigationType();
    return <output>{`${action} ${url}`}</output>;
}

it.each([
    ['/ualr/teacher/specifications', '/ualr/teacher/catalog'],
    ['/ualr/teacher/specifications/edit', '/ualr/teacher/catalog/edit'],
    ['/ualr/teacher/specifications/edit/abcdeabcde?view=details#servers', '/ualr/teacher/catalog/edit/abcdeabcde?view=details#servers'],
])('redirects %s to the catalog', async (entry, destination) => {
    render(
        <MemoryRouter basename="/ualr" initialEntries={[entry]}>
            <Routes>
                <Route path={`${URL_TEACHER_LEGACY_SPECIFICATIONS}/*`} element={<LegacyCatalogRedirect />} />
                <Route path={URL_TEACHER_CATALOG} element={<CatalogDestination />} />
                <Route path={URL_TEACHER_CATALOG_EDIT} element={<CatalogDestination />} />
                <Route path={`${URL_TEACHER_CATALOG_EDIT}/:edit_id`} element={<CatalogDestination />} />
            </Routes>
        </MemoryRouter>
    );

    expect(await screen.findByText(`REPLACE ${destination}`)).toBeTruthy();
});
