import { useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import { useTranslation } from '../i18n/useI18n';

export default function LoginPage() {
	const { login } = useAuth();
	const navigate = useNavigate();
	const { t } = useTranslation();
	const [username, setUsername] = useState('');
	const [password, setPassword] = useState('');
	const [error, setError] = useState('');
	const [loading, setLoading] = useState(false);

	const handleSubmit = async (e: FormEvent) => {
		e.preventDefault();
		setError('');
		setLoading(true);
		try {
			await login(username, password);
			navigate('/');
		} catch (err) {
			setError(err instanceof Error ? err.message : t('login.loginFailed'));
		} finally {
			setLoading(false);
		}
	};

	return (
		<div className="flex h-screen items-center justify-center bg-background">
			<div className="w-full max-w-sm space-y-6 rounded-lg border border-border bg-card p-8 shadow-sm">
				<div className="text-center">
					<h1 className="text-2xl font-bold">{t('login.title')}</h1>
					<p className="mt-1 text-sm text-muted-foreground">
						{t('login.subtitle')}
					</p>
				</div>
				<form onSubmit={handleSubmit} className="space-y-4">
					<div>
						<label className="mb-1 block text-sm font-medium">
							{t('login.username')}
						</label>
						<input
							type="text"
							value={username}
							onChange={(e) => setUsername(e.target.value)}
							className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-ring"
							placeholder="admin"
							required
						/>
					</div>
					<div>
						<label className="mb-1 block text-sm font-medium">
							{t('login.password')}
						</label>
						<input
							type="password"
							value={password}
							onChange={(e) => setPassword(e.target.value)}
							className="w-full rounded-md border border-input bg-background px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-ring"
							placeholder="••••••••"
							required
						/>
					</div>
					{error && (
						<div className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
							{error}
						</div>
					)}
					<button
						type="submit"
						disabled={loading}
						className="w-full rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
					>
						{loading ? t('login.signingIn') : t('login.signIn')}
					</button>
				</form>
				<p className="text-center text-xs text-muted-foreground">
					{t('login.defaultHint')}
				</p>
			</div>
		</div>
	);
}
