import {
	createContext,
	useCallback,
	useContext,
	useEffect,
	useState,
	type ReactNode,
} from 'react';
import { apiClient } from '../api/client';
import type { AdminAccount } from '../types';

interface AuthContextValue {
	account: AdminAccount | null;
	loading: boolean;
	login: (username: string, password: string) => Promise<void>;
	logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
	const [account, setAccount] = useState<AdminAccount | null>(null);
	const [loading, setLoading] = useState(true);

	const login = useCallback(async (username: string, password: string) => {
		const resp = await apiClient.login(username, password);
		apiClient.setToken(resp.token);
		setAccount(resp.account as AdminAccount);
	}, []);

	const logout = useCallback(() => {
		apiClient.setToken(null);
		setAccount(null);
	}, []);

	useEffect(() => {
		const token = apiClient.getToken();
		if (!token) {
			setLoading(false);
			return;
		}
		apiClient
			.getMe()
			.then((resp) => {
				setAccount(resp.account as AdminAccount);
			})
			.catch(() => {
				apiClient.setToken(null);
			})
			.finally(() => {
				setLoading(false);
			});
	}, []);

	return (
		<AuthContext.Provider value={{ account, loading, login, logout }}>
			{children}
		</AuthContext.Provider>
	);
}

export function useAuth() {
	const ctx = useContext(AuthContext);
	if (!ctx) {
		throw new Error('useAuth must be used within AuthProvider');
	}
	return ctx;
}
