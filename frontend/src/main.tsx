import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import { BRAND } from './brand';
import './styles/tokens.css';
import './styles/app.css';
import './styles/intel-sandbox.css';
import './styles/aps-gantt.css';
import './styles/modals.css';
import './styles/termtip.css';
import './styles/ui-baseline-v5a.css';
import './styles/ui-interaction-v5b.css';
import './styles/v2.css';
import './styles/v2-unified.css';
import './styles/v2-pages.css';

document.title = `${BRAND.name} · ${BRAND.tagline}`;

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
