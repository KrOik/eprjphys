import { readFileSync } from 'node:fs';
import { transform } from 'esbuild';
import { parse } from 'parse5';

/** @param {string} source @param {'css' | 'js'} loader */
async function compact(source, loader) {
  // Host entry points and OTA handlers are looked up by name.
  const result = await transform(source, {
    loader,
    charset: 'utf8',
    legalComments: 'none',
    minifyWhitespace: true,
    supported: { 'inline-script': false, 'inline-style': false },
  });
  return result.code.trimEnd();
}

/** @param {string} page */
async function compactPage(page) {
  const doc = parse(page, { sourceCodeLocationInfo: true });
  /** @type {Array<{start: number, end: number, loader: 'js' | 'css'}>} */
  const blocks = [];
  /** @param {import('parse5').DefaultTreeAdapterTypes.Node} node */
  function visit(node) {
    if ('tagName' in node && (node.tagName === 'style' || node.tagName === 'script')) {
      const type = node.attrs.find(attr => attr.name === 'type')?.value;
      if (type && !['text/css', 'text/javascript', 'application/javascript', 'module'].includes(type)) return;
      const loc = node.sourceCodeLocation;
      if (!loc?.startTag || !loc.endTag) throw Error('Unclosed inline script or style');
      blocks.push({ start: loc.startTag.endOffset, end: loc.endTag.startOffset,
        loader: node.tagName === 'style' ? 'css' : 'js' });
    }
    if ('childNodes' in node) node.childNodes.forEach(visit);
  }
  visit(doc);
  // Preserve text nodes, form values, template whitespace and attribute quoting verbatim.
  const parts = [];
  let offset = 0;
  for (const { start, end, loader } of blocks) {
    parts.push(page.slice(offset, start), await compact(page.slice(start, end), loader));
    offset = end;
  }
  return parts.join('') + page.slice(offset);
}

const source = readFileSync(0, 'utf8');
const loader = process.argv[2];
if (loader === 'html') process.stdout.write(await compactPage(source));
else if (loader === 'js' || loader === 'css') process.stdout.write(await compact(source, loader));
else throw Error('Expected js, css or html');
