import test from 'node:test';
import assert from 'node:assert/strict';
import { unified } from 'unified';
import remarkParse from 'remark-parse';
import remarkGfm from 'remark-gfm';
import { remarkSlideColors } from '../src/app/components/admin/surmons/slide-markdown.ts';
const processor=unified().use(remarkParse).use(remarkGfm).use(remarkSlideColors);
const parse=s=>processor.runSync(processor.parse(s));
const text=n=>n.value??(n.children||[]).map(text).join('');
const colored=n=>[...(n.data?.hName==='span'? [{text:text(n),className:n.data.hProperties.className}]:[]),...(n.children||[]).flatMap(colored)];

test('preserves exact letters while keeping the green word separate from adjacent yellow text',()=>{
 const tree=parse('【黃】聖殿【/黃】【綠色】καὶ（和）【/綠色】【黃】降臨【/黃】');
 assert.equal(text(tree),'聖殿καὶ（和）降臨');
 assert.deepEqual(colored(tree).map(x=>x.text),['聖殿','καὶ（和）','降臨']);
 assert.match(colored(tree)[1].className,/green/);
});

test('colors persist across Markdown emphasis and rows, with only fixed renderer attributes',()=>{
 const tree=parse('【黃】甲 **乙**\n丙【/黃】 白字');
 assert.equal(text(tree),'甲 乙\n丙 白字');
 for(const span of colored(tree))assert.match(span.className,/yellow/);
 assert.deepEqual(colored(parse('【紅 onmouseover=evil】文字【/紅 onmouseover=evil】')),[]);
 assert.equal(text(parse('`【黃】literal【/黃】`')),'【黃】literal【/黃】');
});
