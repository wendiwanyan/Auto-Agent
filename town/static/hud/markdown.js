/**
 * hud/markdown.js —— 对话亭用的简单 Markdown 渲染：代码块、行内代码、标题、列表（可嵌套）、引用、表格、粗体、斜体、删除线、链接。
 *
 * 安全：先整体转义，再在转义后的文字上做替换，所以模型输出里的 HTML 一律当文字显示；
 * 链接只认 http(s)，在新标签页打开。显示前先用 redact() 隐去 IP、user@host、Claude 网页版链接、webhook 和常见令牌。
 * 流式输出时代码块可能还没闭合，没闭合的也照代码块画。
 */

import { esc, redact } from './util.js';

const FENCE = /^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)\s*$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const HR = /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>\s?(.*)$/;
const ITEM = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/;
const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;

/** 行内：`代码`、**粗体**、*斜体*、~~删除~~、[文字](链接)。输入是原文，输出是安全的 HTML。 */
export function renderInline(text) {
  // split 带两个捕获组：[文字, 反引号, 代码, 文字, 反引号, 代码, …]
  const parts = String(text ?? '').split(/(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)/);
  let html = '';
  for (let i = 0; i < parts.length; i += 3) {
    html += inlineText(parts[i] ?? '');
    if (i + 2 < parts.length) html += `<code>${esc(parts[i + 2])}</code>`;
  }
  return html;
}

/** 指向本机的链接（127.x、localhost、::1，短写、十进制、十六进制、v4-mapped 都由 URL 规整）：点出去会带上配对 cookie，只显示文字。 */
export function isLocalUrl(url) {
  let host;
  try {
    host = new URL(String(url).replace(/&amp;/g, '&')).hostname.toLowerCase();
  } catch {
    return true;
  }
  host = host.replace(/^\[|\]$/g, '');
  return host === 'localhost' || host.endsWith('.localhost') || host === '0.0.0.0' || /^127\./.test(host)
    || host === '::1' || /^::ffff:(7f[0-9a-f]{2}:|127\.)/.test(host);
}

function inlineText(raw) {
  let s = esc(raw);
  s = s.replace(/\[([^\]\n]{1,300})\]\((https?:\/\/[^\s)]{1,500})\)/g, (m, label, url) => isLocalUrl(url) ? `${label}（本机链接已隐藏）` : `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`);
  s = s.replace(/\*\*(?=\S)([^\n]*?\S)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^\w])__(?=\S)([^\n]*?\S)__(?!\w)/g, '$1<strong>$2</strong>');
  s = s.replace(/~~(?=\S)([^~\n]*?\S)~~/g, '<del>$1</del>');
  s = s.replace(/(^|[^*\w])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![*\w])/g, '$1<em>$2</em>');
  return s;
}

function splitRow(line) {
  let t = line.trim();
  if (t.startsWith('|')) t = t.slice(1);
  if (t.endsWith('|') && !t.endsWith('\\|')) t = t.slice(0, -1);
  return t.split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'));
}

/** 整段 Markdown → 安全的 HTML。 */
export function renderMarkdown(src) {
  const lines = redact(String(src ?? '')).replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let para = [];
  const lists = []; // [{type, indent}]，最里层在最后

  const flushPara = () => {
    if (para.length) out.push(`<p>${para.map(renderInline).join('<br>')}</p>`);
    para = [];
  };
  const closeLists = (toIndent = -1) => {
    while (lists.length && lists[lists.length - 1].indent > toIndent) out.push(`</li></${lists.pop().type}>`);
  };
  const flushAll = () => {
    flushPara();
    closeLists();
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    const fence = line.match(FENCE);
    if (fence) {
      flushAll();
      const ch = fence[1][0] === '`' ? '`' : '~';
      const closer = new RegExp(`^\\s{0,3}${ch}{${fence[1].length},}\\s*$`);
      const body = [];
      while (i + 1 < lines.length && !closer.test(lines[i + 1])) body.push(lines[++i]);
      i++; // 跳过收尾的 ```（没有收尾时 i 已经越过最后一行）
      const lang = fence[2];
      out.push(`<pre class="md-code"${lang ? ` data-lang="${esc(lang)}"` : ''}><code>${esc(body.join('\n'))}</code></pre>`);
      continue;
    }

    if (!line.trim()) {
      flushPara();
      const next = lines.slice(i + 1).find((l) => l.trim());
      if (!next || !ITEM.test(next)) closeLists(); // 列表项之间的空行不打断列表
      continue;
    }

    const h = line.match(HEADING);
    if (h) {
      flushAll();
      const level = Math.min(6, h[1].length + 3); // 对话里的标题小一号：# → h4
      out.push(`<h${level} class="md-h">${renderInline(h[2])}</h${level}>`);
      continue;
    }

    if (HR.test(line)) {
      flushAll();
      out.push('<hr>');
      continue;
    }

    if (line.includes('|') && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1])) {
      flushAll();
      const head = splitRow(line);
      const aligns = splitRow(lines[i + 1]).map((c) => (c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : ''));
      const rows = [];
      i += 1;
      while (i + 1 < lines.length && lines[i + 1].includes('|') && lines[i + 1].trim()) rows.push(splitRow(lines[++i]));
      const cell = (tag, c, j) => `<${tag}${aligns[j] ? ` style="text-align:${aligns[j]}"` : ''}>${renderInline(c)}</${tag}>`;
      out.push(`<div class="md-table"><table><thead><tr>${head.map((c, j) => cell('th', c, j)).join('')}</tr></thead><tbody>${rows.map((r) => `<tr>${head.map((_, j) => cell('td', r[j] ?? '', j)).join('')}</tr>`).join('')}</tbody></table></div>`);
      continue;
    }

    const q = line.match(QUOTE);
    if (q) {
      flushAll();
      const body = [q[1]];
      while (i + 1 < lines.length && QUOTE.test(lines[i + 1])) body.push(lines[++i].match(QUOTE)[1]);
      out.push(`<blockquote>${body.map(renderInline).join('<br>')}</blockquote>`);
      continue;
    }

    const item = line.match(ITEM);
    if (item) {
      flushPara();
      const indent = item[1].replace(/\t/g, '    ').length;
      const type = /\d/.test(item[2]) ? 'ol' : 'ul';
      const start = type === 'ol' ? parseInt(item[2], 10) : 1;
      const open = `<${type}${type === 'ol' && start !== 1 ? ` start="${start}"` : ''}><li>`;
      closeLists(indent);
      const top = lists[lists.length - 1];
      if (!top || indent > top.indent) {
        out.push(open); // 新列表，或者嵌在当前列表项里
        lists.push({ type, indent });
      } else if (top.type !== type) {
        out.push(`</li></${lists.pop().type}>${open}`);
        lists.push({ type, indent });
      } else {
        out.push('</li><li>');
      }
      out.push(renderInline(item[3]));
      continue;
    }

    if (lists.length && /^\s+\S/.test(line)) { // 列表项的续行
      out.push(`<br>${renderInline(line.trim())}`);
      continue;
    }
    closeLists();
    para.push(line);
  }
  flushAll();
  return out.join('');
}
