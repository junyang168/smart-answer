import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

type FormattingNode = {
  type: string;
  value?: string;
  tagName?: string;
  properties?: object;
  children?: FormattingNode[];
};

// OCR uses literal <sup>/<sub> for verse numbers and textual witnesses.
// Interpret only a plain-text pair; other raw HTML stays escaped by ReactMarkdown.
function inlineScriptFormatting() {
  return (tree: FormattingNode) => {
    function visit(parent: FormattingNode) {
      const nodes = parent.children;
      if (!nodes) return;
      for (let i = 0; i < nodes.length; i++) {
        const open = nodes[i];
        const tag = open.type === "raw" ? open.value?.match(/^<(sup|sub)>$/)?.[1] : undefined;
        const text = nodes[i + 1];
        const close = nodes[i + 2];
        if (tag && text?.type === "text" && close?.type === "raw" && close.value === `</${tag}>`) {
          nodes.splice(i, 3, { type: "element", tagName: tag, properties: {}, children: [text] });
        }
        visit(nodes[i]);
      }
    }
    visit(tree);
  };
}

export function ReferenceMarkdown({ children }: { children: string }) {
  return <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[inlineScriptFormatting]}>{children}</ReactMarkdown>;
}
