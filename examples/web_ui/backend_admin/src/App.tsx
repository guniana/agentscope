import { Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider, useAuth } from './contexts/AuthContext';
import AdminLayout from './components/AdminLayout';
import LoginPage from './pages/LoginPage';
import DashboardPage from './pages/DashboardPage';
import RuntimesPage from './pages/RuntimesPage';
import TasksPage from './pages/TasksPage';
import WorkspacesPage from './pages/WorkspacesPage';
import AuditPage from './pages/AuditPage';
import PoliciesPage from './pages/PoliciesPage';
import AccountsPage from './pages/AccountsPage';
import UsersPage from './pages/UsersPage';
import { useTranslation } from './i18n/useI18n';

function ProtectedRoutes() {
	const { account, loading } = useAuth();
	const { t } = useTranslation();

	if (loading) {
		return (
			<div className="flex h-screen items-center justify-center">
				<div className="text-muted-foreground">{t('common.loading')}</div>
			</div>
		);
	}

	if (!account) {
		return <Navigate to="/login" replace />;
	}

	return (
		<Routes>
			<Route element={<AdminLayout />}>
				<Route path="/" element={<DashboardPage />} />
				<Route path="/runtimes" element={<RuntimesPage />} />
				<Route path="/tasks" element={<TasksPage />} />
				<Route path="/workspaces" element={<WorkspacesPage />} />
				<Route path="/audit" element={<AuditPage />} />
				<Route path="/policies" element={<PoliciesPage />} />
				<Route path="/accounts" element={<AccountsPage />} />
				<Route path="/users" element={<UsersPage />} />
			</Route>
		</Routes>
	);
}

export default function App() {
	return (
		<AuthProvider>
			<Routes>
				<Route path="/login" element={<LoginPage />} />
				<Route path="/*" element={<ProtectedRoutes />} />
			</Routes>
		</AuthProvider>
	);
}
