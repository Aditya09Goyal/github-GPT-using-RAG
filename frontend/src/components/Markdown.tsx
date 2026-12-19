import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import CodeBlock from "./CodeBlock";
import { tidyCitations } from "../lib/citations";

// Answers are written by an LLM that has read files from someone else's repo — a README can try to make it
// output links or images ("prompt injection"). An image would be fetched automatically and could leak data
// in its URL, so images are never loaded. Links stay clickable only when they point to GitHub; anything else
// is shown as plain text with its address visible, so nothing is opened by surprise.
const TRUSTED_HOSTS = new Set(["github.com", "www.github.com", "raw.githubusercontent.com", "gist.github.com"]);

export function isTrustedLink(href: string | undefined): boolean {
  if (!href) return false;
  if (href.startsWith("#")) return true;
  try {
    const u = new URL(href);
    return u.protocol === "https:" && TRUSTED_HOSTS.has(u.hostname);
  } catch {
    return false;
  }
}

export default function Markdown({ text }: { text: string }) {
  return (
    <div className="prose prose-sm max-w-none text-[14.5px] dark:prose-invert prose-p:leading-7 prose-li:my-1 prose-li:leading-7 prose-headings:font-semibold prose-headings:tracking-tight prose-strong:text-text prose-pre:p-0 prose-code:before:content-none prose-code:after:content-none prose-a:text-accent prose-a:underline-offset-4 prose-th:px-3 prose-th:py-2 prose-td:px-3 prose-td:py-2 prose-th:bg-accent-soft prose-hr:border-line">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          pre: ({ children }) => <>{children}</>,
          code: ({ className, children }) => {
            const lang = /language-([\w-]+)/.exec(className ?? "")?.[1];
            const code = String(children).replace(/\n$/, "");
            if (!lang && !code.includes("\n")) {
              return <code className="rounded-md border border-line/70 bg-accent-soft/70 px-1.5 py-0.5 font-mono text-[0.84em] font-medium text-accent">{children}</code>;
            }
            return <CodeBlock code={code} lang={lang} />;
          },
          table: ({ children }) => (
            <div className="scroll-thin surface my-3 overflow-x-auto !rounded-xl">
              <table className="my-0 w-full">{children}</table>
            </div>
          ),
          a: ({ href, children }) =>
            isTrustedLink(href) ? (
              <a href={href} target="_blank" rel="noopener noreferrer nofollow">
                {children}
              </a>
            ) : (
              <span title="Link not opened: it doesn't point to GitHub">
                {children}
                {href && String(children) !== href ? <span className="text-muted"> ({href})</span> : null}
              </span>
            ),
          img: ({ alt }) => <span className="text-muted">[image not shown{alt ? `: ${alt}` : ""}]</span>,
        }}
      >
        {tidyCitations(text)}
      </ReactMarkdown>
    </div>
  );
}