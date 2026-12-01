// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import { parseMarkdown, type Block, type Inline } from "../lib/markdown";

function renderInlines(inlines: Inline[]): React.ReactNode[] {
  return inlines.map((node, idx) => {
    switch (node.kind) {
      case "text":
        return <React.Fragment key={idx}>{node.text}</React.Fragment>;
      case "bold":
        return (
          <strong key={idx} className="font-semibold text-[#F4EFE6]">
            {renderInlines(node.children)}
          </strong>
        );
      case "italic":
        return (
          <em key={idx} className="italic text-[#D8D1C6]">
            {renderInlines(node.children)}
          </em>
        );
      case "code":
        return (
          <code
            key={idx}
            className="px-1 py-0.5 rounded bg-[#26231F] text-[#2DD4BF] font-mono text-[11px]"
          >
            {node.text}
          </code>
        );
    }
  });
}

const HEADING_CLASS: Record<1 | 2 | 3, string> = {
  1: "text-sm font-bold text-[#F4EFE6] mt-2",
  2: "text-xs font-bold text-[#FFB394] mt-2",
  3: "text-xs font-semibold text-[#E6DFD3] mt-1.5",
};

function renderBlock(block: Block, idx: number): React.ReactNode {
  switch (block.kind) {
    case "code":
      return (
        <pre
          key={idx}
          className="p-2.5 my-1.5 rounded-lg bg-[#0D0C0A] border border-[#2E2B26] text-[11px] font-mono text-[#E6DFD3] overflow-x-auto"
        >
          <code>{block.text}</code>
        </pre>
      );
    case "table":
      return (
        <div key={idx} className="overflow-x-auto my-2 rounded-lg border border-[#2E2B26]">
          <table className="w-full text-left border-collapse text-[11px]">
            <thead>
              <tr className="bg-[#171613] border-b border-[#2E2B26] text-[#A8A095]">
                {block.headers.map((cell, cIdx) => (
                  <th key={cIdx} className="px-3 py-1.5 font-semibold whitespace-nowrap">
                    {renderInlines(cell)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, rIdx) => (
                <tr key={rIdx} className="border-b border-[#2E2B26]/70 last:border-b-0">
                  {block.headers.map((_, cIdx) => (
                    <td key={cIdx} className="px-3 py-1.5 text-[#E6DFD3]">
                      {renderInlines(row[cIdx] ?? [])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "heading":
      return (
        <div key={idx} className={HEADING_CLASS[block.level]}>
          {renderInlines(block.children)}
        </div>
      );
    case "quote":
      return (
        <blockquote
          key={idx}
          className="border-l-2 border-[#F0A500]/60 pl-3 py-0.5 text-[#F8C85C]/90 my-1"
        >
          {renderInlines(block.children)}
        </blockquote>
      );
    case "ul":
      return (
        <ul key={idx} className="list-disc pl-4 space-y-1 my-1">
          {block.items.map((item, iIdx) => (
            <li key={iIdx}>{renderInlines(item)}</li>
          ))}
        </ul>
      );
    case "ol":
      return (
        <ol key={idx} className="list-decimal pl-4 space-y-1 my-1">
          {block.items.map((item, iIdx) => (
            <li key={iIdx}>{renderInlines(item)}</li>
          ))}
        </ol>
      );
    case "paragraph":
      return (
        <p key={idx} className="my-1">
          {renderInlines(block.children)}
        </p>
      );
  }
}

/** XSS-safe Markdown view; see `lib/markdown.ts` for the supported subset. */
export const SimpleMarkdown: React.FC<{ content: string; className?: string }> = ({
  content,
  className = "",
}) => <div className={`space-y-1 ${className}`}>{parseMarkdown(content).map(renderBlock)}</div>;
