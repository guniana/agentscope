import { useEffect, useState } from 'react';
import { apiClient } from '../api/client';
import type { AuditEntry } from '../types';
import { useTranslation } from '../i18n/useI18n';

export default function AuditPage() {
	const { t } = useTranslation();
	const [entries, setEntries] = useState<AuditEntry[]>([]);
	const [error, setError] = useState('');
	const [loading, setLoading] = useState(true);
	const [eventType, setEventType] = useState('');
	const [sessionId, setSessionId] = useState('');

	const load = () => {
		setLoading(true);
		apiClient
			.queryAudit({
				event_type: eventType || undefined,
				session_id: sessionId || undefined,
				limit: 200,
			})
			.then((data) => setEntries(data.entries as AuditEntry[]))
			.catch((err) => setError(err.message))
			.finally(() => setLoading(false));
	};

	useEffect(() => {
		load();
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, []);

	if (error) {
		return <div className="text-destructive">{t('common.error', { message: error })}</div>;
	}

	return (
		<div>
			<h1 className="mb-4 text-2xl font-bold">{t('audit.title')}</h1>
			<div className="mb-4 flex items-center gap-2">
				<input
					type="text"
					value={sessionId}
					onChange={(e) => setSessionId(e.target.value)}
					placeholder={t('audit.filterBySession')}
					className="rounded-md border border-input bg-background px-3 py-1.5 text-sm"
				/>
				<input
					type="text"
					value={eventType}
					onChange={(e) => setEventType(e.target.value)}
					placeholder={t('audit.filterByEventType')}
					className="rounded-md border border-input bg-background px-3 py-1.5 text-sm"
				/>
				<button
					onClick={load}
					className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-accent"
				>
					{t('common.search')}
				</button>
			</div>
			{loading ? (
				<div className="text-muted-foreground">{t('common.loading')}</div>
			) : entries.length === 0 ? (
				<div className="text-muted-foreground">{t('audit.noEntries')}</div>
			) : (
				<div className="space-y-2">
					{entries.map((entry, i) => (
						<div
							key={i}
							className="rounded-md border border-border bg-card p-3 text-xs"
						>
							<div className="flex items-center gap-2">
								{entry.event_type && (
									<span className="rounded-full bg-primary/10 px-2 py-0.5 text-primary">
										{entry.event_type}
									</span>
								)}
								{entry.session_id && (
									<span className="font-mono text-muted-foreground">
										{entry.session_id}
									</span>
								)}
								{entry.timestamp && (
									<span className="text-muted-foreground">
										{entry.timestamp}
									</span>
								)}
							</div>
							<pre className="mt-2 overflow-x-auto text-xs text-muted-foreground">
								{JSON.stringify(entry, null, 2)}
							</pre>
						</div>
					))}
				</div>
			)}
		</div>
	);
}
