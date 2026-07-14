import { useEffect, useState } from 'react';
import { apiClient } from '../api/client';
import type { UserAccount } from '../types';
import { useTranslation } from '../i18n/useI18n';

export default function UsersPage() {
	const { t } = useTranslation();
	const [users, setUsers] = useState<UserAccount[]>([]);
	const [error, setError] = useState('');
	const [loading, setLoading] = useState(true);

	// Create form
	const [showCreate, setShowCreate] = useState(false);
	const [newUsername, setNewUsername] = useState('');
	const [newPassword, setNewPassword] = useState('');
	const [newRole, setNewRole] = useState('user');
	const [newDisplayName, setNewDisplayName] = useState('');
	const [creating, setCreating] = useState(false);

	// Edit form
	const [editingId, setEditingId] = useState<string | null>(null);
	const [editPassword, setEditPassword] = useState('');
	const [editRole, setEditRole] = useState('');
	const [editDisplayName, setEditDisplayName] = useState('');
	const [editActive, setEditActive] = useState(true);
	const [saving, setSaving] = useState(false);

	const load = () => {
		setLoading(true);
		apiClient
			.listUsers()
			.then((data) => setUsers(data.users as UserAccount[]))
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
			await apiClient.createUser({
				username: newUsername,
				password: newPassword,
				role: newRole,
				display_name: newDisplayName || newUsername,
			});
			setShowCreate(false);
			setNewUsername('');
			setNewPassword('');
			setNewRole('user');
			setNewDisplayName('');
			load();
		} catch (err) {
			setError(err instanceof Error ? err.message : t('common.failed'));
		} finally {
			setCreating(false);
		}
	};

	const handleDelete = async (id: string, username: string) => {
		if (!confirm(t('users.deleteConfirm', { name: username }))) return;
		try {
			await apiClient.deleteUser(id);
			load();
		} catch (err) {
			setError(err instanceof Error ? err.message : t('common.failed'));
		}
	};

	const handleUpdate = async (id: string) => {
		setSaving(true);
		setError('');
		try {
			await apiClient.updateUser(id, {
				password: editPassword || undefined,
				role: editRole || undefined,
				display_name: editDisplayName || undefined,
				active: editActive,
			});
			setEditingId(null);
			setEditPassword('');
			setEditRole('');
			setEditDisplayName('');
			setEditActive(true);
			load();
		} catch (err) {
			setError(err instanceof Error ? err.message : t('common.failed'));
		} finally {
			setSaving(false);
		}
	};

	const startEdit = (user: UserAccount) => {
		setEditingId(user.id);
		setEditPassword('');
		setEditRole(user.role);
		setEditDisplayName(user.display_name);
		setEditActive(user.active);
	};

	if (error) {
		return <div className="text-destructive">{t('common.error', { message: error })}</div>;
	}

	return (
		<div>
			<div className="mb-4 flex items-center justify-between">
				<h1 className="text-2xl font-bold">{t('users.title')}</h1>
				<button
					onClick={() => setShowCreate(!showCreate)}
					className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground hover:bg-primary/90"
				>
					{showCreate ? t('common.cancel') : t('users.createUser')}
				</button>
			</div>

			{showCreate && (
				<div className="mb-6 rounded-lg border border-border bg-card p-4">
					<h2 className="mb-3 text-sm font-semibold">{t('users.newUser')}</h2>
					<div className="grid grid-cols-2 gap-3">
						<input
							type="text"
							value={newUsername}
							onChange={(e) => setNewUsername(e.target.value)}
							placeholder={t('users.usernamePlaceholder')}
							className="rounded-md border border-input bg-background px-3 py-2 text-sm"
						/>
						<input
							type="password"
							value={newPassword}
							onChange={(e) => setNewPassword(e.target.value)}
							placeholder={t('users.passwordPlaceholder')}
							className="rounded-md border border-input bg-background px-3 py-2 text-sm"
						/>
						<select
							value={newRole}
							onChange={(e) => setNewRole(e.target.value)}
							className="rounded-md border border-input bg-background px-3 py-2 text-sm"
						>
							<option value="user">user</option>
							<option value="admin">admin</option>
						</select>
						<input
							type="text"
							value={newDisplayName}
							onChange={(e) => setNewDisplayName(e.target.value)}
							placeholder={t('users.displayNamePlaceholder')}
							className="rounded-md border border-input bg-background px-3 py-2 text-sm"
						/>
					</div>
					<button
						onClick={handleCreate}
						disabled={creating || !newUsername || !newPassword}
						className="mt-3 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
					>
						{creating ? t('users.creating') : t('common.create')}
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
								<th className="px-4 py-2 text-left">{t('users.username')}</th>
								<th className="px-4 py-2 text-left">{t('users.displayName')}</th>
								<th className="px-4 py-2 text-left">{t('users.role')}</th>
								<th className="px-4 py-2 text-left">{t('users.status')}</th>
								<th className="px-4 py-2 text-left">{t('users.created')}</th>
								<th className="px-4 py-2 text-left">{t('common.actions')}</th>
							</tr>
						</thead>
						<tbody>
							{users.map((user) => (
								<tr key={user.id} className="border-b border-border">
									<td className="px-4 py-2 font-medium">{user.username}</td>
									<td className="px-4 py-2">
										{editingId === user.id ? (
											<input
												type="text"
												value={editDisplayName}
												onChange={(e) => setEditDisplayName(e.target.value)}
												className="rounded-md border border-input bg-background px-2 py-1 text-sm"
											/>
										) : (
											user.display_name
										)}
									</td>
									<td className="px-4 py-2">
										{editingId === user.id ? (
											<select
												value={editRole}
												onChange={(e) => setEditRole(e.target.value)}
												className="rounded-md border border-input bg-background px-2 py-1 text-sm"
											>
												<option value="user">user</option>
												<option value="admin">admin</option>
											</select>
										) : (
											<span className="inline-flex rounded-full bg-primary/10 px-2 py-0.5 text-xs text-primary">
												{user.role}
											</span>
										)}
									</td>
									<td className="px-4 py-2">
										{editingId === user.id ? (
											<label className="flex items-center gap-2 text-xs">
												<input
													type="checkbox"
													checked={editActive}
													onChange={(e) => setEditActive(e.target.checked)}
												/>
												{editActive ? t('users.active') : t('users.disabled')}
											</label>
										) : user.active ? (
											<span className="inline-flex rounded-full bg-green-500/10 px-2 py-0.5 text-xs text-green-600">
												{t('users.active')}
											</span>
										) : (
											<span className="inline-flex rounded-full bg-red-500/10 px-2 py-0.5 text-xs text-red-600">
												{t('users.disabled')}
											</span>
										)}
									</td>
									<td className="px-4 py-2 text-xs text-muted-foreground">
										{user.created_at
											? new Date(user.created_at * 1000).toLocaleString()
											: '-'}
									</td>
									<td className="px-4 py-2">
										{editingId === user.id ? (
											<div className="flex items-center gap-2">
												<input
													type="password"
													value={editPassword}
													onChange={(e) => setEditPassword(e.target.value)}
													placeholder={t('users.newPassword')}
													className="rounded-md border border-input bg-background px-2 py-1 text-xs"
												/>
												<button
													onClick={() => handleUpdate(user.id)}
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
													onClick={() => startEdit(user)}
													className="rounded-md border border-border px-2 py-1 text-xs hover:bg-accent"
												>
													{t('common.edit')}
												</button>
												<button
													onClick={() => handleDelete(user.id, user.username)}
													className="rounded-md border border-destructive px-2 py-1 text-xs text-destructive hover:bg-destructive hover:text-destructive-foreground"
												>
													{t('common.delete')}
												</button>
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
