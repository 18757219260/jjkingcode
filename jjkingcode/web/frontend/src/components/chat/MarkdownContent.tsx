import { memo } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

export function safeMarkdownUrl(value: string): string {
  const text = value.trim();
  if (/[\u0000- \u007f]/.test(text) || text.startsWith('//') || text.includes('\\')) return '';
  try {
    const parsed = new URL(text, window.location.href);
    return ['http:', 'https:', 'mailto:'].includes(parsed.protocol) ? text : '';
  } catch { return ''; }
}

export const MarkdownContent = memo(function MarkdownContent({ content }: { content: string }) {
  return <div className="markdown-content min-w-0 text-sm">
    <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml={false} urlTransform={safeMarkdownUrl}
      components={{
        a: ({ href, children }) => <a href={href || undefined} target="_blank" rel="noopener noreferrer">{children}</a>,
        img: ({ alt }) => <span className="text-muted-foreground">[图片：{alt || '请在附件或工件工作区查看'}]</span>,
      }}>{content}</ReactMarkdown>
  </div>;
});
