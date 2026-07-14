export interface AdminAccount {
	id: string;
	username: string;
	role: string;
	display_name: string;
	created_at: number;
	updated_at: number;
}

export interface UserAccount {
	id: string;
	username: string;
	role: string;
	display_name: string;
	active: boolean;
	created_at: number;
	updated_at: number;
}

export interface LoginResponse {
	token: string;
	account: AdminAccount;
}

export interface StatsResponse {
	runtime: {
		mode: string;
		total: number;
		running: number;
		idle: number;
		busy: number;
		stopped: number;
		unhealthy: number;
	};
	tasks: {
		total: number;
		pending: number;
		running: number;
		completed: number;
		failed: number;
		cancelled: number;
	};
	workspaces: { count: number };
	permission: { mode: string; rate_limit_per_min: number };
}

export interface RuntimeInfo {
	id: string;
	port_offset: number;
	workspace_path: string;
	session_id: string;
	state: string;
	last_activity: string;
}

export interface TaskInfo {
	task_id: string;
	session_id: string;
	user_text: string;
	state: string;
	workspace_path?: string;
	created_at?: string;
	started_at?: string;
	completed_at?: string;
	error?: string;
}

export interface AuditEntry {
	session_id?: string;
	event_type?: string;
	timestamp?: string;
	[key: string]: unknown;
}

export interface PolicyInfo {
	mode: string;
	rate_limit_per_min: number;
	blacklist: string[];
	allowlist: string[];
	config: {
		permission_mode: string;
		tool_blacklist: string[];
		permission_rate_limit_per_min: number;
		enable_permission_audit: boolean;
	};
}

export interface WorkspaceInfo {
	name: string;
	path: string;
	file_count: number;
	total_size: number;
	total_size_mb: number;
	last_modified: string;
	user_id?: string;
	type?: 'user' | 'session';
	files?: string[];
}
