import { Download, Eye } from 'lucide-react';
import publicationSchema from '@/generated/artifact-publication.schema.json';
import requestSchema from '@/generated/artifact-publication-request.schema.json';
import type { ArtifactPublication, PublicationItem, PublicationRequest } from '@/generated/protocol';
import { compileLazy } from '@/lib/ajv';
import type { ToolCallItem } from '@/store/useChatStore';
import { useWorkbenchStore } from '@/store/useWorkbenchStore';
import { Button } from '@/components/ui/button';

const validatePublication = compileLazy<ArtifactPublication>(publicationSchema);
const validateRequest = compileLazy<PublicationRequest>(requestSchema);
type Receipt = ArtifactPublication['artifacts'][number];
type PublicationView = {
  request: PublicationRequest & { items: NonNullable<PublicationRequest['items']> };
  result: ArtifactPublication;
};

export function publicationBatch(tool: ToolCallItem): PublicationView | null {
  if (tool.name !== 'PublishArtifact' || !['done', 'error'].includes(tool.status)) return null;
  try {
    const result: unknown = JSON.parse(tool.result);
    const request: unknown = tool.inputs;
    if (!validatePublication(result) || !validateRequest(request) || !Array.isArray(request.items)
        || request.file_path != null) return null;
    const indices = [...result.artifacts, ...result.errors].map((item) => item.index);
    if (indices.length !== request.items.length || new Set(indices).size !== indices.length
        || indices.some((index) => index >= request.items!.length)) return null;
    const status = result.artifacts.length && result.errors.length ? 'partial' : result.artifacts.length ? 'published' : 'error';
    if (result.status !== status) return null;
    return { request: { ...request, items: request.items }, result };
  } catch { return null; }
}

function itemTitle(item: PublicationItem) {
  return item.title?.trim() || item.file_path.split('/').at(-1)?.trim() || '结果文件';
}

export function ArtifactResultList({ publication }: { publication: PublicationView }) {
  const { request, result } = publication;
  const groups = new Map<string, Receipt[]>();
  for (const item of request.items) groups.set(item.group?.trim() ?? '', []);
  for (const artifact of result.artifacts) groups.get(request.items[artifact.index].group?.trim() ?? '')!.push(artifact);
  return <section className="min-w-0 space-y-3 border-t p-3" aria-label="结果文件">
    <h3 className="break-words text-sm font-semibold">{request.title?.trim() || '结果文件'}</h3>
    <p className="text-xs text-muted-foreground" role="status">已生成 {result.artifacts.length} 个文件{result.errors.length ? `，${result.errors.length} 个失败` : ''}。</p>
    {[...groups].filter(([, artifacts]) => artifacts.length).map(([group, artifacts]) => <section key={group} className="space-y-2">
      {group && <h4 className="break-words text-xs font-semibold text-muted-foreground">{group}</h4>}
      {artifacts.map((artifact) => {
        const item = request.items[artifact.index];
        const title = itemTitle(item);
        return <div key={artifact.index} className="flex min-w-0 flex-wrap items-center gap-2 rounded-md border p-2">
          <span className="min-w-0 flex-1 break-words text-sm">{title}</span>
          <div className="flex flex-wrap gap-1">
            {artifact.actions.includes('preview') && <Button size="sm" variant="outline" aria-label={`预览：${title}`}
              onClick={() => useWorkbenchStore.getState().openArtifact(artifact.id)}><Eye />预览</Button>}
            {artifact.actions.includes('download') && <Button asChild size="sm" variant="outline">
              <a href={`/api/artifacts/${encodeURIComponent(artifact.id)}/download`} download aria-label={`下载：${title}`}><Download />下载</a>
            </Button>}
          </div>
          {item.actions?.includes('preview') && !artifact.actions.includes('preview')
            && <p className="w-full text-xs text-muted-foreground">该格式请下载查看。</p>}
        </div>;
      })}
    </section>)}
    {result.errors.length > 0 && <section className="space-y-1 text-xs" aria-label="失败文件">
      {result.errors.map((error) => <p key={error.index} className="break-words text-destructive">
        {itemTitle(request.items[error.index])}：{error.code}，请检查文件后重试。
      </p>)}
    </section>}
  </section>;
}
