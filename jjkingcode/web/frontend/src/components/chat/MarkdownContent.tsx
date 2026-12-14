import { Children, isValidElement, memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Check, Copy } from 'lucide-react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { formatLanguageLabel, normalizeCodeLanguage, tokenizeCode } from '@/lib/markdownCodeHighlight';

const REMARK_PLUGINS = [remarkGfm];

function extractNodeText(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractNodeText).join('');
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractNodeText(node.props.children);
  }
  return '';
}

function CodeBlock({ children }: { children?: ReactNode }) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
  }, []);

  const childArray = Children.toArray(children);
  const firstChild = childArray.length === 1 ? childArray[0] : null;
  const codeElement = isValidElement<{ className?: string; children?: ReactNode }>(firstChild) && firstChild.type === 'code'
    ? firstChild
    : null;

  const codeClassName = codeElement?.props.className;
  const rawText = codeElement ? extractNodeText(codeElement.props.children) : extractNodeText(children);
  const lang = normalizeCodeLanguage(codeClassName);
  const label = formatLanguageLabel(lang);
  const tokens = useMemo(() => tokenizeCode(rawText, lang), [rawText, lang]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(rawText.replace(/\n$/, ''));
      setCopied(true);
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="md-code-block">
      <div className="md-code-header">
        <span className="md-code-lang">{label}</span>
        <button
          type="button"
          className="md-copy-btn"
          aria-label="复制代码"
          title="复制代码"
          onClick={() => { void handleCopy(); }}
        >
          {copied ? (
            <>
              <Check className="size-3 text-agri" aria-hidden="true" />
              <span>已复制</span>
            </>
          ) : (
            <>
              <Copy className="size-3" aria-hidden="true" />
              <span>复制</span>
            </>
          )}
        </button>
      </div>
      <pre>
        {codeElement ? (
          <code className={codeClassName}>
            {tokens.map((tok, i) =>
              tok.kind === 'plain' ? tok.text : <span key={i} className={`md-tok-${tok.kind}`}>{tok.text}</span>
            )}
          </code>
        ) : (
          children
        )}
      </pre>
    </div>
  );
}

function MarkdownTable({ children }: { children?: ReactNode }) {
  const tableRef = useRef<HTMLTableElement>(null);
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
  }, []);

  const handleCopyTable = async () => {
    const table = tableRef.current;
    if (!table) return;
    const rows = Array.from(table.querySelectorAll('tr')).map((tr) =>
      Array.from(tr.querySelectorAll('th, td'))
        .map((cell) => (cell.textContent ?? '').replace(/\s+/g, ' ').trim())
        .join('\t'),
    );
    const tsv = rows.join('\n');
    try {
      await navigator.clipboard.writeText(tsv);
      setCopied(true);
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="md-table-block">
      <button
        type="button"
        className="md-table-copy-btn"
        aria-label={copied ? '已复制表格' : '复制表格'}
        title="复制表格（可直接粘贴到 Excel）"
        onClick={() => { void handleCopyTable(); }}
      >
        {copied ? (
          <Check className="size-3.5 text-agri" aria-hidden="true" />
        ) : (
          <Copy className="size-3.5" aria-hidden="true" />
        )}
        <span className="sr-only">{copied ? '已复制' : '复制表格'}</span>
      </button>
      <div className="md-table-scroll">
        <table ref={tableRef}>{children}</table>
      </div>
    </div>
  );
}

const MARKDOWN_COMPONENTS: Components = {
  a: ({ href, children }) => <a href={href || undefined} target="_blank" rel="noopener noreferrer">{children}</a>,
  img: ({ alt }) => <span className="text-muted-foreground">[图片：{alt || '请在工作台查看'}]</span>,
  hr: () => <hr className="md-hr" />,
  pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
  table: ({ children }) => <MarkdownTable>{children}</MarkdownTable>,
};

export function safeMarkdownUrl(value: string): string {
  const text = value.trim();
  if (/[\u0000- \u007f]/.test(text) || text.startsWith('//') || text.includes('\\')) return '';
  try {
    const parsed = new URL(text, window.location.href);
    return ['http:', 'https:', 'mailto:'].includes(parsed.protocol) ? text : '';
  } catch { return ''; }
}

export const MarkdownContent = memo(function MarkdownContent({
  content,
  compact = false,
}: {
  content: string;
  compact?: boolean;
}) {
  return (
    <div className={`markdown-content min-w-0${compact ? ' markdown-compact' : ''}`}>
      <ReactMarkdown remarkPlugins={REMARK_PLUGINS} skipHtml={false} urlTransform={safeMarkdownUrl}
        components={MARKDOWN_COMPONENTS}>{content}</ReactMarkdown>
    </div>
  );
});
