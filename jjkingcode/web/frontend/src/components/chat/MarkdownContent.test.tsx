import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import { MarkdownContent, safeMarkdownUrl } from './MarkdownContent';

const literals = ["<class 'int'>", 'List<String>', '<root attr="x">value</root>', '&lt;literal&gt;'];
describe('actual React Markdown rendering', () => {
  for (const value of literals) for (const fenced of [false, true]) {
    it(`keeps ${fenced ? 'fenced' : 'inline'} code literal ${value}`, () => {
      const content = fenced ? `\`\`\`text\n${value}\n\`\`\`` : `\`${value}\``;
      const { container } = render(<MarkdownContent content={content} />);
      expect(container.querySelector('code')?.textContent).toBe(value + (fenced ? '\n' : ''));
      expect(!!container.querySelector('pre')).toBe(fenced);
    });
  }
  it('shows raw HTML/XML as text rather than dropping or executing it', () => {
    const source = "<class 'int'> List<String> <root>value</root>";
    const { container } = render(<MarkdownContent content={source} />);
    expect(container.textContent?.trim()).toBe(source);
    expect(container.querySelector('root')).toBeNull();
  });
  it('preserves normal GFM formatting', () => {
    const { container } = render(<MarkdownContent content={'# 标题\n\n**强调**\n\n- 条目\n\n|列|值|\n|---|---|\n|A|1|\n\n[安全](https://example.com)'} />);
    for (const selector of ['h1', 'strong', 'li', 'table', 'a[href="https://example.com"]']) expect(container.querySelector(selector)).not.toBeNull();
  });
  it('never creates active nodes at sampled streaming prefixes and syntax boundaries', () => {
    const attack = '<script>window.__xss=1</script>\n<img src="https://invalid.example/x" onerror="window.__xss=1">\n<iframe src="https://invalid.example/"></iframe>\n<svg onload="window.__xss=1"></svg>\n<style>body{display:none}</style>\n[bad](javascript:alert(1))\n[data](data:text/html,x)\n[encoded](java&#x73;cript:alert(1))\n![remote](https://invalid.example/image.png)';
    const view = render(<MarkdownContent content="" />);
    // Bound React/DOM work while still testing incomplete and completed HTML,
    // entities, links and the final payload. Do not relax the default timeout.
    const lengths = new Set([1, attack.length]);
    for (let length = 16; length < attack.length; length += 16) lengths.add(length);
    for (const match of attack.matchAll(/[<>;\n)]/g)) {
      lengths.add(match.index);
      lengths.add(match.index + 1);
    }
    for (const length of [...lengths].sort((a, b) => a - b)) {
      view.rerender(<MarkdownContent content={attack.slice(0, length)} />);
      expect(view.container.querySelector('script,img,iframe,svg,style,object,embed,form')).toBeNull();
      for (const element of view.container.querySelectorAll('*')) {
        expect([...element.attributes].some((attribute) => /^on/i.test(attribute.name))).toBe(false);
      }
      for (const link of view.container.querySelectorAll('a[href]')) {
        expect(['http:', 'https:', 'mailto:']).toContain(new URL(link.getAttribute('href')!, location.href).protocol);
      }
    }
  });
});

describe('same URL policy as the existing safe viewer', () => {
  for (const url of ['javascript:alert(1)', 'data:text/html,x', '//invalid.example/x', 'java\nscript:alert(1)', '\\\\invalid.example']) {
    it(`rejects ${JSON.stringify(url)}`, () => expect(safeMarkdownUrl(url)).toBe(''));
  }
  it('keeps safe relative links', () => expect(safeMarkdownUrl('/api/help')).toBe('/api/help'));
});
