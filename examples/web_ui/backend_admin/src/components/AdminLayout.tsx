import { NavLink, Outlet } from 'react-router-dom';
import {
	Activity,
	FolderTree,
	LayoutDashboard,
	ListTodo,
	LogOut,
	ScrollText,
	Settings,
	ShieldCheck,
	Users,
	UserCog,
	Languages,
} from 'lucide-react';
import { useAuth } from '../contexts/AuthContext';
import { useTranslation } from '../i18n/useI18n';
import { cn } from '../lib/utils';

export default function AdminLayout() {
	const { account, logout } = useAuth();
	const { t, i18n } = useTranslation();

	const navItems = [
		{ to: '/', label: t('nav.dashboard'), icon: LayoutDashboard },
		{ to: '/runtimes', label: t('nav.runtimes'), icon: Activity },
		{ to: '/tasks', label: t('nav.tasks'), icon: ListTodo },
		{ to: '/workspaces', label: t('nav.workspaces'), icon: FolderTree },
		{ to: '/audit', label: t('nav.audit'), icon: ScrollText },
		{ to: '/policies', label: t('nav.policies'), icon: ShieldCheck },
		{ to: '/accounts', label: t('nav.accounts'), icon: Users },
		{ to: '/users', label: t('nav.users'), icon: UserCog },
	];

	const handleToggleLanguage = () => {
		const next = i18n.language.startsWith('zh') ? 'en' : 'zh';
		i18n.changeLanguage(next);
	};

	return (
		<div className="flex h-screen">
			{/* Sidebar */}
			<aside className="flex w-60 flex-col border-r border-border bg-card">
				<div className="flex h-14 items-center gap-2 border-b border-border px-4">
					<Settings className="h-5 w-5 text-primary" />
					<span className="text-sm font-semibold">AgentScope Admin</span>
				</div>
				<nav className="flex-1 space-y-1 p-2">
					{navItems.map((item) => (
						<NavLink
							key={item.to}
							to={item.to}
							end={item.to === '/'}
							className={({ isActive }) =>
								cn(
									'flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors',
									isActive
										? 'bg-primary text-primary-foreground'
										: 'text-muted-foreground hover:bg-accent hover:text-accent-foreground',
								)
							}
						>
							<item.icon className="h-4 w-4" />
							{item.label}
						</NavLink>
					))}
				</nav>
				<div className="border-t border-border p-3">
					<div className="mb-2 text-xs text-muted-foreground">
						{account?.display_name} ({account?.role})
					</div>
					<div className="mb-2 flex items-center gap-2">
						<button
							onClick={handleToggleLanguage}
							className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-accent hover:text-accent-foreground"
						>
							<Languages className="h-4 w-4" />
							{i18n.language.startsWith('zh') ? t('common.switchToEn') : t('common.switchToZh')}
						</button>
					</div>
					<button
						onClick={logout}
						className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-accent hover:text-accent-foreground"
					>
						<LogOut className="h-4 w-4" />
						{t('common.logout')}
					</button>
				</div>
			</aside>

			{/* Main content */}
			<main className="flex-1 overflow-auto bg-background p-6">
				<Outlet />
			</main>
		</div>
	);
}
