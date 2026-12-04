import { useEffect, useState } from 'react';
import { AlertTriangle, FileText, Loader2, Sprout } from 'lucide-react';
import type { RollbackFileChange, RollbackOptions, RollbackPreview } from '@/lib/rollback';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Checkbox } from '@/components/ui/checkbox';
import { Button } from '@/components/ui/button';
import { Alert, AlertDescription } from '@/components/ui/alert';

function FileActionHint({ item }: { item: RollbackFileChange }) {
  if (item.is_text && item.added_lines !== null && item.removed_lines !== null) {
    return (
      <span className="inline-flex shrink-0 items-center gap-1.5 font-mono text-xs">
        <span className="text-emerald-600 dark:text-emerald-400">+{item.added_lines}</span>
        <span className="text-destructive">-{item.removed_lines}</span>
      </span>
    );
  }
  const label = item.action === 'delete' ? '将删除' : item.action === 'restore' ? '将恢复' : '将还原';
  return <span className="shrink-0 text-xs text-muted-foreground">{label}</span>;
}

export function RollbackDialog({
  open,
  onOpenChange,
  preview,
  loading,
  submitting,
  error,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  preview: RollbackPreview | null;
  loading: boolean;
  submitting: boolean;
  error: string | null;
  onConfirm: (options: RollbackOptions) => void;
}) {
  const [revertFiles, setRevertFiles] = useState(true);
  const [forceFileConflicts, setForceFileConflicts] = useState(false);
  const [revertAgri, setRevertAgri] = useState(true);

  useEffect(() => {
    if (!preview) return;
    setRevertFiles(preview.files.some((f) => f.status === 'ready'));
    setForceFileConflicts(false);
    setRevertAgri(preview.agri_commits.some((c) => c.status === 'ready') || preview.draft_change.changed);
  }, [preview]);

  const hasFileConflicts = Boolean(preview?.files.some((f) => f.status === 'conflict'));
  const hasAgriSection = Boolean(preview && (preview.agri_commits.length > 0 || preview.draft_change.changed));
  const noSideEffects = Boolean(
    preview
    && preview.files.length === 0
    && !hasAgriSection
    && preview.artifacts.length === 0,
  );

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!submitting) onOpenChange(next); }}>
      <DialogContent className="sm:max-w-xl" showCloseButton={!submitting}>
        <DialogHeader>
          <DialogTitle>确认回滚</DialogTitle>
          <DialogDescription>
            {preview
              ? `将撤销此消息及之后的 ${preview.removed_turns} 轮对话（共 ${preview.removed_messages} 条消息），并把原提问填回输入框。`
              : '正在检查此消息之后的对话、文件与农事记录变动…'}
          </DialogDescription>
        </DialogHeader>

        {loading && (
          <div className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            <span>正在汇总变更清单…</span>
          </div>
        )}

        {error && (
          <Alert variant="destructive">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}

        {preview && !loading && (
          <div className="max-h-[55vh] space-y-4 overflow-y-auto pr-1 text-sm">
            {preview.other_active_sessions.length > 0 && (
              <Alert>
                <AlertTriangle className="size-4" />
                <AlertDescription>
                  当前项目另有 {preview.other_active_sessions.length} 个对话正在运行，回滚文件前请确认未修改同一文件。
                </AlertDescription>
              </Alert>
            )}

            {!preview.has_file_checkpoint && (
              <p className="rounded-md border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                此历史消息未记录文件快照，仅支持回滚对话与农事记录。
              </p>
            )}

            {preview.scan_truncated && (
              <p className="rounded-md border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                工作区文件数量超过单次扫描上限，部分深层或未记录文件可能未列入清单。
              </p>
            )}

            {noSideEffects && preview.has_file_checkpoint && (
              <p className="rounded-md border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                本次回滚不涉及文件或农事数据变更，仅撤回上述对话内容。
              </p>
            )}

            {preview.files.length > 0 && (
              <section className="space-y-2 rounded-lg border p-3" aria-label="文件改动">
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="rb-revert-files"
                    checked={revertFiles}
                    disabled={submitting}
                    onCheckedChange={(checked) => {
                      const next = checked === true;
                      setRevertFiles(next);
                      if (!next) setForceFileConflicts(false);
                    }}
                  />
                  <label htmlFor="rb-revert-files" className="cursor-pointer font-medium select-none">
                    撤销文件改动（{preview.files.length} 个文件）
                  </label>
                </div>

                <ul className="space-y-1.5 pl-6 text-xs">
                  {preview.files.map((item) => (
                    <li key={item.path} className="space-y-0.5 rounded px-1.5 py-1 odd:bg-muted/30">
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex min-w-0 items-center gap-1.5 font-mono">
                          <FileText className="size-3.5 shrink-0 text-muted-foreground" />
                          <span className="truncate" title={item.path}>{item.path}</span>
                        </span>
                        <FileActionHint item={item} />
                      </div>
                      {item.status !== 'ready' && item.conflict_reason && (
                        <p className={item.status === 'unrecoverable' ? 'text-destructive' : 'text-amber-700 dark:text-amber-300'}>
                          {item.status === 'unrecoverable' ? '无法恢复：' : '存在冲突：'}
                          {item.conflict_reason}
                        </p>
                      )}
                    </li>
                  ))}
                </ul>

                {hasFileConflicts && revertFiles && (
                  <div className="flex items-center gap-2 border-t pt-2 pl-6 text-xs">
                    <Checkbox
                      id="rb-force-conflicts"
                      checked={forceFileConflicts}
                      disabled={submitting}
                      onCheckedChange={(checked) => setForceFileConflicts(checked === true)}
                    />
                    <label htmlFor="rb-force-conflicts" className="cursor-pointer text-amber-800 select-none dark:text-amber-200">
                      强制覆盖外部已修改的文件
                    </label>
                  </div>
                )}
              </section>
            )}

            {hasAgriSection && (
              <section className="space-y-2 rounded-lg border p-3" aria-label="农事数据变动">
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="rb-revert-agri"
                    checked={revertAgri}
                    disabled={submitting}
                    onCheckedChange={(checked) => setRevertAgri(checked === true)}
                  />
                  <label htmlFor="rb-revert-agri" className="cursor-pointer font-medium select-none">
                    撤销农事记录写入
                    {preview.agri_commits.length > 0 ? `（${preview.agri_commits.length} 条记录）` : ''}
                  </label>
                </div>

                <ul className="space-y-1.5 pl-6 text-xs">
                  {preview.agri_commits.map((commit) => (
                    <li key={commit.record_id} className="space-y-0.5 rounded px-1.5 py-1 odd:bg-muted/30">
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex min-w-0 items-center gap-1.5">
                          <Sprout className="size-3.5 shrink-0 text-muted-foreground" />
                          <span className="truncate font-medium">
                            {commit.plot_name || '未归属地块'}
                            {commit.season_label ? ` · ${commit.season_label}` : ''}
                          </span>
                        </span>
                        <span className="shrink-0 text-muted-foreground">{commit.action_summary}</span>
                      </div>
                      {commit.status === 'conflict' && commit.conflict_reason && (
                        <p className="text-amber-700 dark:text-amber-300">
                          冲突跳过：{commit.conflict_reason}
                        </p>
                      )}
                    </li>
                  ))}
                  {preview.draft_change.changed && preview.draft_change.summary && (
                    <li className="rounded bg-muted/30 px-1.5 py-1 text-muted-foreground">
                      {preview.draft_change.summary}
                    </li>
                  )}
                </ul>
              </section>
            )}

            {preview.artifacts.length > 0 && (
              <p className="rounded-md border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
                将同时移除 {preview.artifacts.length} 个已发布成果：
                {preview.artifacts.map((a) => a.filename).join('、')}
              </p>
            )}
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            disabled={loading || submitting || !preview}
            onClick={() => onConfirm({
              revert_files: revertFiles,
              revert_agri: revertAgri,
              force_file_conflicts: forceFileConflicts,
            })}
          >
            {submitting ? '回滚中…' : '确认回滚'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
