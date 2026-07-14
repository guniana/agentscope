import { useEffect, useState } from 'react';
import { apiClient } from '../api/client';
import type { StatsResponse } from '../types';
import { useTranslation } from '../i18n/useI18n';

export default function DashboardPage() {
	const { t } = useTranslation();
	const [stats, setStats] = useState<StatsResponse | null>(null);
	const [error, setError] = useState('');

	useEffect(() => {
		apiClient
			.getStats()
			.then((data) => setStats(data as StatsResponse))
			.catch((err) => setError(err.message));
	}, []);

	if (error) {
		return <div className="text-destructive">{t('common.error', { message: error })}</div>;
	}

	if (!stats) {
		return <div className="text-muted-foreground">{t('common.loading')}</div>;
	}

	const cards = [
		{
			label: t('dashboard.runtimes'),
			value: stats.runtime.total,
			sub: t('dashboard.runningAndIdle', { running: stats.runtime.running, idle: stats.runtime.idle }),
		},
		{
			label: t('dashboard.tasks'),
			value: stats.tasks.total,
			sub: t('dashboard.tasksSub', { running: stats.tasks.running, completed: stats.tasks.completed, failed: stats.tasks.failed }),
		},
		{
			label: t('dashboard.workspaces'),
			value: stats.workspaces.count,
			sub: t('dashboard.directories'),
		},
		{
			label: t('dashboard.permissionMode'),
			value: stats.permission.mode,
			sub: t('dashboard.rateLimit', { limit: stats.permission.rate_limit_per_min }),
		},
	];

	return (
		<div>
			<h1 className="mb-6 text-2xl font-bold">{t('dashboard.title')}</h1>
			<div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
				{cards.map((card) => (
					<div
						key={card.label}
						className="rounded-lg border border-border bg-card p-5"
					>
						<div className="text-sm text-muted-foreground">
							{card.label}
						</div>
						<div className="mt-2 text-3xl font-bold">{card.value}</div>
						<div className="mt-1 text-xs text-muted-foreground">
							{card.sub}
						</div>
					</div>
				))}
			</div>
		</div>
	);
}
