import { useEffect, useState } from 'react';
import { apiClient } from '../api/client';
import type { AdminAccount } from '../types';
import { useAuth } from '../contexts/AuthContext';
import { useTranslation } from '../i18n/useI18n';

export default function AccountsPage() {
	const { t } = useTranslation();
	const { account: currentAccount } = useAuth();
	const [accounts, setAccounts] = useState<AdminAccount[]>([]);
	const [error, setError] = useState('');
	const [loading, setLoading] = useState(true);

	// Create form
	const [showCreate, setShowCreate] = useState(false);
	const [newUsername, setNewUsername] = useState('');
	const [newPassword, setNewPassword] = useState('');
	const [newRole, setNewRole] = useState('admin');
	const [newDisplayName, setNewDisplayName] = useState('');
	const [creating, setCreating] = useState(false);

	// Edit form
	const [editingId, setEditingId] = useState<string | null>(null);
	const [editPassword, setEditPassword] = useState('');
	const [editRole, setEditRole] = useState('');
	const [editDisplayName, setEditDisplayName] = useState('');
	const [saving, setSaving] = useState(false);

	const load = () => {
		setLoading(true);
		apiClient
			.listAccounts()
			.then((data) => setAccounts(data.accounts as AdminAccount[]))
			.catch((err) => setError(err.message))
			.finally(() => setLoading(false));
	};

	useEffect(() => {
		load();
	}, []);

	const handleCreate = async () => {
		setCreating(true);
		setError('');
		try {
			await apiClient.createAccount({
				username: newUsername,
				password: newPassword,
				role: newRole,
				display_name: newDisplayName || newUsername,
			});
			setShowCreate(false);
			setNewUsername('');
			setNewPassword('');
			setNewRole('admin');
			setNewDisplayName('');
			load();
		} catch (err) {
			setError(err instanceof Error ? err.message : t('common.failed'));
		} finally {
			setCreating(false);
		}
	};

	const handleDelete = async (id: string, username: string) => {
		if (!confirm(t('accounts.deleteConfirm', { name: username }))) return;
		try {
			await apiClient.deleteAccount(id);
			load();
		} catch (err) {
			setError(err instanceof Error ? err.message : t('common.failed'));
		}
	};

	const handleUpdate = async (id: string) => {
		setSaving(true);
		setError('');
		try {
			await apiClient.updateAccount(id, {
				password: editPassword || undefined,
				role: editRole || undefined,
				display_name: editDisplayName || undefined,
			});
			setEditingId(null);
			setEditPassword('');
			setEditRole('');
			setEditDisplayName('');
			load();
		} catch (err) {
			setError(err instanceof Error ? err.message : t('common.failed'));
		} finally {
			setSaving(false);
		}
	};

	const startEdit = (acc: AdminAccount) => {
		setEditingId(acc.id);
		setEditPassword('');
		setEditRole(acc.role);
		setEditDisplayName(acc.display_name);
	};

	if (error) {
		return <div className="text-destructive">{t('common.error', { message: error })}</div>;
	}

	return (
		<div>
			<div className="mb-4 flex items-center justify-between">
				<h1 className="text-2xl font-bold">{t('accounts.title')}</h1>
				<button
					onClick={() => setShowCreate(!showCreate)}
					className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground hover:bg-primary/90"
				>
					{showCreate ? t('common.cancel') : t('accounts.createAccount')}
				</button>
			</div>

			{showCreate && (
				<div className="mb-6 rounded-lg border border-border bg-card p-4">
					<h2 className="mb-3 text-sm font-semibold">{t('accounts.newAccount')}</h2>
					<div className="grid grid-cols-2 gap-3">
						<input
							type="text"
							value={newUsername}
							onChange={(e) => setNewUsername(e.target.value)}
							placeholder={t('accounts.usernamePlaceholder')}
							className="rounded-md border border-input bg-background px-3 py-2 text-sm"
						/>
						<input
							type="password"
							value={newPassword}
							onChange={(e) => setNewPassword(e.target.value)}
							placeholder={t('accounts.passwordPlaceholder')}
							className="rounded-md border border-input bg-background px-3 py-2 text-sm"
						/>
						<select
							value={newRole}
							onChange={(e) => setNewRole(e.target.value)}
							className="rounded-md border border-input bg-background px-3 py-2 text-sm"
						>
							<option value="admin">admin</option>
							<option value="superadmin">superadmin</option>
						</select>
						<input
							type="text"
							value={newDisplayName}
							onChange={(e) => setNewDisplayName(e.target.value)}
							placeholder={t('accounts.displayNamePlaceholder')}
							className="rounded-md border border-input bg-background px-3 py-2 text-sm"
						/>
					</div>
					<button
						onClick={handleCreate}
						disabled={creating || !newUsername || !newPassword}
						className="mt-3 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
					>
						{creating ? t('accounts.creating') : t('common.create')}
					</button>
				</div>
			)}

			{loading ? (
				<div className="text-muted-foreground">{t('common.loading')}</div>
			) : (
				<div className="overflow-x-auto rounded-lg border border-border">
					<table className="w-full text-sm">
						<thead className="border-b border-border bg-muted/50">
							<tr>
								<th className="px-4 py-2 text-left">{t('accounts.username')}</th>
								<th className="px-4 py-2 text-left">{t('accounts.displayName')}</th>
								<th className="px-4 py-2 text-left">{t('accounts.role')}</th>
								<th className="px-4 py-2 text-left">{t('accounts.created')}</th>
								<th className="px-4 py-2 text-left">{t('common.actions')}</th>
							</tr>
						</thead>
						<tbody>
							{accounts.map((acc) => (
								<tr key={acc.id} className="border-b border-border">
									<td className="px-4 py-2 font-medium">{acc.username}</td>
									<td className="px-4 py-2">
										{editingId === acc.id ? (
											<input
												type="text"
												value={editDisplayName}
												onChange={(e) => setEditDisplayName(e.target.value)}
												className="rounded-md border border-input bg-background px-2 py-1 text-sm"
											/>
										) : (
											acc.display_name
										)}
									</td>
									<td className="px-4 py-2">
										{editingId === acc.id ? (
											<select
												value={editRole}
												onChange={(e) => setEditRole(e.target.value)}
												className="rounded-md border border-input bg-background px-2 py-1 text-sm"
											>
												<option value="admin">admin</option>
												<option value="superadmin">superadmin</option>
											</select>
										) : (
											<span className="inline-flex rounded-full bg-primary/10 px-2 py-0.5 text-xs text-primary">
												{acc.role}
											</span>
										)}
									</td>
									<td className="px-4 py-2 text-xs text-muted-foreground">
										{acc.created_at
											? new Date(acc.created_at * 1000).toLocaleString()
											: '-'}
									</td>
									<td className="px-4 py-2">
										{editingId === acc.id ? (
											<div className="flex items-center gap-2">
												<input
													type="password"
													value={editPassword}
													onChange={(e) => setEditPassword(e.target.value)}
													placeholder={t('accounts.newPassword')}
													className="rounded-md border border-input bg-background px-2 py-1 text-xs"
												/>
												<button
													onClick={() => handleUpdate(acc.id)}
													disabled={saving}
													className="rounded-md bg-primary px-2 py-1 text-xs text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
												>
													{saving ? '...' : t('common.save')}
												</button>
												<button
													onClick={() => setEditingId(null)}
													className="rounded-md border border-border px-2 py-1 text-xs hover:bg-accent"
												>
													{t('common.cancel')}
												</button>
											</div>
										) : (
											<div className="flex items-center gap-2">
												<button
													onClick={() => startEdit(acc)}
													className="rounded-md border border-border px-2 py-1 text-xs hover:bg-accent"
												>
													{t('common.edit')}
												</button>
												{acc.id !== currentAccount?.id && (
													<button
														onClick={() => handleDelete(acc.id, acc.username)}
														className="rounded-md border border-destructive px-2 py-1 text-xs text-destructive hover:bg-destructive hover:text-destructive-foreground"
													>
														{t('common.delete')}
													</button>
												)}
											</div>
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
