export type CodeTokenKind = 'plain' | 'comment' | 'string' | 'keyword' | 'number' | 'operator';

export interface CodeToken {
  text: string;
  kind: CodeTokenKind;
}

const LANGUAGE_ALIASES: Record<string, string> = {
  sql: 'sql',
  sqlite: 'sql',
  postgres: 'sql',
  postgresql: 'sql',
  mysql: 'sql',
  py: 'python',
  python: 'python',
  python3: 'python',
  sh: 'bash',
  bash: 'bash',
  shell: 'bash',
  zsh: 'bash',
  json: 'json',
  jsonc: 'json',
  js: 'javascript',
  jsx: 'javascript',
  javascript: 'javascript',
  ts: 'typescript',
  tsx: 'typescript',
  typescript: 'typescript',
  yml: 'yaml',
  yaml: 'yaml',
};

const LANGUAGE_DISPLAY_LABELS: Record<string, string> = {
  sql: 'SQL',
  python: 'Python',
  bash: 'Bash',
  json: 'JSON',
  javascript: 'JavaScript',
  typescript: 'TypeScript',
  yaml: 'YAML',
  text: '纯文本',
  txt: '纯文本',
  markdown: 'Markdown',
  md: 'Markdown',
  csv: 'CSV',
  html: 'HTML',
  css: 'CSS',
};

const HIGHLIGHTABLE_LANGUAGES = new Set([
  'sql',
  'python',
  'bash',
  'json',
  'javascript',
  'typescript',
  'yaml',
]);

const SQL_KEYWORDS = new Set([
  'SELECT', 'FROM', 'WHERE', 'JOIN', 'LEFT', 'RIGHT', 'INNER', 'OUTER', 'FULL', 'CROSS',
  'ON', 'GROUP', 'BY', 'HAVING', 'ORDER', 'ASC', 'DESC', 'LIMIT', 'OFFSET', 'AS', 'AND',
  'OR', 'NOT', 'IN', 'IS', 'NULL', 'DISTINCT', 'COUNT', 'SUM', 'AVG', 'MIN', 'MAX',
  'CASE', 'WHEN', 'THEN', 'ELSE', 'END', 'INSERT', 'INTO', 'VALUES', 'UPDATE', 'SET',
  'DELETE', 'CREATE', 'ALTER', 'DROP', 'TABLE', 'INDEX', 'VIEW', 'WITH', 'UNION', 'ALL',
  'LIKE', 'ILIKE', 'BETWEEN', 'EXISTS', 'PRAGMA', 'EXPLAIN', 'TRUE', 'FALSE',
]);

const PYTHON_KEYWORDS = new Set([
  'False', 'None', 'True', 'and', 'as', 'assert', 'async', 'await', 'break', 'class',
  'continue', 'def', 'del', 'elif', 'else', 'except', 'finally', 'for', 'from', 'global',
  'if', 'import', 'in', 'is', 'lambda', 'nonlocal', 'not', 'or', 'pass', 'raise',
  'return', 'try', 'while', 'with', 'yield',
]);

const BASH_KEYWORDS = new Set([
  'if', 'then', 'else', 'elif', 'fi', 'for', 'in', 'do', 'done', 'while', 'until',
  'case', 'esac', 'function', 'return', 'export', 'local', 'readonly', 'unset',
  'true', 'false', 'echo', 'cd', 'ls', 'cat', 'grep', 'rg', 'python', 'pytest',
]);

const JS_TS_KEYWORDS = new Set([
  'async', 'await', 'break', 'case', 'catch', 'class', 'const', 'continue', 'default',
  'delete', 'do', 'else', 'enum', 'export', 'extends', 'false', 'finally', 'for',
  'from', 'function', 'if', 'implements', 'import', 'in', 'instanceof', 'interface',
  'let', 'new', 'null', 'of', 'private', 'protected', 'public', 'readonly', 'return',
  'static', 'super', 'switch', 'this', 'throw', 'true', 'try', 'type', 'typeof',
  'undefined', 'var', 'void', 'while', 'with', 'yield',
]);

const JSON_YAML_KEYWORDS = new Set(['true', 'false', 'null']);

const MAX_HIGHLIGHT_CHARS = 12_000;

export function normalizeCodeLanguage(className?: string): string | null {
  if (!className) return null;
  const match = className.match(/language-([a-z0-9_+-]+)/i);
  if (!match) return null;
  const raw = match[1].toLowerCase();
  return LANGUAGE_ALIASES[raw] ?? raw;
}

export function formatLanguageLabel(language: string | null): string {
  if (!language) return '代码';
  return LANGUAGE_DISPLAY_LABELS[language] ?? language.toUpperCase();
}

function isIdentStart(ch: string): boolean {
  return (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || ch === '_';
}

function isIdentChar(ch: string): boolean {
  return isIdentStart(ch) || (ch >= '0' && ch <= '9') || ch === '-';
}

function isDigit(ch: string): boolean {
  return ch >= '0' && ch <= '9';
}

function isKeyword(word: string, language: string): boolean {
  switch (language) {
    case 'sql':
      return SQL_KEYWORDS.has(word.toUpperCase());
    case 'python':
      return PYTHON_KEYWORDS.has(word);
    case 'bash':
      return BASH_KEYWORDS.has(word);
    case 'javascript':
    case 'typescript':
      return JS_TS_KEYWORDS.has(word);
    case 'json':
    case 'yaml':
      return JSON_YAML_KEYWORDS.has(word.toLowerCase());
    default:
      return false;
  }
}

function pushToken(tokens: CodeToken[], text: string, kind: CodeTokenKind): void {
  if (!text) return;
  const last = tokens[tokens.length - 1];
  if (last && last.kind === kind) {
    last.text += text;
  } else {
    tokens.push({ text, kind });
  }
}

function scanString(code: string, start: number, quote: string, language: string): number {
  const len = code.length;
  // Python triple quotes
  if (language === 'python' && code.slice(start, start + 3) === quote.repeat(3)) {
    const closeIdx = code.indexOf(quote.repeat(3), start + 3);
    return closeIdx === -1 ? len : closeIdx + 3;
  }
  let i = start + 1;
  while (i < len) {
    const ch = code[i];
    if (language === 'sql' && ch === quote && code[i + 1] === quote) {
      i += 2;
      continue;
    }
    if (ch === '\\' && i + 1 < len) {
      i += 2;
      continue;
    }
    if (ch === quote) {
      return i + 1;
    }
    if (ch === '\n' && quote !== '`') {
      return i;
    }
    i += 1;
  }
  return len;
}

export function tokenizeCode(code: string, language: string | null): CodeToken[] {
  if (!code) return [];
  if (!language || code.length > MAX_HIGHLIGHT_CHARS || !HIGHLIGHTABLE_LANGUAGES.has(language)) {
    return [{ text: code, kind: 'plain' }];
  }

  const tokens: CodeToken[] = [];
  const len = code.length;
  let i = 0;

  while (i < len) {
    const ch = code[i];
    const next = code[i + 1];

    // Comments
    if (language === 'sql' && ch === '-' && next === '-') {
      const nl = code.indexOf('\n', i);
      const end = nl === -1 ? len : nl;
      pushToken(tokens, code.slice(i, end), 'comment');
      i = end;
      continue;
    }
    if ((language === 'python' || language === 'bash' || language === 'yaml') && ch === '#') {
      const nl = code.indexOf('\n', i);
      const end = nl === -1 ? len : nl;
      pushToken(tokens, code.slice(i, end), 'comment');
      i = end;
      continue;
    }
    if ((language === 'javascript' || language === 'typescript' || language === 'json') && ch === '/' && next === '/') {
      const nl = code.indexOf('\n', i);
      const end = nl === -1 ? len : nl;
      pushToken(tokens, code.slice(i, end), 'comment');
      i = end;
      continue;
    }
    if ((language === 'sql' || language === 'javascript' || language === 'typescript' || language === 'json') && ch === '/' && next === '*') {
      const close = code.indexOf('*/', i + 2);
      const end = close === -1 ? len : close + 2;
      pushToken(tokens, code.slice(i, end), 'comment');
      i = end;
      continue;
    }

    // Strings (Note: in SQL double quotes are quoted identifiers like "QWZ_Cell底图", keep only single quotes as strings in SQL; in other languages support both)
    if (
      ch === "'" ||
      (ch === '"' && language !== 'sql') ||
      (ch === '`' && (language === 'javascript' || language === 'typescript' || language === 'bash'))
    ) {
      const end = scanString(code, i, ch, language);
      pushToken(tokens, code.slice(i, end), 'string');
      i = end;
      continue;
    }

    // Numbers (must not immediately follow identifier char so V1D1N1 stays plain)
    if (isDigit(ch) && (i === 0 || !isIdentChar(code[i - 1]))) {
      let j = i + 1;
      while (j < len && isDigit(code[j])) j += 1;
      if (code[j] === '.' && j + 1 < len && isDigit(code[j + 1])) {
        j += 2;
        while (j < len && isDigit(code[j])) j += 1;
      }
      if ((code[j] === 'e' || code[j] === 'E') && j + 1 < len) {
        let exp = j + 1;
        if (code[exp] === '+' || code[exp] === '-') exp += 1;
        if (exp < len && isDigit(code[exp])) {
          j = exp + 1;
          while (j < len && isDigit(code[j])) j += 1;
        }
      }
      // If followed by letter/underscore, it's an alphanumeric token like 10m -> keep plain
      if (j < len && isIdentStart(code[j])) {
        while (j < len && isIdentChar(code[j])) j += 1;
        pushToken(tokens, code.slice(i, j), 'plain');
      } else {
        pushToken(tokens, code.slice(i, j), 'number');
      }
      i = j;
      continue;
    }

    // Identifiers / Keywords
    if (isIdentStart(ch)) {
      let j = i + 1;
      while (j < len && (isIdentStart(code[j]) || isDigit(code[j]))) j += 1;
      const word = code.slice(i, j);
      pushToken(tokens, word, isKeyword(word, language) ? 'keyword' : 'plain');
      i = j;
      continue;
    }

    // Multi-char & single-char operators
    const two = code.slice(i, i + 2);
    if (two === '!=' || two === '<>' || two === '<=' || two === '>=' || two === '=>' || two === '->' || two === '&&' || two === '||') {
      pushToken(tokens, two, 'operator');
      i += 2;
      continue;
    }
    if (ch === '=' || ch === '|') {
      pushToken(tokens, ch, 'operator');
      i += 1;
      continue;
    }

    // Plain character (merged into previous plain token)
    pushToken(tokens, ch, 'plain');
    i += 1;
  }

  return tokens;
}
