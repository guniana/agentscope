import {
	createContext,
	useCallback,
	useContext,
	useEffect,
	useState,
	type ReactNode,
} from 'react';

export interface UserInfo {
	id: string;
	username: string;
	display_name: string;
	role: string;
}

interface AuthContextValue {
	token: string | null;
	user: UserInfo | null;
	isAuthenticated: boolean;
	login: (token: string, user: UserInfo) => void;
	logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

const TOKEN_KEY = 'user_token';
const USER_KEY = 'user_info';

export function AuthProvider({ children }: { children: ReactNode }) {
	const [token, setToken] = useState<string | null>(() =>
		localStorage.getItem(TOKEN_KEY),
	);
	const [user, setUser] = useState<UserInfo | null>(() => {
		try {
			const raw = localStorage.getItem(USER_KEY);
			return raw ? (JSON.parse(raw) as UserInfo) : null;
		} catch {
			return null;
		}
	});

	const login = useCallback((newToken: string, newUser: UserInfo) => {
		localStorage.setItem(TOKEN_KEY, newToken);
		localStorage.setItem(USER_KEY, JSON.stringify(newUser));
		setToken(newToken);
		setUser(newUser);
	}, []);

	const logout = useCallback(() => {
		localStorage.removeItem(TOKEN_KEY);
		localStorage.removeItem(USER_KEY);
		setToken(null);
		setUser(null);
	}, []);

	// Sync across tabs
	useEffect(() => {
		const handler = (e: StorageEvent) => {
			if (e.key === TOKEN_KEY) {
				setToken(e.newValue);
			}
			if (e.key === USER_KEY) {
				try {
					setUser(e.newValue ? (JSON.parse(e.newValue) as UserInfo) : null);
				} catch {
					setUser(null);
				}
			}
		};
		window.addEventListener('storage', handler);
		return () => window.removeEventListener('storage', handler);
	}, []);

	const isAuthenticated = !!token;

	return (
		<AuthContext.Provider value={{ token, user, isAuthenticated, login, logout }}>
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
