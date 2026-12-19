import { useEffect, useState } from 'react';
import { History, Loader2, RotateCcw } from 'lucide-react';
import { apiRequest } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';

interface ParcelHistoryVersion {
  version_id: string;
  version_no: number;
  geom_area_mu: number;
  vertex_count: number;
  coord_source_grade?: string;
  change_source?: string;
  change_reason?: string | null;
  valid_from?: string | null;
  valid_to?: string | null;
}

interface ParcelHistoryLineage {
  lineage_id: string;
  relation_type: string;
}

interface ParcelInterchangeModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sid: string;
  plotId: string;
  parcelUid?: string | null;
  parcelName?: string | null;
  onReverted?: (info: { commitId?: string; versionNo: number; parcelName: string }) => void;
}

const SOURCE_LABELS: Record<string, string> = {
  import: '文件导入',
  map_draw: '地图绘制',
  web_wgs84_edit: '地图编辑',
  web_amap_edit: '高德底图微调',
  external_checkin: '外部导入更新',
  split: '田块拆分',
  merge: '田块合并',
  revert_to_survey: '恢复实测边界',
};

const RELATION_LABELS: Record<string, string> = {
  split: '由原田块拆分而来',
  merge: '由多块田合并而来',
};

function labelFor(map: Record<string, string>, raw: unknown): string {
  const key = String(raw ?? '').trim();
  return map[key] ?? (key || '边界更新');
}

function formatRecordTime(raw?: string | null): string {
  if (!raw) return '';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function ParcelInterchangeModal({
  open,
  onOpenChange,
  sid,
  plotId,
  parcelUid,
  parcelName,
  onReverted,
}: ParcelInterchangeModalProps) {
  const [loading, setLoading] = useState(false);
  const [revertingId, setRevertingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [historyData, setHistoryData] = useState<{
    versions: ParcelHistoryVersion[];
    lineage: ParcelHistoryLineage[];
  } | null>(null);

  useEffect(() => {
    if (!open || !plotId || !parcelUid) return;
    setLoading(true);
    setError(null);
    setRevertingId(null);
    void apiRequest<{
      versions: ParcelHistoryVersion[];
      lineage: ParcelHistoryLineage[];
    }>(`/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(parcelUid)}/history`)
      .then((res) => {
        const sorted = [...(res.versions ?? [])].sort((a, b) => Number(b.version_no) - Number(a.version_no));
        setHistoryData({ versions: sorted, lineage: res.lineage ?? [] });
      })
      .catch((cause) => setError(cause instanceof Error ? cause.message : '加载修改记录失败。'))
      .finally(() => setLoading(false));
  }, [open, plotId, parcelUid]);

  const handleRevertToVersion = async (v: ParcelHistoryVersion) => {
    if (!plotId || !parcelUid) return;
    setRevertingId(v.version_id);
    setError(null);
    try {
      const res = await apiRequest<{
        mode?: string;
        receipt?: { commit_id?: string };
        plan?: { blocking_reasons?: string[] };
      }>(
        `/api/agri/plots/${encodeURIComponent(plotId)}/parcels/${encodeURIComponent(parcelUid)}/revert-version`,
        {
          method: 'POST',
          body: JSON.stringify({
            session_id: sid,
            version_id: v.version_id,
            acknowledge_warnings: true,
          }),
        },
      );
      if (res.mode === 'preview' && res.plan?.blocking_reasons?.length) {
        throw new Error(res.plan.blocking_reasons.join('；'));
      }
      onReverted?.({
        commitId: res.receipt?.commit_id,
        versionNo: v.version_no,
        parcelName: parcelName || '该田块',
      });
      onOpenChange(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '恢复该版本失败。');
    } finally {
      setRevertingId(null);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md text-xs">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-1.5 font-serif text-base">
            <History className="size-4 text-agri" />
            修改记录 · {parcelName || '田块'}
          </DialogTitle>
          <DialogDescription className="text-xs">
            每次边界修改都会留存快照，可一键恢复到任意历史版本。
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-2.5">
          {loading && (
            <div className="flex items-center gap-1.5 py-4 text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" />
              正在加载修改记录…
            </div>
          )}
          {error && <p className="text-destructive">{error}</p>}
          {!loading && historyData && (
            <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
              {historyData.versions.map((v) => {
                const isCurrent = !v.valid_to;
                const timeStr = formatRecordTime(v.valid_from);
                const busy = revertingId === v.version_id;
                return (
                  <div
                    key={v.version_id}
                    className={`rounded-lg border p-2.5 text-xs ${
                      isCurrent ? 'border-agri/35 bg-agri/5' : 'border-border/75 bg-card'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium tabular-nums text-foreground">
                        第 {v.version_no} 版 · {Number(v.geom_area_mu).toFixed(2)} 亩
                      </span>
                      {isCurrent ? (
                        <span className="rounded bg-agri/12 px-1.5 py-0.5 text-[11px] font-medium text-agri">
                          当前
                        </span>
                      ) : (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-6 gap-1 px-2 text-[11px]"
                          disabled={revertingId !== null}
                          onClick={() => void handleRevertToVersion(v)}
                        >
                          {busy ? <Loader2 className="size-3 animate-spin" /> : <RotateCcw className="size-3" />}
                          恢复到此版
                        </Button>
                      )}
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-2.5 gap-y-0.5 text-[11px] text-muted-foreground tabular-nums">
                      <span>{v.change_reason || labelFor(SOURCE_LABELS, v.change_source)}</span>
                      <span>{v.vertex_count} 个顶点</span>
                      {timeStr && <span>{timeStr}</span>}
                    </div>
                  </div>
                );
              })}

              {historyData.lineage.length > 0 && (
                <div className="rounded-lg border border-border/70 bg-muted/25 px-2.5 py-2 text-[11px] text-muted-foreground">
                  {historyData.lineage.map((l) => (
                    <div key={l.lineage_id}>
                      来源：{labelFor(RELATION_LABELS, l.relation_type)}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
