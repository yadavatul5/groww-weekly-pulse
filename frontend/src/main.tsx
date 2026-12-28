import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router';
import { Layout } from './components/Layout';
import './index.css';
import { History } from './pages/History';
import { Pipeline } from './pages/Pipeline';
import { Settings } from './pages/Settings';
import { Themes } from './pages/Themes';
import { WeeklyPulse } from './pages/WeeklyPulse';
import { PulseProvider } from './state';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <PulseProvider>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<WeeklyPulse />} />
            <Route path="themes" element={<Themes />} />
            <Route path="history" element={<History />} />
            <Route path="pipeline" element={<Pipeline />} />
            <Route path="settings" element={<Settings />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </PulseProvider>
    </BrowserRouter>
  </StrictMode>,
);
