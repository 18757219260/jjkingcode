export function SafeHtmlFrame({ artifactId, contentUrl, title = '安全 HTML 报告' }: { artifactId: string; contentUrl?: string; title?: string }) {
  return <iframe title={title} src={contentUrl ?? `/api/artifacts/${encodeURIComponent(artifactId)}/content`}
    sandbox="" referrerPolicy="no-referrer" className="h-[65dvh] min-h-80 w-full rounded-lg border bg-white" />;
}
