import { useEffect, useState } from 'react';
import { apiClient } from '../api/client';
import type { TaskInfo } from '../types';
import { useTranslation } from '../i18n/useI18n';

export default function TasksPage() {
	const { t } = useTranslation();
	const [tasks, setTasks] = useState<TaskInfo[]>([]);
	const [error, setError] = useState('');
	const [loading, setLoading] = useState(true);
	const [stateFilter, setStateFilter] = useState('');

	const load = () => {
		setLoading(true);
		apiClient
			.listTasks({ state: stateFilter || undefined, limit: 200 })
			.then((data) => setTasks(data.tasks as TaskInfo[]))
			.catch((err) => setError(err.message))
			.finally(() => setLoading(false));
	};

	useEffect(() => {
		load();
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [stateFilter]);

	const handleCancel = async (id: string) => {
		if (!confirm(t('tasks.cancelConfirm', { id }))) return;
		try {
			await apiClient.cancelTask(id);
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
				<h1 className="text-2xl font-bold">{t('tasks.title')}</h1>
				<div className="flex items-center gap-2">
					<select
						value={stateFilter}
						onChange={(e) => setStateFilter(e.target.value)}
						className="rounded-md border border-input bg-background px-3 py-1.5 text-sm"
					>
						<option value="">{t('tasks.allStates')}</option>
						<option value="pending">{t('tasks.pending')}</option>
						<option value="running">{t('tasks.running')}</option>
						<option value="completed">{t('tasks.completed')}</option>
						<option value="failed">{t('tasks.failed')}</option>
						<option value="cancelled">{t('tasks.cancelled')}</option>
					</select>
					<button
						onClick={load}
						className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-accent"
					>
						{t('common.refresh')}
					</button>
				</div>
			</div>
			{loading ? (
				<div className="text-muted-foreground">{t('common.loading')}</div>
			) : tasks.length === 0 ? (
				<div className="text-muted-foreground">{t('tasks.noTasks')}</div>
			) : (
				<div className="overflow-x-auto rounded-lg border border-border">
					<table className="w-full text-sm">
						<thead className="border-b border-border bg-muted/50">
							<tr>
								<th className="px-4 py-2 text-left">{t('tasks.taskId')}</th>
								<th className="px-4 py-2 text-left">{t('tasks.state')}</th>
								<th className="px-4 py-2 text-left">{t('tasks.session')}</th>
								<th className="px-4 py-2 text-left">{t('tasks.message')}</th>
								<th className="px-4 py-2 text-left">{t('common.actions')}</th>
							</tr>
						</thead>
						<tbody>
							{tasks.map((task) => (
								<tr key={task.task_id} className="border-b border-border">
									<td className="px-4 py-2 font-mono text-xs">{task.task_id}</td>
									<td className="px-4 py-2">
										<span className="inline-flex rounded-full bg-primary/10 px-2 py-0.5 text-xs text-primary">
											{task.state}
										</span>
									</td>
									<td className="px-4 py-2 font-mono text-xs">{task.session_id}</td>
									<td className="px-4 py-2 text-xs max-w-xs truncate">
										{task.user_text}
									</td>
									<td className="px-4 py-2">
										{(task.state === 'running' || task.state === 'pending') && (
											<button
												onClick={() => handleCancel(task.task_id)}
												className="rounded-md border border-destructive px-2 py-1 text-xs text-destructive hover:bg-destructive hover:text-destructive-foreground"
											>
												{t('tasks.cancel')}
											</button>
										)}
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
