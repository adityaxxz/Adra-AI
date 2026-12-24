// Markdown -> HTML for chat replies. Replies quote repository code (untrusted), so every piece of text
// is escaped: an HTML tag in a reply is shown, never rendered, and only http(s) links become links.

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function inline(text: string): string {
  const spans: string[] = [];   // code spans are set aside so bold/italic rules never touch them
  const withoutCode = text.trim().replace(/`([^`]+)`/g, (_, code) => `\u0000${spans.push(code) - 1}\u0000`);
  return escapeHtml(withoutCode)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\s][^*]*?)\*/g, '$1<em>$2</em>')
    .replace(/~~(.+?)~~/g, '<del>$1</del>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/\u0000(\d+)\u0000/g, (_, n) => `<code>${escapeHtml(spans[Number(n)])}</code>`);
}

function codeBlock(lang: string, codeLines: string[]): string {
  return (
    `<div class="chat-code-block">` +
      `<div class="chat-code-header"><span>${escapeHtml(lang) || 'code'}</span><button type="button" class="chat-copy">Copy</button></div>` +
      `<pre><code>${escapeHtml(codeLines.join('\n'))}</code></pre>` +
    `</div>`
  );
}

const FENCE = /^(\s*)(`{3,}|~{3,})\s*([^`\s]*)/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const LIST_ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const QUOTE = /^\s{0,3}>\s?/;
const TABLE_DIVIDER = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

const indentOf = (line: string) => line.match(/^\s*/)![0].length;
const isBlank = (line: string) => line.trim() === '';
const isTableStart = (lines: string[], i: number) =>
  lines[i].includes('|') && i + 1 < lines.length && lines[i + 1].includes('-') && TABLE_DIVIDER.test(lines[i + 1]);

function startsBlock(lines: string[], i: number): boolean {
  const line = lines[i];
  return FENCE.test(line) || HEADING.test(line) || RULE.test(line) || LIST_ITEM.test(line) || QUOTE.test(line) || isTableStart(lines, i);
}

function tableCells(row: string): string[] {
  // Split on | except inside `code` or when escaped as \|
  const cells: string[] = [];
  let cell = '';
  let inCode = false;
  const text = row.trim().replace(/^\|/, '').replace(/\|$/, '');
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '\\' && text[i + 1] === '|') { cell += '|'; i++; continue; }
    if (ch === '`') inCode = !inCode;
    if (ch === '|' && !inCode) { cells.push(cell.trim()); cell = ''; continue; }
    cell += ch;
  }
  cells.push(cell.trim());
  return cells;
}

function table(rows: string[]): string {
  const align = tableCells(rows[1]).map((c) => (c.endsWith(':') ? (c.startsWith(':') ? 'center' : 'right') : ''));
  const cell = (tag: string, text: string, col: number) =>
    `<${tag}${align[col] ? ` style="text-align:${align[col]}"` : ''}>${inline(text)}</${tag}>`;
  const head = tableCells(rows[0]).map((c, col) => cell('th', c, col)).join('');
  const body = rows.slice(2).map((r) => `<tr>${tableCells(r).map((c, col) => cell('td', c, col)).join('')}</tr>`).join('');
  return `<div class="chat-table"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

/** A list starting at lines[start]. Returns its HTML and the index of the first line after it. */
function list(lines: string[], start: number): [string, number] {
  const first = lines[start].match(LIST_ITEM)!;
  const indent = first[1].length;
  const ordered = /\d/.test(first[2]);
  const items: string[][] = [];
  let i = start;

  while (i < lines.length) {
    const m = lines[i].match(LIST_ITEM);
    if (!m || m[1].length !== indent || /\d/.test(m[2]) !== ordered) break;
    // Lines under an item are indented to where its text starts (LLMs use 2 to 4 spaces); strip that much
    const textStart = m[0].length - m[3].length;
    const item = [m[3]];
    i++;
    while (i < lines.length) {
      const line = lines[i];
      if (isBlank(line)) {
        let next = i + 1;
        while (next < lines.length && isBlank(lines[next])) next++;
        if (next < lines.length && indentOf(lines[next]) > indent) {
          for (; i < next; i++) item.push('');
          continue;
        }
        break;   // a blank line then something not indented: the item ends (the list may go on)
      }
      if (indentOf(line) > indent) {
        item.push(line.slice(Math.min(indentOf(line), textStart)));
        i++;
      } else if (!startsBlock(lines, i)) {
        item.push(line);   // an unindented line straight after the text still belongs to it
        i++;
      } else {
        break;
      }
    }
    items.push(item);
    // Skip blank lines between items, but only if the list goes on after them
    let next = i;
    while (next < lines.length && isBlank(lines[next])) next++;
    const after = next < lines.length ? lines[next].match(LIST_ITEM) : null;
    if (after && after[1].length === indent && /\d/.test(after[2]) === ordered) i = next;
  }

  const startAttr = ordered && parseInt(first[2], 10) !== 1 ? ` start="${parseInt(first[2], 10)}"` : '';
  const tag = ordered ? 'ol' : 'ul';
  return [`<${tag}${startAttr}>${items.map((item) => `<li>${blocks(item)}</li>`).join('')}</${tag}>`, i];
}

function blocks(lines: string[]): string {
  const out: string[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (isBlank(line)) { i++; continue; }

    const fence = line.match(FENCE);
    if (fence) {
      // A fence inside a list item is indented, and so is its code: strip the fence's indent from each line
      const fenceIndent = fence[1].length;
      const code: string[] = [];
      i++;
      while (i < lines.length) {
        const trimmed = lines[i].trim();
        if (trimmed.startsWith(fence[2]) && /^[`~]+$/.test(trimmed)) { i++; break; }
        code.push(lines[i].slice(Math.min(indentOf(lines[i]), fenceIndent)));
        i++;
      }
      out.push(codeBlock(fence[3], code));   // an unclosed fence (reply cut off) still shows its code
      continue;
    }

    const heading = line.match(HEADING);
    if (heading) {
      const level = heading[1].length;
      out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      i++;
      continue;
    }

    if (RULE.test(line)) { out.push('<hr />'); i++; continue; }

    if (LIST_ITEM.test(line)) {
      const [html, next] = list(lines, i);
      out.push(html);
      i = next;
      continue;
    }

    if (QUOTE.test(line)) {
      const quoted: string[] = [];
      while (i < lines.length && QUOTE.test(lines[i])) quoted.push(lines[i++].replace(QUOTE, ''));
      out.push(`<blockquote>${blocks(quoted)}</blockquote>`);
      continue;
    }

    if (isTableStart(lines, i)) {
      const rows: string[] = [];
      while (i < lines.length && !isBlank(lines[i]) && lines[i].includes('|')) rows.push(lines[i++]);
      out.push(table(rows));
      continue;
    }

    // Paragraph: runs until a blank line or another block; its line breaks are kept
    const para: string[] = [];
    while (i < lines.length && !isBlank(lines[i]) && (para.length === 0 || !startsBlock(lines, i))) para.push(lines[i++]);
    out.push(`<p>${para.map(inline).join('<br />')}</p>`);
  }

  return out.join('');
}

/** `fileOf` finds the repository file a code span names; those become links (class file-link) that open it. */
export function renderMarkdown(content: string, fileOf?: (text: string) => string | null): string {
  const html = blocks(content.replace(/\r\n?/g, '\n').replace(/\t/g, '    ').split('\n'));
  if (!fileOf) return html;
  return html.replace(/(<pre>)?<code>([^<]*)<\/code>/g, (whole, block, text) => {
    const path = block ? null : fileOf(text);
    return path ? `<code class="file-link" role="button" tabindex="0" data-file="${escapeHtml(path)}" title="Open ${escapeHtml(path)}">${text}</code>` : whole;
  });
}

/** Matches "app.js", "./src/app.js" or "src/app.js:42" to a path in `paths`; a bare name only if one file has it. */
export function fileFinder(paths: string[]): (text: string) => string | null {
  const byPath = new Set(paths);
  const byName = new Map<string, string | null>();
  for (const path of paths) {
    const name = path.split('/').pop()!;
    byName.set(name, byName.has(name) ? null : path);
  }
  return text => {
    const wanted = text.trim().replace(/^\.?\//, '').replace(/:\d+(-\d+)?$/, '');
    return byPath.has(wanted) ? wanted : byName.get(wanted) ?? null;
  };
}
