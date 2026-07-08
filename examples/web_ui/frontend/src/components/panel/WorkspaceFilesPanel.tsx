import { Download, File, FileX, Folder, RefreshCw, Search, SearchX } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';

import { opencodeApi, type WorkspaceFile } from '@/api';
import { PanelEmpty } from '@/components/panel/PanelEmpty';
import { Button } from '@/components/ui/button';
import { InputGroup, InputGroupAddon, InputGroupInput } from '@/components/ui/input-group';
import { Item, ItemActions, ItemContent, ItemTitle } from '@/components/ui/item';
import { useTranslation } from '@/i18n/useI18n';

interface WorkspaceFilesPanelProps {
	/** The session whose OpenCode workspace to browse. */
	sessionId: string | null;
}

function formatSize(bytes: number): string {
	if (bytes < 1024) return `${bytes} B`;
	if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
	return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function WorkspaceFilesPanel({ sessionId }: WorkspaceFilesPanelProps) {
	const { t } = useTranslation();
	const [files, setFiles] = useState<WorkspaceFile[]>([]);
	const [loading, setLoading] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [search, setSearch] = useState('');

	const fetchFiles = useCallback(async () => {
		if (!sessionId) return;
		setLoading(true);
		setError(null);
		try {
			const res = await opencodeApi.listFiles(sessionId);
			setFiles(res.files);
		} catch (e) {
			setError(e instanceof Error ? e.message : String(e));
		} finally {
			setLoading(false);
		}
	}, [sessionId]);

	useEffect(() => {
		fetchFiles();
	}, [fetchFiles]);

	const handleDownload = useCallback(
		async (filePath: string) => {
			if (!sessionId) return;
			try {
				const blob = await opencodeApi.downloadFile(sessionId, filePath);
				const url = URL.createObjectURL(blob);
				const a = document.createElement('a');
				a.href = url;
				a.download = filePath.split('/').pop() ?? 'download';
				a.click();
				URL.revokeObjectURL(url);
			} catch (e) {
				setError(e instanceof Error ? e.message : String(e));
			}
		},
		[sessionId],
	);

	const filtered = search
		? files.filter((f) => f.path.toLowerCase().includes(search.toLowerCase()))
		: files;

	return (
		<div className="flex flex-col flex-1 min-h-0 gap-y-2">
			<div className="flex items-center gap-x-1">
				<InputGroup className="flex-1">
					<InputGroupInput
						placeholder={t('panel.workspace.searchPlaceholder')}
						value={search}
						onChange={(e) => setSearch(e.target.value)}
					/>
					<InputGroupAddon align="inline-end">
						<Search />
					</InputGroupAddon>
				</InputGroup>
				<Button
					variant="outline"
					size="icon-sm"
					onClick={fetchFiles}
					disabled={loading}
				>
					<RefreshCw className={loading ? 'animate-spin' : ''} />
				</Button>
			</div>

			{error ? (
				<div className="flex flex-1 items-center justify-center">
					<p className="text-destructive text-sm">{error}</p>
				</div>
			) : loading ? (
				<div className="flex flex-1 items-center justify-center">
					<p className="text-muted-foreground text-sm">{t('panel.loading')}</p>
				</div>
			) : filtered.length === 0 ? (
				<PanelEmpty
					icon={search ? SearchX : FileX}
					title={search ? t('panel.search.emptyTitle') : t('panel.workspace.emptyTitle')}
					description={
						search
							? t('panel.search.emptyDescription', { query: search })
							: t('panel.workspace.emptyDescription')
					}
				/>
			) : (
				<div className="flex flex-col flex-1 min-h-0 overflow-y-auto gap-y-2">
					{filtered.map((file) => (
						<Item key={file.path} variant="outline">
							<ItemContent>
								<ItemTitle className="flex items-center gap-x-1.5">
									{file.is_dir ? (
										<Folder className="size-4 text-primary" />
									) : (
										<File className="size-4 text-muted-foreground" />
									)}
									<span className="truncate">{file.path}</span>
								</ItemTitle>
								{!file.is_dir && (
									<span className="text-muted-foreground text-xs">
										{formatSize(file.size)}
									</span>
								)}
							</ItemContent>
							{!file.is_dir && (
								<ItemActions>
									<Button
										variant="outline"
										size="icon-sm"
										onClick={() => handleDownload(file.path)}
									>
										<Download />
									</Button>
								</ItemActions>
							)}
						</Item>
					))}
				</div>
			)}
		</div>
	);
}
