import { memo } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

const REMARK_PLUGINS = [remarkGfm];
const MARKDOWN_COMPONENTS: Components = {
  a: ({ href, children }) => <a href={href || undefined} target="_blank" rel="noopener noreferrer">{children}</a>,
  img: ({ alt }) => <span className="text-muted-foreground">[图片：{alt || '请在工作台查看'}]</span>,
};

export function safeMarkdownUrl(value: string): string {
  const text = value.trim();
  if (/[\u0000- \u007f]/.test(text) || text.startsWith('//') || text.includes('\\')) return '';
  try {
    const parsed = new URL(text, window.location.href);
    return ['http:', 'https:', 'mailto:'].includes(parsed.protocol) ? text : '';
  } catch { return ''; }
}

export const MarkdownContent = memo(function MarkdownContent({ content }: { content: string }) {
  return <div className="markdown-content min-w-0">
    <ReactMarkdown remarkPlugins={REMARK_PLUGINS} skipHtml={false} urlTransform={safeMarkdownUrl}
      components={MARKDOWN_COMPONENTS}>{content}</ReactMarkdown>
  </div>;
});
