import { useEffect, useState } from 'react';
import { apiClient } from '../api/client';
import type { PolicyInfo } from '../types';
import { useTranslation } from '../i18n/useI18n';

export default function PoliciesPage() {
	const { t } = useTranslation();
	const [policy, setPolicy] = useState<PolicyInfo | null>(null);
	const [error, setError] = useState('');
	const [loading, setLoading] = useState(true);

	// Editable form state
	const [mode, setMode] = useState('');
	const [rateLimit, setRateLimit] = useState(0);
	const [blacklist, setBlacklist] = useState('');
	const [allowlist, setAllowlist] = useState('');
	const [saving, setSaving] = useState(false);

	const load = () => {
		setLoading(true);
		apiClient
			.getPolicies()
			.then((data) => {
				const p = data as PolicyInfo;
				setPolicy(p);
				setMode(p.mode);
				setRateLimit(p.rate_limit_per_min);
				setBlacklist(p.blacklist.join('\n'));
				setAllowlist(p.allowlist.join('\n'));
			})
			.catch((err) => setError(err.message))
			.finally(() => setLoading(false));
	};

	useEffect(() => {
		load();
	}, []);

	const handleSave = async () => {
		setSaving(true);
		setError('');
		try {
			await apiClient.updatePolicies({
				mode,
				rate_limit_per_min: rateLimit,
				blacklist: blacklist.split('\n').map((s) => s.trim()).filter(Boolean),
				allowlist: allowlist.split('\n').map((s) => s.trim()).filter(Boolean),
			});
			load();
		} catch (err) {
			setError(err instanceof Error ? err.message : t('common.failed'));
		} finally {
			setSaving(false);
		}
	};

	if (error && !policy) {
		return <div className="text-destructive">{t('common.error', { message: error })}</div>;
	}

	if (loading || !policy) {
		return <div className="text-muted-foreground">{t('common.loading')}</div>;
	}

	return (
		<div>
			<h1 className="mb-6 text-2xl font-bold">{t('policies.title')}</h1>
			<div className="max-w-2xl space-y-4">
				{error && (
					<div className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
						{error}
					</div>
				)}
				<div>
					<label className="mb-1 block text-sm font-medium">{t('policies.enforceMode')}</label>
					<select
						value={mode}
						onChange={(e) => setMode(e.target.value)}
						className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
					>
						<option value="audit">{t('policies.auditMode')}</option>
						<option value="enforce">{t('policies.enforceModeOption')}</option>
						<option value="ask">{t('policies.askMode')}</option>
					</select>
				</div>
				<div>
					<label className="mb-1 block text-sm font-medium">
						{t('policies.rateLimit')}
					</label>
					<input
						type="number"
						value={rateLimit}
						onChange={(e) => setRateLimit(Number(e.target.value))}
						min={0}
						className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
					/>
				</div>
				<div>
					<label className="mb-1 block text-sm font-medium">
						{t('policies.blacklist')}
					</label>
					<textarea
						value={blacklist}
						onChange={(e) => setBlacklist(e.target.value)}
						rows={5}
						className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm font-mono"
						placeholder={t('policies.blacklistPlaceholder')}
					/>
				</div>
				<div>
					<label className="mb-1 block text-sm font-medium">
						{t('policies.allowlist')}
					</label>
					<textarea
						value={allowlist}
						onChange={(e) => setAllowlist(e.target.value)}
						rows={5}
						className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm font-mono"
						placeholder={t('policies.allowlistPlaceholder')}
					/>
				</div>
				<button
					onClick={handleSave}
					disabled={saving}
					className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
				>
					{saving ? t('policies.saving') : t('policies.saveChanges')}
				</button>
			</div>
		</div>
	);
}
