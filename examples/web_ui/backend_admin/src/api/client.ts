const API_BASE = '/opencode';

class ApiClient {
	private token: string | null = null;

	constructor() {
		this.token = localStorage.getItem('admin_token');
	}

	setToken(token: string | null) {
		this.token = token;
		if (token) {
			localStorage.setItem('admin_token', token);
		} else {
			localStorage.removeItem('admin_token');
		}
	}

	getToken(): string | null {
		return this.token;
	}

	private async request<T>(
		path: string,
		options: RequestInit = {},
	): Promise<T> {
		const headers: Record<string, string> = {
			'Content-Type': 'application/json',
			...((options.headers as Record<string, string>) ?? {}),
		};
		if (this.token) {
			headers['Authorization'] = `Bearer ${this.token}`;
		}
		const resp = await fetch(`${API_BASE}${path}`, {
			...options,
			headers,
		});
		if (resp.status === 401) {
			this.setToken(null);
			window.location.href = '/login';
			throw new Error('Unauthorized');
		}
		const data = await resp.json();
		if (!resp.ok) {
			throw new Error(data.error || `HTTP ${resp.status}`);
		}
		return data as T;
	}

	// --- Auth ---
	login(username: string, password: string) {
		return this.request<{ token: string; account: unknown }>(
			'/admin/auth/login',
			{ method: 'POST', body: JSON.stringify({ username, password }) },
		);
	}

	getMe() {
		return this.request<{ account: unknown }>('/admin/auth/me');
	}

	// --- Accounts ---
	listAccounts() {
		return this.request<{ accounts: unknown[]; count: number }>(
			'/admin/accounts',
		);
	}

	createAccount(body: {
		username: string;
		password: string;
		role?: string;
		display_name?: string;
	}) {
		return this.request<{ account: unknown }>('/admin/accounts', {
			method: 'POST',
			body: JSON.stringify(body),
		});
	}

	updateAccount(id: string, body: Partial<{
		password: string;
		role: string;
		display_name: string;
	}>) {
		return this.request<{ account: unknown }>(`/admin/accounts/${id}`, {
			method: 'PUT',
			body: JSON.stringify(body),
		});
	}

	deleteAccount(id: string) {
		return this.request<{ ok: boolean; deleted: string }>(
			`/admin/accounts/${id}`,
			{ method: 'DELETE' },
		);
	}

	// --- Stats ---
	getStats() {
		return this.request<unknown>('/admin/stats');
	}

	// --- Runtimes ---
	listRuntimes() {
		return this.request<{ runtimes: unknown[]; count: number }>(
			'/admin/runtimes',
		);
	}

	recycleRuntime(id: string) {
		return this.request<{ ok: boolean; runtime_id: string }>(
			`/admin/runtimes/${id}/recycle`,
			{ method: 'POST' },
		);
	}

	// --- Tasks ---
	listTasks(params: { state?: string; session_id?: string; limit?: number } = {}) {
		const query = new URLSearchParams();
		if (params.state) query.set('state', params.state);
		if (params.session_id) query.set('session_id', params.session_id);
		if (params.limit) query.set('limit', String(params.limit));
		const qs = query.toString();
		return this.request<{ tasks: unknown[]; count: number }>(
			`/admin/tasks${qs ? `?${qs}` : ''}`,
		);
	}

	cancelTask(id: string) {
		return this.request<{ ok: boolean; task_id: string }>(
			`/admin/tasks/${id}/cancel`,
			{ method: 'POST' },
		);
	}

	// --- Audit ---
	queryAudit(params: {
		session_id?: string;
		event_type?: string;
		limit?: number;
	} = {}) {
		const query = new URLSearchParams();
		if (params.session_id) query.set('session_id', params.session_id);
		if (params.event_type) query.set('event_type', params.event_type);
		if (params.limit) query.set('limit', String(params.limit));
		const qs = query.toString();
		return this.request<{ entries: unknown[]; count: number }>(
			`/admin/audit${qs ? `?${qs}` : ''}`,
		);
	}

	// --- Decisions ---
	queryDecisions(params: { session_id?: string; limit?: number } = {}) {
		const query = new URLSearchParams();
		if (params.session_id) query.set('session_id', params.session_id);
		if (params.limit) query.set('max_count', String(params.limit));
		const qs = query.toString();
		return this.request<{ decisions: unknown[]; count: number }>(
			`/admin/decisions${qs ? `?${qs}` : ''}`,
		);
	}

	// --- Policies ---
	getPolicies() {
		return this.request<unknown>('/admin/policies');
	}

	updatePolicies(body: Partial<{
		mode: string;
		rate_limit_per_min: number;
		blacklist: string[];
		allowlist: string[];
	}>) {
		return this.request<{ ok: boolean; updated: unknown }>(
			'/admin/policies',
			{ method: 'PUT', body: JSON.stringify(body) },
		);
	}

	// --- Workspaces ---
	listWorkspaces() {
		return this.request<{ workspaces: unknown[]; count: number }>(
			'/admin/workspaces',
		);
	}

	// --- Users (frontend user management) ---
	listUsers() {
		return this.request<{ users: unknown[]; count: number }>(
			'/admin/users',
		);
	}

	createUser(body: {
		username: string;
		password: string;
		role?: string;
		display_name?: string;
	}) {
		return this.request<{ account: unknown }>('/admin/users', {
			method: 'POST',
			body: JSON.stringify(body),
		});
	}

	updateUser(id: string, body: Partial<{
		password: string;
		role: string;
		display_name: string;
		active: boolean;
	}>) {
		return this.request<{ account: unknown }>(`/admin/users/${id}`, {
			method: 'PUT',
			body: JSON.stringify(body),
		});
	}

	deleteUser(id: string) {
		return this.request<{ ok: boolean; deleted: string }>(
			`/admin/users/${id}`,
			{ method: 'DELETE' },
		);
	}
}

export const apiClient = new ApiClient();
