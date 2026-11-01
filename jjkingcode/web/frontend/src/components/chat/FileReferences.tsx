import { FileText, FileCode, FileArchive, FileSpreadsheet, Image as ImageIcon, FileCheck, File, X } from 'lucide-react';
import { useReferenceStore, EMPTY_FILE_SELECTION } from '@/store/useReferenceStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { ErrorNotice } from '@/components/Feedback';
import { FileIcon } from './FileIcon';

export function getFileIcon(filename: string) {
  const ext = filename.toLowerCase().split('.').pop() ?? '';
  if (['md', 'txt', 'log'].includes(ext)) return FileText;
  if (['geojson', 'json', 'kml', 'gpx'].includes(ext)) return FileCode;
  if (['zip', 'tar', 'gz', 'shp'].includes(ext)) return FileArchive;
  if (['csv', 'xlsx', 'xls'].includes(ext)) return FileSpreadsheet;
  if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'svg'].includes(ext)) return ImageIcon;
  if (['pdf'].includes(ext)) return FileCheck;
  return File;
}

export function FileReferences({ sid }: { sid: string | null }) {
  const selected = useReferenceStore((state) => sid ? state.sessions[sid] ?? EMPTY_FILE_SELECTION : EMPTY_FILE_SELECTION);
  const error = useReferenceStore((state) => state.error);
  const entries = Object.entries(selected);

  if (!entries.length && !error) return null;

  return (
    <>
      <ErrorNotice message={error} />
      {!!entries.length && (
        <section aria-label="本轮资料文件引用" className="flex flex-wrap items-center gap-2 py-0.5">
          {entries.map(([key, value]) => {
            return (
              <div
                key={key}
                data-file-reference={key}
                className="group inline-flex items-center gap-1.5 rounded-full border border-border/80 bg-muted/40 px-2.5 py-1 text-xs select-none hover:bg-muted/70 transition-colors cursor-pointer"
                title={`点击在工作台预览：${value.filename}`}
                onClick={() => {
                  useWorkbenchStore.getState().openPreview(
                    value.reference.kind === 'artifact' ? 'artifact' : 'data',
                    value.reference.id,
                    value.reference.sha256,
                    value.filename
                  );
                }}
              >
                <FileIcon filename={value.filename} className="h-3.5 w-3.5 shrink-0" />
                <span className="font-medium max-w-[180px] sm:max-w-[240px] truncate text-foreground">
                  {value.filename}
                </span>
                <Button
                  size="icon-xs"
                  variant="ghost"
                  aria-label={`取消引用文件：${value.filename}`}
                  className="ml-0.5 h-4 w-4 rounded-full p-0 text-muted-foreground hover:bg-destructive/15 hover:text-destructive transition-colors"
                  onClick={(e) => {
                    e.stopPropagation();
                    if (sid) useReferenceStore.getState().remove(sid, key);
                  }}
                >
                  <X className="h-3 w-3" />
                </Button>
              </div>
            );
          })}
        </section>
      )}
    </>
  );
}
