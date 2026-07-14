import { client, getBaseUrl, getToken, getUserId, ApiError } from './client';

export interface WorkspaceFile {
	path: string;
	size: number;
	is_dir: boolean;
}

export interface WorkspaceFileInfo {
	path: string;
	size: number;
	is_dir: boolean;
	media_type: string;
}

export interface WorkspaceFileList {
	files: WorkspaceFile[];
	session_id: string;
}

export const opencodeApi = {
	/** List all files in a session's OpenCode workspace. */
	listFiles: (sessionId: string) =>
		client.get<WorkspaceFileList>(
			`/opencode/workspace/${sessionId}/files`,
		),

	/** Get metadata for a single file. */
	fileInfo: (sessionId: string, filePath: string) =>
		client.get<WorkspaceFileInfo>(
			`/opencode/workspace/${sessionId}/info/${filePath}`,
		),

	/**
	 * Download a file as a Blob. Uses raw `fetch` because the shared
	 * client only parses JSON responses.
	 */
	downloadFile: async (
		sessionId: string,
		filePath: string,
	): Promise<Blob> => {
		const url = new URL(
			`/opencode/workspace/${sessionId}/download/${filePath}`,
			getBaseUrl(),
		);
		const headers: Record<string, string> = {};
		const token = getToken();
		if (token) headers['Authorization'] = `Bearer ${token}`;
		const userId = getUserId();
		if (userId) headers['X-User-ID'] = userId;
		const res = await fetch(url.toString(), { headers });
		if (!res.ok) {
			const text = await res.text();
			let detail = text || res.statusText;
			try {
				const json = JSON.parse(text) as { error?: string };
				if (json.error) detail = json.error;
			} catch {
				// not JSON
			}
			throw new ApiError(res.status, detail);
		}
		return res.blob();
	},
};
