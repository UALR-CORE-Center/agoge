// @vitest-environment jsdom
// @vitest-environment-options {"url":"https://app.example.edu/ualr/digital-twins/join/"}
import {screen} from '@testing-library/react';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import type {Root} from 'react-dom/client';

const siteAppLoaded = vi.hoisted(() => vi.fn());
vi.mock('./App', () => {
    siteAppLoaded();
    return {default: () => 'Authenticated site app'};
});
vi.mock('firebase/auth', () => { throw new Error('Public headset bootstrap loaded Firebase Auth'); });

let root: Root | undefined;
beforeEach(async () => {
    vi.resetModules();
    siteAppLoaded.mockClear();
    document.body.innerHTML = '<div id="root"></div>';
    const {default: reactDOM} = await import('react-dom/client');
    const createRoot = reactDOM.createRoot;
    vi.spyOn(reactDOM, 'createRoot').mockImplementation((...args) => {
        root = createRoot(...args);
        return root;
    });
});
afterEach(() => {
    root?.unmount();
    vi.restoreAllMocks();
});

it('opens the tenant headset link on a cold load without importing the authenticated app', async () => {
    window.history.replaceState(null, '', '/ualr/digital-twins/join/');
    await import('./index');
    expect(await screen.findByRole('textbox', {name: 'Lab Connection ID'})).toBeTruthy();
    expect(siteAppLoaded).not.toHaveBeenCalled();
});

it('dispatches the tenant instructor URL to the regular app', async () => {
    window.history.replaceState(null, '', '/ualr/teacher/connected-labs');
    await import('./index');
    expect(await screen.findByText('Authenticated site app')).toBeTruthy();
    expect(siteAppLoaded).toHaveBeenCalledOnce();
});
