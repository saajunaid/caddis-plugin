import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { captureTab } from '../api';
import { HubProvider } from './hub';
import { startEffects } from './prefs';
import { seedPrefs } from './savedPrefs';
import { Shell } from './Shell';
import { Boundary, NoData } from './states';
import './style.css';

function render(): void {
  const root = document.getElementById('root');
  if (!root) return;
  createRoot(root).render(
    <StrictMode>
      <Boundary>
        <HubProvider fallback={(r) => <NoData {...r} />}>
          <Shell />
        </HubProvider>
      </Boundary>
    </StrictMode>,
  );
}

captureTab();
void seedPrefs(500).then(() => {
  startEffects();
  render();
});
