import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');
const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'smart-mfg-ui-tests-'));

const tscBin = path.join(rootDir, 'node_modules', 'typescript', 'bin', 'tsc');

function patchRelativeEsmSpecifiers(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      patchRelativeEsmSpecifiers(fullPath);
      continue;
    }
    if (!entry.name.endsWith('.js')) continue;
    const orig = fs.readFileSync(fullPath, 'utf8');
    const rewriteSpec = (match, prefix, quote, spec, suffix = '') => {
      if (!spec.startsWith('./') && !spec.startsWith('../')) return match;
      if (/\.(?:js|mjs|cjs|json)$/.test(spec)) return match;
      const base = path.resolve(path.dirname(fullPath), spec);
      if (fs.existsSync(`${base}.js`)) {
        return `${prefix}${quote}${spec}.js${quote}${suffix}`;
      }
      if (fs.existsSync(path.join(base, 'index.js'))) {
        return `${prefix}${quote}${spec}/index.js${quote}${suffix}`;
      }
      return match;
    };
    const next = orig
      .replace(/(\bfrom\s+)(['"])([^'"]+)\2/g, (m, p, q, s) => rewriteSpec(m, p, q, s))
      .replace(/(\bimport\s*\(\s*)(['"])([^'"]+)\2(\s*\))/g, (m, p, q, s, sf) => rewriteSpec(m, p, q, s, sf));
    if (next !== orig) {
      fs.writeFileSync(fullPath, next, 'utf8');
    }
  }
}

try {
  // Compile utility modules to ESM JS in temp dir
  execFileSync(
    process.execPath,
    [
      tscBin,
      'src/utils/weekFormat.ts',
      'src/utils/timeSeries.ts',
      'src/utils/csv.ts',
      'src/utils/safeJson.ts',
      'src/utils/uomFormat.ts',
      'src/utils/terminology.ts',
      'src/utils/formatters.ts',
      '--outDir',
      outDir,
      '--module',
      'es2022',
      '--target',
      'es2022',
      '--moduleResolution',
      'bundler',
      '--skipLibCheck',
    ],
    { cwd: rootDir, stdio: 'inherit' },
  );

  execFileSync(
    process.execPath,
    [
      tscBin,
      'src/components/aps/apsHelpers.ts',
      '--outDir',
      path.join(outDir, 'aps_mod'),
      '--module',
      'es2022',
      '--target',
      'es2022',
      '--moduleResolution',
      'bundler',
      '--jsx',
      'react-jsx',
      '--skipLibCheck',
    ],
    { cwd: rootDir, stdio: 'inherit' },
  );

  // Patch extensionless relative specifiers emitted by tsc bundler mode for Node native ESM
  patchRelativeEsmSpecifiers(outDir);

  // Mark compiled temp folder as ESM so Node imports .js files natively
  fs.writeFileSync(path.join(outDir, 'package.json'), JSON.stringify({ type: 'module' }));

  // Discover all unit/logic/invariant test suites
  const testFiles = [path.join(rootDir, 'src/utils/__tests__/utils.test.mjs')];
  const testsDir = path.join(rootDir, 'tests');
  if (fs.existsSync(testsDir)) {
    const entries = fs
      .readdirSync(testsDir)
      .filter((name) => name.endsWith('.test.mjs'))
      .sort();
    for (const name of entries) {
      testFiles.push(path.join(testsDir, name));
    }
  }

  // Run Node native test runner against compiled modules & modular test suites
  execFileSync(process.execPath, ['--test', ...testFiles], {
    cwd: rootDir,
    stdio: 'inherit',
    env: {
      ...process.env,
      TEST_DIST_DIR: outDir,
      FRONTEND_ROOT: rootDir,
    },
  });
} finally {
  fs.rmSync(outDir, { recursive: true, force: true });
}
