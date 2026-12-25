import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');
const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'smart-mfg-ui-tests-'));

const tscBin = path.join(rootDir, 'node_modules', 'typescript', 'bin', 'tsc');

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
