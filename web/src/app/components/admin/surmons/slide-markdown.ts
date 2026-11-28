import type { Root, Nodes, Parent, Text } from "mdast";

const colors: Record<string, string> = {
  黃: "bg-yellow-100 text-yellow-950 decoration-yellow-500",
  綠: "bg-green-100 text-green-950 decoration-green-500",
  淺藍: "bg-sky-100 text-sky-950 decoration-sky-500",
  藍: "bg-blue-100 text-blue-950 decoration-blue-500",
  紅: "bg-red-100 text-red-950 decoration-red-500",
  紫: "bg-purple-100 text-purple-950 decoration-purple-500",
  橙: "bg-orange-100 text-orange-950 decoration-orange-500",
  粉紅: "bg-pink-100 text-pink-950 decoration-pink-500",
  灰: "bg-stone-100 text-stone-950 decoration-stone-500",
  白: "bg-white text-stone-950 decoration-stone-500",
  黑: "bg-stone-200 text-black decoration-black",
};

// Model output remains Markdown data: only fixed color tokens become safe spans.
export function remarkSlideColors() {
  return (root: Root) => {
    const stack: string[] = [];
    const walk = (node: Nodes) => {
      if (node.type === "code" || node.type === "inlineCode" || !("children" in node)) return;
      const parent = node as Parent;
      const result: Nodes[] = [];
      for (const child of parent.children) {
        if (child.type !== "text") { walk(child); result.push(child); continue; }
        const append = (text: string) => {
          if (!text) return;
          const value: Text = { type: "text", value: text };
          const color = stack.at(-1);
          result.push(color ? { type: "strong", children: [value], data: {
            hName: "span", hProperties: { className: `rounded px-0.5 font-normal underline ${colors[color]}` },
          } } : value);
        };
        let cursor = 0;
        for (const match of child.value.matchAll(/【(\/?)(黃|綠|淺藍|藍|紅|白|紫|橙|粉紅|灰|黑)(?:色)?】/g)) {
          append(child.value.slice(cursor, match.index));
          if (match[1]) { if (stack.at(-1) === match[2]) stack.pop(); else append(match[0]); }
          else stack.push(match[2]);
          cursor = match.index! + match[0].length;
        }
        append(child.value.slice(cursor));
      }
      parent.children = result as Parent["children"];
    };
    walk(root);
  };
}
