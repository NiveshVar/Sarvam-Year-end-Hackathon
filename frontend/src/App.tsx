import React from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { getToken, getWorkerToken } from './api/client';
import { SupervisorLayout } from './components/Layout';
import { I18nProvider, useI18n } from './i18n/I18nProvider';
import { AbsenceDetailPage } from './pages/supervisor/AbsenceDetail';
import { HistoryPage } from './pages/supervisor/History';
import { PinLoginPage } from './pages/supervisor/PinLogin';
import { RosterPage } from './pages/supervisor/Roster';
import { SetupPage } from './pages/supervisor/Setup';
import { TodayPage } from './pages/supervisor/Today';
import { WorkersPage } from './pages/supervisor/Workers';
import { CoverRequestPage } from './pages/worker/CoverRequest';
import { MyShiftPage } from './pages/worker/MyShift';
import { WorkerHomePage } from './pages/worker/WorkerHome';

const RequireAuth: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  if (!getToken()) {
    return <Navigate to="/login" replace />;
  }
  return <SupervisorLayout>{children}</SupervisorLayout>;
};

const RequireWorkerAuth: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  if (!getWorkerToken()) {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
};

const AppRoutes: React.FC = () => {
  const { ready, error, reload } = useI18n();
  if (error) {
    return (
      <div className="min-h-screen bg-bg flex items-center justify-center p-4">
        <div className="card border-danger space-y-3 max-w-sm w-full">
          <p className="text-sm text-danger">{error}</p>
          <button type="button" onClick={reload} className="btn-secondary w-full">
            Retry
          </button>
        </div>
      </div>
    );
  }
  if (!ready) {
    return (
      <div className="min-h-screen bg-bg flex items-center justify-center p-4">
        <div className="card text-sm">Loading...</div>
      </div>
    );
  }

  return (
    <Routes>
      <Route path="/login" element={<PinLoginPage />} />
      <Route
        path="/worker"
        element={
          <RequireWorkerAuth>
            <WorkerHomePage />
          </RequireWorkerAuth>
        }
      />
      <Route path="/w/shift/:token" element={<MyShiftPage />} />
      <Route path="/w/cover/:token" element={<CoverRequestPage />} />
      <Route path="/w/result/:token" element={<CoverRequestPage />} />
      <Route
        path="/supervisor"
        element={
          <RequireAuth>
            <TodayPage />
          </RequireAuth>
        }
      />
      <Route
        path="/supervisor/workers"
        element={
          <RequireAuth>
            <WorkersPage />
          </RequireAuth>
        }
      />
      <Route
        path="/supervisor/roster"
        element={
          <RequireAuth>
            <RosterPage />
          </RequireAuth>
        }
      />
      <Route
        path="/supervisor/setup"
        element={
          <RequireAuth>
            <SetupPage />
          </RequireAuth>
        }
      />
      <Route
        path="/supervisor/history"
        element={
          <RequireAuth>
            <HistoryPage />
          </RequireAuth>
        }
      />
      <Route
        path="/supervisor/absences/:id"
        element={
          <RequireAuth>
            <AbsenceDetailPage />
          </RequireAuth>
        }
      />
      <Route path="*" element={<Navigate to={getToken() ? '/supervisor' : '/login'} replace />} />
    </Routes>
  );
};

export default function App() {
  return (
    <I18nProvider>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </I18nProvider>
  );
}
