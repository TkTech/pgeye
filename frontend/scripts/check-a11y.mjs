#!/usr/bin/env node
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, dirname, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(root, 'src');

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) {
      if (name !== 'generated' && name !== 'node_modules') walk(full, out);
    } else if (/\.tsx$/.test(name)) out.push(full);
  }
  return out;
}

function openingTag(src, from) {
  let depth = 0;
  for (let i = from; i < src.length; i++) {
    const ch = src[i];
    if (ch === '{') depth++;
    else if (ch === '}') depth--;
    else if (ch === '>' && depth === 0) return src.slice(from, i + 1);
  }
  return src.slice(from, from + 400);
}

const lineOf = (src, idx) => src.slice(0, idx).split('\n').length;
const findings = [];
const add = (kind, file, src, idx, detail) =>
  findings.push({ kind, file: relative(root, file), line: lineOf(src, idx), detail });

const NAMED = /aria-label=|aria-labelledby=|aria-hidden="true"|role="presentation"/;

for (const file of walk(SRC)) {
  const src = readFileSync(file, 'utf8');

  for (const m of src.matchAll(/<th(?=[\s>])/g)) {
    const tag = openingTag(src, m.index);
    if (!/\bscope=/.test(tag)) add('th-scope', file, src, m.index, tag.replace(/\s+/g, ' ').slice(0, 70));
  }

  for (const m of src.matchAll(/<table(?=[\s>])/g)) {
    const tag = openingTag(src, m.index);
    const after = src.slice(m.index, m.index + 1200);
    if (!/aria-label/.test(tag) && !/<caption/.test(after)) {
      add('table-name', file, src, m.index, tag.replace(/\s+/g, ' ').slice(0, 70));
    }
  }

  for (const m of src.matchAll(/<(span|div|td|tr|li)(?=[\s])/g)) {
    const tag = openingTag(src, m.index);
    if (!/\bonClick=/.test(tag)) continue;
    if (/\brole=/.test(tag) && /\btabIndex=/.test(tag) && /\bonKeyDown=|\bonKeyUp=/.test(tag)) continue;
    add('click-handler', file, src, m.index, `<${m[1]}> ${tag.replace(/\s+/g, ' ').slice(0, 60)}`);
  }

  for (const m of src.matchAll(/<(input|select|textarea)(?=[\s>])/g)) {
    const tag = openingTag(src, m.index);
    if (/type="(hidden|checkbox|radio)"/.test(tag)) continue; // checkbox/radio: usually wrapped in <label>
    if (NAMED.test(tag)) continue;
    if (/\bid=\{?["'{]/.test(tag)) {
      const id = tag.match(/\bid="([^"]+)"/)?.[1];
      if (id && new RegExp(`htmlFor="${id}"`).test(src)) continue;
      if (!id) continue; // dynamic id, assume paired
    }
    add('input-label', file, src, m.index, tag.replace(/\s+/g, ' ').slice(0, 70));
  }
}

const byKind = new Map();
for (const f of findings) byKind.set(f.kind, [...(byKind.get(f.kind) ?? []), f]);

if (!findings.length) {
  console.log('a11y ok: no unnamed tables, unscoped headers, div-buttons, or unlabelled inputs.');
  process.exit(0);
}

for (const [kind, list] of [...byKind].sort((a, b) => b[1].length - a[1].length)) {
  console.error(`\n${kind} - ${list.length}`);
  for (const f of list) console.error(`  ${f.file}:${f.line}  ${f.detail}`);
}
console.error(`\n${findings.length} finding(s).`);
process.exit(1);
