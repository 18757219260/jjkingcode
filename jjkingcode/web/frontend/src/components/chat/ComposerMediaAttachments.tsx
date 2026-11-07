import { X } from 'lucide-react';
import { useMediaStore, EMPTY_MEDIA } from '@/store/useMediaStore';
import { Button } from '@/components/ui/button';
import { FileIcon } from './FileIcon';

export function ComposerMediaAttachments({ sid }: { sid: string | null }) {
  const media = useMediaStore((state) => (sid ? state.sessions[sid] ?? EMPTY_MEDIA : EMPTY_MEDIA));
  const selectedIds = Object.keys(media.selected);
  if (!sid || !selectedIds.length) return null;

  return (
    <>
      {selectedIds.map((id) => {
        const info = media.attachments.find((item) => item.id === id);
        if (!info) return null;
        const isImage = info.content_type.startsWith('image/') || /\.(png|jpe?g|webp|gif|svg)$/i.test(info.filename);
        if (isImage) {
          return (
            <div
              key={id}
              data-media-attachment={id}
              className="group relative h-14 w-14 shrink-0 rounded-lg border bg-muted overflow-hidden shadow-xs cursor-pointer select-none"
              title={`点击预览原图：${info.filename}`}
              onClick={() => {
                window.open(`/api/attachments/${encodeURIComponent(info.id)}`, '_blank');
              }}
            >
              <img
                src={`/api/attachments/${encodeURIComponent(info.id)}`}
                alt={info.filename}
                className="h-full w-full object-cover transition-transform group-hover:scale-105"
              />
              <Button
                size="icon-xs"
                variant="destructive"
                aria-label={`移除图片：${info.filename}`}
                className="absolute -top-1.5 -right-1.5 h-4 w-4 rounded-full p-0 shadow-sm"
                onClick={(e) => {
                  e.stopPropagation();
                  useMediaStore.getState().removeAttachment(sid, id);
                }}
              >
                <X className="h-2.5 w-2.5" />
              </Button>
            </div>
          );
        }

        return (
          <div
            key={id}
            data-media-attachment={id}
            className="group inline-flex items-center gap-1.5 rounded-full border border-border/80 bg-muted/40 px-2.5 py-1 text-xs select-none hover:bg-muted/70 transition-colors cursor-pointer"
            title={`点击查看附件：${info.filename}`}
            onClick={() => {
              window.open(`/api/attachments/${encodeURIComponent(info.id)}`, '_blank');
            }}
          >
            <FileIcon filename={info.filename} className="h-3.5 w-3.5 shrink-0" />
            <span className="font-medium max-w-[180px] sm:max-w-[240px] truncate text-foreground">
              {info.filename}
            </span>
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label={`移除附件：${info.filename}`}
              className="ml-0.5 h-4 w-4 rounded-full p-0 text-muted-foreground hover:bg-destructive/15 hover:text-destructive transition-colors flex items-center justify-center"
              onClick={(e) => {
                e.stopPropagation();
                useMediaStore.getState().removeAttachment(sid, id);
              }}
            >
              <X className="h-3 w-3" />
            </Button>
          </div>
        );
      })}
    </>
  );
}
