import React, {lazy, Suspense} from 'react';
import ReactDOM from 'react-dom/client';
import {URL_DIGITAL_TWIN_JOIN} from './router/urls';
import {BASENAME} from './utilities/appContext';
import './styles/index.css';

// A headset opens a site URL directly. Keep Firebase initialization and the
// authenticated site bundle outside this public entry.
const joinPath = BASENAME.replace(/\/$/, '') + URL_DIGITAL_TWIN_JOIN;
const App = lazy(window.location.pathname.replace(/\/?$/, '/') === joinPath
    ? () => import('./components/Student/DigitalTwin/DigitalTwinJoin')
    : () => import('./App'));

const page = <Suspense fallback={<p role="status">Loading…</p>}><App /></Suspense>;
ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
    import.meta.env.VITE_ENV === 'production' ? page : <React.StrictMode>{page}</React.StrictMode>
);
