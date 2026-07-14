import { useEffect, useState } from 'react';
import { apiClient } from '../api/client';
import type { WorkspaceInfo } from '../types';
import { useTranslation } from '../i18n/useI18n';

export default function WorkspacesPage() {
	const { t } = useTranslation();
	const [workspaces, setWorkspaces] = useState<WorkspaceInfo[]>([]);
	const [error, setError] = useState('');
	const [loading, setLoading] = useState(true);
	const [expanded, setExpanded] = useState<string | null>(null);

	const load = () => {
		setLoading(true);
		apiClient
			.listWorkspaces()
			.then((data) => setWorkspaces(data.workspaces as WorkspaceInfo[]))
			.catch((err) => setError(err.message))
			.finally(() => setLoading(false));
	};

	useEffect(() => {
		load();
	}, []);

	if (error) {
		return <div className="text-destructive">{t('common.error', { message: error })}</div>;
	}

	return (
		<div>
			<div className="mb-4 flex items-center justify-between">
				<h1 className="text-2xl font-bold">{t('workspaces.title')}</h1>
				<button
					onClick={load}
					className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-accent"
				>
					{t('common.refresh')}
				</button>
			</div>
			{loading ? (
				<div className="text-muted-foreground">{t('common.loading')}</div>
			) : workspaces.length === 0 ? (
				<div className="text-muted-foreground">{t('workspaces.noWorkspaces')}</div>
			) : (
				<div className="overflow-x-auto rounded-lg border border-border">
					<table className="w-full text-sm">
						<thead className="border-b border-border bg-muted/50">
							<tr>
								<th className="px-4 py-2 text-left">{t('workspaces.name', { defaultValue: 'Name' })}</th>
								<th className="px-4 py-2 text-left">{t('workspaces.type', { defaultValue: 'Type' })}</th>
								<th className="px-4 py-2 text-left">{t('workspaces.path', { defaultValue: 'Path' })}</th>
								<th className="px-4 py-2 text-right">{t('workspaces.files', { defaultValue: 'Files' })}</th>
								<th className="px-4 py-2 text-right">{t('workspaces.sizeMb', { defaultValue: 'Size (MB)' })}</th>
								<th className="px-4 py-2 text-left">{t('workspaces.lastModified', { defaultValue: 'Last Modified' })}</th>
							</tr>
						</thead>
						<tbody>
							{workspaces.map((ws) => (
								<>
									<tr
										key={ws.name}
										className="border-b border-border cursor-pointer hover:bg-accent/50"
										onClick={() => setExpanded(expanded === ws.name ? null : ws.name)}
									>
										<td className="px-4 py-2 font-medium">
											{ws.user_id ? `User: ${ws.user_id.slice(0, 8)}...` : ws.name}
										</td>
										<td className="px-4 py-2">
											<span className={`rounded px-2 py-0.5 text-xs ${
												ws.type === 'user'
													? 'bg-blue-100 text-blue-700 dark:bg-blue-900 dark:text-blue-300'
													: 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-400'
											}`}>
												{ws.type === 'user' ? 'User' : 'Session'}
											</span>
										</td>
										<td className="px-4 py-2 text-xs text-muted-foreground">{ws.path}</td>
										<td className="px-4 py-2 text-right">{ws.file_count}</td>
										<td className="px-4 py-2 text-right">{ws.total_size_mb}</td>
										<td className="px-4 py-2 text-xs">{ws.last_modified}</td>
									</tr>
									{expanded === ws.name && ws.files && ws.files.length > 0 && (
										<tr key={`${ws.name}-files`} className="border-b border-border bg-muted/20">
											<td colSpan={6} className="px-8 py-2">
												<div className="text-xs font-medium text-muted-foreground mb-1">
													Files ({ws.file_count}):
												</div>
												<ul className="text-xs space-y-0.5">
													{ws.files.map((f, i) => (
														<li key={i} className="font-mono">{f}</li>
													))}
													{ws.file_count > ws.files.length && (
														<li className="text-muted-foreground italic">
															... and {ws.file_count - ws.files.length} more
														</li>
													)}
												</ul>
											</td>
										</tr>
									)}
								</>
							))}
						</tbody>
					</table>
				</div>
			)}
		</div>
	);
}
