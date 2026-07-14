import { useState } from 'react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button.tsx';
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from '@/components/ui/card.tsx';
import { Field, FieldDescription, FieldGroup, FieldLabel } from '@/components/ui/field.tsx';
import { Input } from '@/components/ui/input.tsx';
import { useTranslation } from '@/i18n/useI18n.ts';
import { useAuth } from '@/context/AuthContext.tsx';
import { getBaseUrl } from '@/api/client.ts';
import { cn } from '@/lib/utils.ts';

interface Props {
	onComplete: () => void;
	className?: string;
}

export const SetupPage = ({ onComplete, className }: Props) => {
	const { t } = useTranslation();
	const { login } = useAuth();
	const [username, setUsername] = useState(() => localStorage.getItem('username') ?? '');
	const [password, setPassword] = useState('');
	const [loading, setLoading] = useState(false);

	const handleSubmit = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!username || !password) return;
		setLoading(true);
		try {
			const url = new URL('/opencode/user/auth/login', getBaseUrl());
			const res = await fetch(url.toString(), {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ username, password }),
			});
			if (!res.ok) {
				const data = await res.json().catch(() => ({ error: 'Login failed' }));
				throw new Error(data.error || `HTTP ${res.status}`);
			}
			const data = await res.json();
			login(data.token, data.account);
			// Keep username for backward compat (X-User-ID header)
			localStorage.setItem('username', username);
			onComplete();
		} catch (err) {
			toast.error(err instanceof Error ? err.message : 'Login failed');
		} finally {
			setLoading(false);
		}
	};

	return (
		<div className="flex items-center justify-center h-full">
			<div className={cn('flex flex-col gap-6 w-full max-w-sm', className)}>
				<Card>
					<CardHeader>
						<CardTitle>{t('setup.title')}</CardTitle>
						<CardDescription>{t('setup.description')}</CardDescription>
					</CardHeader>
					<CardContent>
						<form onSubmit={handleSubmit}>
							<FieldGroup>
								<Field>
									<FieldLabel htmlFor="username-input">
										{t('setup.username')}
									</FieldLabel>
									<Input
										id="username-input"
										type="text"
										placeholder={t('setup.usernamePlaceholder')}
										value={username}
										onChange={(e) => setUsername(e.target.value)}
										required
										autoFocus
									/>
								</Field>
								<Field>
									<FieldLabel htmlFor="password-input">
										{t('setup.password')}
									</FieldLabel>
									<Input
										id="password-input"
										type="password"
										placeholder={t('setup.passwordPlaceholder')}
										value={password}
										onChange={(e) => setPassword(e.target.value)}
										required
									/>
								</Field>
								<Field>
									<Button type="submit" className="w-full" disabled={loading}>
										{loading ? t('setup.loading') : t('setup.submit')}
									</Button>
								</Field>
							</FieldGroup>
						</form>
					</CardContent>
				</Card>
				<FieldDescription className="px-6 text-center">{t('setup.hint')}</FieldDescription>
			</div>
		</div>
	);
};
