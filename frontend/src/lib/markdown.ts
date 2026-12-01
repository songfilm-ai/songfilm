// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure, XSS-safe Markdown parser for AI Co-Director replies and QC reports.
 *
 * It returns a small AST (rendered by `SimpleMarkdown.tsx` without `dangerouslySetInnerHTML`).
 *
 * Supported subset:
 * - Fenced code blocks (```), contents kept verbatim
 * - Headings (# through ###)
 * - GFM pipe tables (1+ columns)
 * - Blockquotes (> ...)
 * - Unordered (- / *) and ordered (1. ) lists
 * - Inline **bold**, *italic*, and `code` (bold/italic may nest other inline styles)
 *
 * Deliberately NOT supported (rendered as plain text): raw HTML, images, links, nested lists,
 * `_underscore_` emphasis, and bold text that itself contains a `*`.
 */

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "bold"; children: Inline[] }
  | { kind: "italic"; children: Inline[] }
  | { kind: "code"; text: string };

export type Block =
  | { kind: "paragraph"; children: Inline[] }
  | { kind: "heading"; level: 1 | 2 | 3; children: Inline[] }
  | { kind: "code"; text: string }
  | { kind: "quote"; children: Inline[] }
  | { kind: "ul"; items: Inline[][] }
  | { kind: "ol"; items: Inline[][] }
  | { kind: "table"; headers: Inline[][]; rows: Inline[][][] };

// Bold first, then italic (opening/closing star must touch non-space text so "5 * 3 * 2"
// stays literal), then code.
const INLINE_PATTERN = /(\*\*[^*]+\*\*|\*[^\s*](?:[^*\n]*[^\s*])?\*|`[^`]+`)/g;

export function parseInline(text: string): Inline[] {
  const parts: Inline[] = [];
  let lastIndex = 0;
  for (const match of text.matchAll(INLINE_PATTERN)) {
    const token = match[0];
    const index = match.index ?? 0;
    if (index > lastIndex) {
      parts.push({ kind: "text", text: text.slice(lastIndex, index) });
    }
    if (token.startsWith("**")) {
      parts.push({ kind: "bold", children: parseInline(token.slice(2, -2)) });
    } else if (token.startsWith("*")) {
      parts.push({ kind: "italic", children: parseInline(token.slice(1, -1)) });
    } else {
      parts.push({ kind: "code", text: token.slice(1, -1) });
    }
    lastIndex = index + token.length;
  }
  if (lastIndex < text.length) {
    parts.push({ kind: "text", text: text.slice(lastIndex) });
  }
  return parts;
}

function isTableSeparator(line: string): boolean {
  return /^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$/.test(line.trim());
}

function splitTableRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((cell) => cell.trim());
}

const BULLET = /^[-*]\s+/;
const ORDERED = /^\d+\.\s+/;

function parseHeading(trimmed: string): { level: 1 | 2 | 3; text: string } | null {
  let hashes = 0;
  while (hashes < 3 && trimmed.charCodeAt(hashes) === 35 /* "#" */) {
    hashes += 1;
  }
  if (hashes === 0) return null;
  let idx = hashes;
  while (idx < trimmed.length && /\s/.test(trimmed[idx])) {
    idx += 1;
  }
  if (idx === hashes || idx >= trimmed.length) return null;
  const text = trimmed.slice(idx);
  if (/[\r\n\u2028\u2029]/.test(text)) return null;
  return { level: hashes as 1 | 2 | 3, text };
}

function collectList(lines: string[], start: number, marker: RegExp): [Inline[][], number] {
  const items: Inline[][] = [];
  let i = start;
  while (i < lines.length && marker.test(lines[i].trim())) {
    items.push(parseInline(lines[i].trim().replace(marker, "")));
    i += 1;
  }
  return [items, i];
}

export function parseMarkdown(content: string): Block[] {
  const lines = content.split(/\r?\n/);
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Fenced code block (checked first so its contents are never parsed as Markdown).
    if (trimmed.startsWith("```")) {
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i += 1;
      }
      i += 1; // closing fence (or end of input when unterminated)
      blocks.push({ kind: "code", text: codeLines.join("\n") });
      continue;
    }

    if (trimmed.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(trimmed).map(parseInline);
      i += 2;
      const rows: Inline[][][] = [];
      while (i < lines.length && lines[i].trim().includes("|")) {
        rows.push(splitTableRow(lines[i]).map(parseInline));
        i += 1;
      }
      blocks.push({ kind: "table", headers, rows });
      continue;
    }

    const heading = parseHeading(trimmed);
    if (heading) {
      blocks.push({
        kind: "heading",
        level: heading.level,
        children: parseInline(heading.text),
      });
      i += 1;
      continue;
    }

    if (trimmed.startsWith("> ")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith("> ")) {
        quoteLines.push(lines[i].trim().slice(2));
        i += 1;
      }
      blocks.push({ kind: "quote", children: parseInline(quoteLines.join(" ")) });
      continue;
    }

    if (BULLET.test(trimmed)) {
      const [items, next] = collectList(lines, i, BULLET);
      blocks.push({ kind: "ul", items });
      i = next;
      continue;
    }

    if (ORDERED.test(trimmed)) {
      const [items, next] = collectList(lines, i, ORDERED);
      blocks.push({ kind: "ol", items });
      i = next;
      continue;
    }

    blocks.push({ kind: "paragraph", children: parseInline(trimmed) });
    i += 1;
  }

  return blocks;
}
