import { useEffect, useState } from 'react';
import { apiClient } from '../api/client';
import type { RuntimeInfo } from '../types';
import { useTranslation } from '../i18n/useI18n';

export default function RuntimesPage() {
	const { t } = useTranslation();
	const [runtimes, setRuntimes] = useState<RuntimeInfo[]>([]);
	const [error, setError] = useState('');
	const [loading, setLoading] = useState(true);

	const load = () => {
		setLoading(true);
		apiClient
			.listRuntimes()
			.then((data) => setRuntimes(data.runtimes as RuntimeInfo[]))
			.catch((err) => setError(err.message))
			.finally(() => setLoading(false));
	};

	useEffect(() => {
		load();
	}, []);

	const handleRecycle = async (id: string) => {
		if (!confirm(t('runtimes.recycleConfirm', { id }))) return;
		try {
			await apiClient.recycleRuntime(id);
			load();
		} catch (err) {
			setError(err instanceof Error ? err.message : t('common.failed'));
		}
	};

	if (error) {
		return <div className="text-destructive">{t('common.error', { message: error })}</div>;
	}

	return (
		<div>
			<div className="mb-4 flex items-center justify-between">
				<h1 className="text-2xl font-bold">{t('runtimes.title')}</h1>
				<button
					onClick={load}
					className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-accent"
				>
					{t('common.refresh')}
				</button>
			</div>
			{loading ? (
				<div className="text-muted-foreground">{t('common.loading')}</div>
			) : runtimes.length === 0 ? (
				<div className="text-muted-foreground">{t('runtimes.noRuntimes')}</div>
			) : (
				<div className="overflow-x-auto rounded-lg border border-border">
					<table className="w-full text-sm">
						<thead className="border-b border-border bg-muted/50">
							<tr>
								<th className="px-4 py-2 text-left">{t('runtimes.id')}</th>
								<th className="px-4 py-2 text-left">{t('runtimes.state')}</th>
								<th className="px-4 py-2 text-left">{t('runtimes.portOffset')}</th>
								<th className="px-4 py-2 text-left">{t('runtimes.session')}</th>
								<th className="px-4 py-2 text-left">{t('runtimes.workspace')}</th>
								<th className="px-4 py-2 text-left">{t('runtimes.lastActivity')}</th>
								<th className="px-4 py-2 text-left">{t('common.actions')}</th>
							</tr>
						</thead>
						<tbody>
							{runtimes.map((rt) => (
								<tr key={rt.id} className="border-b border-border">
									<td className="px-4 py-2 font-mono text-xs">{rt.id}</td>
									<td className="px-4 py-2">
										<span className="inline-flex rounded-full bg-primary/10 px-2 py-0.5 text-xs text-primary">
											{rt.state}
										</span>
									</td>
									<td className="px-4 py-2">{rt.port_offset}</td>
									<td className="px-4 py-2 font-mono text-xs">
										{rt.session_id || '-'}
									</td>
									<td className="px-4 py-2 text-xs">{rt.workspace_path || '-'}</td>
									<td className="px-4 py-2 text-xs">{rt.last_activity || '-'}</td>
									<td className="px-4 py-2">
										<button
											onClick={() => handleRecycle(rt.id)}
											className="rounded-md border border-destructive px-2 py-1 text-xs text-destructive hover:bg-destructive hover:text-destructive-foreground"
										>
											{t('runtimes.recycle')}
										</button>
									</td>
								</tr>
							))}
						</tbody>
					</table>
				</div>
			)}
		</div>
	);
}
