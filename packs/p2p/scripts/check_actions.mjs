#!/usr/bin/env node
/**
 * Static check of the p2p action pack (spec 3.10, task 2.14). Read-only: no Docker, no network,
 * no writes. It parses packs/p2p/schema with the open-foundry ODL parser and validator, then every
 * manifest listed in packs/p2p/pack.yaml with the open-foundry action parser in dev mode.
 *
 * Exit 0 only when there are no errors and no warnings. Two checks are ours, not the parser's:
 *  - UNKNOWN_CEL_VARIABLE from the parser is replaced by celRoots below. The parser extracts
 *    every identifier, including member names (`invoice.status`) and methods (`hasRole`), so it
 *    warns on every real property access. celRootCheck reads only roots (identifiers not preceded
 *    by "." and not followed by "("), outside string literals.
 *  - Every other parser error or warning fails the run.
 * Run from anywhere: node packs/p2p/scripts/check_actions.mjs
 */
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const packDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = resolve(packDir, '..', '..');
const forkPackages = join(repoRoot, 'platform', 'open-foundry', 'packages');

const odl = await import(pathToFileURL(join(forkPackages, 'odl', 'dist', 'index.js')).href);
const actions = await import(pathToFileURL(join(forkPackages, 'actions', 'dist', 'index.js')).href);

/** Webhook environment the parser checks ${NAME} against (spec 3.10). Fake values, never read. */
const WEBHOOK_ENV = Object.freeze({
  WEBHOOK_ENV_ALLOWLIST: 'ACTIONS_URL,ACTIONS_TOKEN',
  ACTIONS_URL: 'http://x.invalid',
  ACTIONS_TOKEN: 'static-check',
});

/** Words that are never variables: CEL literals, operators-as-words and type names. */
const CEL_WORDS = new Set([
  'true', 'false', 'null', 'in', 'int', 'uint', 'double', 'bool', 'string', 'bytes',
  'list', 'map', 'duration', 'timestamp',
]);

/** Variables every manifest may use besides its action's @param fields. */
const STANDARD_ROOTS = ['actor', 'now', 'params'];

const failures = [];

/** Actions listed under the `actions:` key of pack.yaml, in file order. */
function listedActions(yaml) {
  const items = [];
  let inActions = false;
  for (const line of yaml.split('\n')) {
    if (/^actions:\s*$/.test(line)) {
      inActions = true;
      continue;
    }
    if (inActions && /^\S/.test(line)) break;
    const item = inActions ? line.match(/^\s+-\s+(\S+)\s*$/) : null;
    if (item) items.push(item[1]);
  }
  return items;
}

/** Root identifiers of a CEL expression: not after ".", not a call, not inside a string literal. */
function celRoots(expression) {
  const outsideStrings = expression.replace(/'[^']*'|"[^"]*"/g, "''");
  const roots = new Set();
  for (const match of outsideStrings.matchAll(/(?<![\w.])([A-Za-z_]\w*)(?!\w)(?!\s*\()/g)) {
    if (!CEL_WORDS.has(match[1])) roots.add(match[1]);
  }
  return roots;
}

/** CEL expressions of a parsed manifest with their paths: preconditions, conditions and set values. */
function manifestExpressions(manifest) {
  const found = [];
  manifest.preconditions.forEach((pre, i) => found.push({ path: `preconditions[${i}].expr`, expr: pre.expr }));
  manifest.effects.forEach((effect, i) => {
    if (typeof effect.condition === 'string') {
      found.push({ path: `effects[${i}].condition`, expr: effect.condition });
    }
    for (const [key, value] of Object.entries(effect.set ?? {})) {
      if (typeof value === 'string') found.push({ path: `effects[${i}].set.${key}`, expr: value });
    }
  });
  return found;
}

function checkSchema() {
  const schemaDir = join(packDir, 'schema');
  const source = readdirSync(schemaDir)
    .filter((name) => name.endsWith('.odl'))
    .sort()
    .map((name) => readFileSync(join(schemaDir, name), 'utf-8'))
    .join('\n\n');
  const schema = odl.parseOdl(source);
  const verdict = odl.validateSchema(schema);
  for (const issue of verdict.errors) failures.push(`schema: ERROR [${issue.code}] ${issue.message}`);
  for (const issue of verdict.warnings) failures.push(`schema: WARNING [${issue.code}] ${issue.message}`);
  return schema;
}

function checkManifests(schema) {
  const listed = listedActions(readFileSync(join(packDir, 'pack.yaml'), 'utf-8'));
  const onDisk = readdirSync(join(packDir, 'actions'))
    .filter((name) => name.endsWith('.yaml'))
    .map((name) => `actions/${name}`);
  for (const rel of listed) {
    if (!onDisk.includes(rel)) failures.push(`pack.yaml: ${rel} is listed but missing`);
  }
  for (const rel of onDisk) {
    if (!listed.includes(rel)) failures.push(`pack.yaml: ${rel} exists but is not listed`);
  }

  let replacedWarnings = 0;
  for (const rel of listed) {
    const before = failures.length;
    const text = readFileSync(join(packDir, rel), 'utf-8');
    const result = actions.parseActionManifest(text, schema, { env: WEBHOOK_ENV });
    for (const issue of result.errors) {
      failures.push(`${rel}: ERROR [${issue.code}] ${issue.path ? `${issue.path}: ` : ''}${issue.message}`);
    }
    for (const issue of result.warnings) {
      if (issue.code === 'UNKNOWN_CEL_VARIABLE') {
        replacedWarnings += 1;
        continue;
      }
      failures.push(`${rel}: WARNING [${issue.code}] ${issue.path ? `${issue.path}: ` : ''}${issue.message}`);
    }
    if (result.manifest) {
      const actionType = schema.actionTypes.find((a) => a.name === result.manifest.action);
      const known = new Set(STANDARD_ROOTS);
      for (const field of actionType?.fields ?? []) {
        if (field.directives.some((d) => d.kind === 'param')) known.add(field.name);
      }
      for (const { path, expr } of manifestExpressions(result.manifest)) {
        const unknown = [...celRoots(expr)].filter((root) => !known.has(root));
        for (const root of unknown) {
          failures.push(`${rel}: ERROR [UNKNOWN_CEL_ROOT] ${path}: "${root}" is not a @param, actor, now or params`);
        }
      }
    }
    if (failures.length === before && result.manifest) {
      console.log(`ok ${rel} (${result.manifest.action})`);
    }
  }
  if (replacedWarnings > 0) {
    console.log(`note: ${replacedWarnings} parser UNKNOWN_CEL_VARIABLE warning(s) replaced by the root check`);
  }
  return listed.length;
}

try {
  const schema = checkSchema();
  const count = checkManifests(schema);
  if (failures.length > 0) {
    for (const line of failures) console.error(line);
    console.error(`check_actions: ${failures.length} problem(s)`);
    process.exitCode = 1;
  } else {
    console.log(`check_actions: schema valid, ${count} manifests valid`);
  }
} catch (error) {
  console.error(`check_actions: could not run: ${error instanceof Error ? error.message : String(error)}`);
  process.exitCode = 1;
}