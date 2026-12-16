/**
 * File: components/chat/UserMessageText.tsx
 * Mô tả: Component hiển thị tin nhắn của người dùng dưới dạng văn bản thuần kết hợp công thức toán KaTeX.
 * Tránh dùng ReactMarkdown cho tin nhắn người dùng để các ký tự như "-", "+", "*", ">", "#", "1.", "---", "_"
 * không bị Markdown parse thành danh sách rỗng, trích dẫn, đường kẻ ngang hay chữ nghiêng.
 */
"use client";

import { Fragment, useMemo } from "react";
import katex from "katex";
import { parseMathSegments } from "@/lib/latex";
import { cn } from "@/lib/utils";

interface UserMessageTextProps {
  content: string;
  className?: string;
}

export function UserMessageText({ content, className }: UserMessageTextProps) {
  const renderedSegments = useMemo(() => {
    const segments = parseMathSegments(content);
    return segments.map((seg) => {
      if (seg.type === "text") {
        return { ...seg, html: null };
      }
      try {
        const html = katex.renderToString(seg.value, {
          displayMode: Boolean(seg.display),
          strict: false,
          throwOnError: false,
        });
        return { ...seg, html };
      } catch {
        return { ...seg, html: null };
      }
    });
  }, [content]);

  return (
    <div className={cn("whitespace-pre-wrap break-words", className)}>
      {renderedSegments.map((seg, idx) => {
        if (seg.type === "text" || seg.html === null) {
          return <Fragment key={idx}>{seg.value}</Fragment>;
        }
        if (seg.display) {
          return (
            <div
              key={idx}
              className="my-1 overflow-x-auto"
              dangerouslySetInnerHTML={{ __html: seg.html }}
            />
          );
        }
        return (
          <span
            key={idx}
            dangerouslySetInnerHTML={{ __html: seg.html }}
          />
        );
      })}
    </div>
  );
}
