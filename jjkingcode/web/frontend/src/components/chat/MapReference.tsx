import { Hexagon, Spline, MapPin, Globe, Loader2, X, AlertCircle, Layers } from 'lucide-react';
import { useMapStore } from '@/store/useMapStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { mapSummary } from '@/lib/maps';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';

export function MapReference({ sid }: { sid: string | null }) {
  const draft = useMapStore((state) => sid ? state.sessions[sid] : undefined);
  if (!sid || !draft) return null;
  const references = draft.references?.length
    ? draft.references
    : (draft.reference ? [draft.reference] : []);
  if (!references.length && !draft.pending) return null;

  return (
    <TooltipProvider delayDuration={300}>
      <div className="flex flex-wrap items-center gap-2 py-0.5" aria-label="已引用地图">
        {references.map((selection) => {
          const count = selection?.packet?.feature_count ?? 0;
          let Icon = Globe;
          let typeLabel = '地图';
          if (count > 1) {
            Icon = Layers;
            typeLabel = '多要素';
          } else if (selection.geomType === 'Polygon' || selection.geomType === 'MultiPolygon') {
            Icon = Hexagon;
            typeLabel = '多边形';
          } else if (selection.geomType === 'LineString' || selection.geomType === 'MultiLineString') {
            Icon = Spline;
            typeLabel = '折线';
          } else if (selection.geomType === 'Point' || selection.geomType === 'MultiPoint') {
            Icon = MapPin;
            typeLabel = '标点';
          }

          return (
            <Tooltip key={selection.packet.reference.packet_id}>
              <TooltipTrigger asChild>
                <div
                  data-map-reference={selection.packet.reference.packet_id}
                  className="group inline-flex items-center gap-1.5 rounded-full border border-primary/20 bg-primary/5 px-2.5 py-1 text-xs text-foreground transition-colors hover:bg-primary/10 select-none cursor-pointer"
                  onClick={() => useWorkbenchStore.getState().setActiveTab('map')}
                >
                  <Icon className="h-3.5 w-3.5 shrink-0 text-primary" />
                  <span className="font-semibold text-primary">{typeLabel}</span>
                  <span className="text-muted-foreground">·</span>
                  <span className="max-w-[280px] truncate text-foreground font-medium">
                    {mapSummary(selection.packet)}
                  </span>
                  <Button
                    size="icon-xs"
                    variant="ghost"
                    aria-label="取消引用地图"
                    className="ml-0.5 h-4 w-4 rounded-full p-0 text-muted-foreground hover:bg-destructive/15 hover:text-destructive transition-colors"
                    onClick={(e) => {
                      e.stopPropagation();
                      useMapStore.getState().removeReference(sid, selection.packet.reference.packet_id);
                    }}
                  >
                    <X className="h-3 w-3" />
                  </Button>
                </div>
              </TooltipTrigger>
              <TooltipContent side="top" className="max-w-xs text-xs">
                <p className="text-xs text-muted-foreground">点击在地图中查看或编辑</p>
              </TooltipContent>
            </Tooltip>
          );
        })}

        {draft.pending && (
          draft.creating ? (
            <div
              role="status"
              className="inline-flex items-center gap-1.5 rounded-full border bg-muted/60 px-2.5 py-1 text-xs text-muted-foreground select-none"
            >
              <Loader2 className="h-3 w-3 animate-spin text-primary" />
              <span>保存地图选区中…</span>
            </div>
          ) : (
            <div
              role="status"
              className="inline-flex items-center gap-1.5 rounded-full border border-destructive/30 bg-destructive/5 px-2.5 py-1 text-xs text-destructive"
            >
              <AlertCircle className="h-3 w-3 shrink-0" />
              <span className="max-w-[200px] truncate">
                {draft.error || '地图选区保存失败，请重试。'}
              </span>
              <Button
                size="sm"
                variant="ghost"
                className="h-5 px-1.5 text-xs text-destructive hover:bg-destructive/10"
                onClick={() => { void useMapStore.getState().quote(sid); }}
              >
                重试
              </Button>
              <Button
                size="icon-xs"
                variant="ghost"
                aria-label="取消"
                className="h-4 w-4 rounded-full p-0 text-destructive/70 hover:bg-destructive/15 hover:text-destructive"
                onClick={() => useMapStore.getState().discardPending(sid)}
              >
                <X className="h-3 w-3" />
              </Button>
            </div>
          )
        )}
      </div>
    </TooltipProvider>
  );
}
