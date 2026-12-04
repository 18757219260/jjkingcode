import { useEffect, useRef } from 'react';
import { Maximize2, Minimize2, X } from 'lucide-react';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { ErrorNotice } from '@/components/Feedback';
import { ArtifactPreview } from './ArtifactPreview';

export function PreviewTabs() {
  const { previewTabs: tabs, activePreviewKey: active, previewEpoch: epoch, previewFullscreen: fullscreen,
    previewError, activatePreview, closePreview, setPreviewFullscreen } = useWorkbenchStore();
  const list = useRef<HTMLDivElement>(null);
  const labels = tabs.map((tab) => tab.label).join('\0');
  useEffect(() => {
    list.current?.querySelector<HTMLElement>('[role="tab"][data-state="active"]')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [active, fullscreen, labels]);
  if (!tabs.length && !previewError) return null;
  const body = <div className={active ? 'min-w-0 flex-1 space-y-2' : 'min-w-0 shrink-0 border-b bg-muted/20 pb-2'}>
    <ErrorNotice message={previewError} />
    {!!tabs.length && <Tabs value={active ?? ''} onValueChange={activatePreview}>
      <div className={active ? 'flex min-w-0 items-center gap-2 px-3 pt-3' : 'flex min-w-0 items-center gap-2 px-3 pt-2'}>
        <TabsList ref={list} aria-label="结果预览标签" className="h-auto min-w-0 flex-1 justify-start overflow-x-auto py-1 gap-1">
          {tabs.map((tab) => <div className="flex shrink-0 items-center rounded-md hover:bg-accent/40" key={tab.key}>
            <TabsTrigger
              value={tab.key}
              data-preview-tab={tab.key}
              className="max-w-72 min-w-0 justify-start text-left px-2.5 py-1.5 text-sm"
              title={tab.label}
            >
              <span className="truncate">{tab.label}</span>
            </TabsTrigger>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              className="h-6 w-6 mr-1 text-muted-foreground hover:text-foreground shrink-0"
              aria-label={`关闭预览：${tab.label}`}
              onClick={() => closePreview(tab.key)}
            >
              <X className="h-3 w-3" />
            </Button>
          </div>)}
        </TabsList>
        {active && <Button variant="ghost" size="icon-sm" aria-label={fullscreen ? '退出预览全屏' : '全屏预览'} onClick={() => setPreviewFullscreen(!fullscreen)}>
          {fullscreen ? <Minimize2 /> : <Maximize2 />}
        </Button>}
      </div>
      {tabs.map((tab) => <TabsContent key={tab.key} value={tab.key} forceMount hidden={active !== tab.key} className="min-w-0">
        {active === tab.key && <ArtifactPreview key={`${epoch}:${tab.key}`} target={tab} epoch={epoch} />}
      </TabsContent>)}
    </Tabs>}
  </div>;
  if (fullscreen && active) return <Dialog open onOpenChange={(open) => { if (!open) setPreviewFullscreen(false); }}>
    <DialogContent className="flex h-[95dvh] w-[95vw] max-w-none flex-col overflow-auto sm:max-w-none">
      <DialogHeader><DialogTitle>结果全屏预览</DialogTitle><DialogDescription>关闭全屏返回工作台，已打开标签和查看状态保留。</DialogDescription></DialogHeader>
      {body}
    </DialogContent>
  </Dialog>;
  return body;
}
