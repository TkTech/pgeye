#!/usr/bin/env node
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, dirname, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(root, 'src');

const RULES = [
  {
    id: 'errText',
    pattern: /(?:const|function)\s+errText\b|instanceof ApiError\s*\?/g,
    use: '@/lib/errors errText(err, translatedFallback)',
    allow: ['src/lib/errors.ts'],
  },
  {
    id: 'comparator',
    pattern: /(?:const|function)\s+(?:cmp|cmpAge|cmpDateAge|useSorted)\b/g,
    use: '@/lib/sort cmp / cmpAge / useSorted',
    allow: ['src/lib/sort.ts'],
  },
  {
    id: 'spinner',
    pattern: /className="[^"]*\bspinner-border\b/g,
    use: '@/components/common/Spinner (already carries role="status")',
    allow: ['src/components/common/Spinner.tsx'],
  },
  {
    id: 'badge',
    pattern: /className="[^"]*\bbadge text-bg-/g,
    use: '@/components/common/StatusBadge',
    allow: ['src/components/common/StatusBadge.tsx', 'src/components/advisors/LevelBadge.tsx'],
  },
  {
    id: 'filter-chip',
    pattern: /(?:const|function)\s+\w*(?:Chip)\b|className="pg-filter-chip/g,
    use: '@/components/common/FilterChip',
    allow: ['src/components/common/FilterChip.tsx'],
  },
  {
    id: 'form-message',
    pattern: /kind:\s*'ok'\s*\|\s*'err'|(?:const|function)\s+FormMessage\b/g,
    use: "@/components/common/FormMessage (import its Message type too)",
    allow: ['src/components/common/FormMessage.tsx'],
  },
  {
    id: 'layout-width',
    pattern: /maxWidth:\s*(?:380|400|420|460|480|520|720|800)\b/g,
    use: '.pg-auth-card / .pg-message-panel / .pg-panel',
    allow: [],
  },
];

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) {
      if (name !== 'generated' && name !== 'node_modules') walk(full, out);
    } else if (/\.tsx?$/.test(name)) out.push(full);
  }
  return out;
}

const findings = [];
for (const file of walk(SRC)) {
  const rel = relative(root, file).replace(/\\/g, '/');
  const src = readFileSync(file, 'utf8');
  for (const rule of RULES) {
    if (rule.allow.includes(rel)) continue;
    for (const m of src.matchAll(rule.pattern)) {
      findings.push({
        rule: rule.id,
        use: rule.use,
        file: rel,
        line: src.slice(0, m.index).split('\n').length,
        text: m[0].slice(0, 60),
      });
    }
  }
}

if (!findings.length) {
  console.log('dupes ok: shared primitives are not re-implemented locally.');
  process.exit(0);
}

const byRule = new Map();
for (const f of findings) byRule.set(f.rule, [...(byRule.get(f.rule) ?? []), f]);
for (const [rule, list] of [...byRule].sort((a, b) => b[1].length - a[1].length)) {
  console.error(`\n${rule} - ${list.length}  ->  use ${list[0].use}`);
  for (const f of list) console.error(`  ${f.file}:${f.line}  ${f.text}`);
}
console.error(`\n${findings.length} local re-implementation(s).`);
process.exit(1);
