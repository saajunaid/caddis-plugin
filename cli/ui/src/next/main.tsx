import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { captureTab } from '../api';
import { HubProvider } from './hub';
import { startEffects } from './prefs';
import { Shell } from './Shell';
import { NoData } from './states';
import './style.css';

captureTab();
startEffects();

const root = document.getElementById('root');
if (root) {
  createRoot(root).render(
    <StrictMode>
      <HubProvider fallback={(r) => <NoData {...r} />}>
        <Shell />
      </HubProvider>
    </StrictMode>,
  );
}
